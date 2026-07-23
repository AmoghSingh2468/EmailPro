"""
Contact enrichment.

The original version of this project asked Gemini to sort a list into two
buckets. That is a weak use of a model: the answer is mostly derivable
from the domain, and the result was not used for anything downstream.

This version asks a different question — *who is this person and where do
they work* — and returns structured, confidence-scored attributes that
the composer then uses to pick a tone and fill merge tags.

Three properties matter for cost and reliability:

  1. Domains are classified, not addresses. Thirty contacts at one company
     is one unit of work, and the result is cached in `domain_cache`
     permanently.
  2. Requests are batched, so a 5,000-contact list is a few dozen calls
     rather than one prompt that overflows the output limit.
  3. Every path has a deterministic fallback. No API key, no network, bad
     JSON, quota exhausted — enrichment still completes, flagged as
     heuristic so the interface can say so honestly.
"""

import json
import re

import config
import store
import validation

CORPORATE_TLD_HINTS = {
    "edu": ("education", "academic"),
    "ac": ("education", "academic"),
    "gov": ("government", "public sector"),
    "mil": ("government", "defence"),
    "org": ("nonprofit", "nonprofit"),
}

REGION_BY_TLD = {
    "in": "IN", "uk": "GB", "de": "DE", "fr": "FR", "jp": "JP", "au": "AU",
    "ca": "CA", "br": "BR", "sg": "SG", "nl": "NL", "es": "ES", "it": "IT",
    "cn": "CN", "ru": "RU", "za": "ZA", "ae": "AE", "nz": "NZ", "se": "SE",
}

SENIORITY_HINTS = [
    (r"\b(ceo|founder|cofounder|cto|cfo|coo|president|owner)\b", "executive"),
    (r"\b(vp|head|director|chief)\b", "leadership"),
    (r"\b(manager|lead|principal)\b", "management"),
]


def _guess_names(address):
    """Derive a plausible first/last name from the local part."""
    local = validation.local_of(address)
    local = re.sub(r"\d+", "", local).strip("._-+")
    if not local or validation.is_role_account(address):
        return "", ""
    parts = [p for p in re.split(r"[._\-+]", local) if p]
    if len(parts) >= 2:
        return parts[0].capitalize(), parts[1].capitalize()
    if len(parts) == 1 and len(parts[0]) > 2:
        return parts[0].capitalize(), ""
    return "", ""


def _company_from_domain(domain):
    root = domain.split(".")[0]
    if root in ("mail", "email", "www", "smtp"):
        parts = domain.split(".")
        root = parts[1] if len(parts) > 1 else root
    return root.replace("-", " ").title()


def _region_from_domain(domain):
    tld = domain.split(".")[-1]
    return REGION_BY_TLD.get(tld, "US" if tld in ("com", "net", "org") else "")


def heuristic_domain(domain):
    """Deterministic fallback classification for a single domain."""
    if domain in validation.FREE_PROVIDERS:
        return {
            "kind": "individual",
            "industry": "",
            "company": "",
            "confidence": 0.9,
            "source": "heuristic",
        }
    if domain in validation.DISPOSABLE_PROVIDERS:
        return {
            "kind": "individual",
            "industry": "",
            "company": "",
            "confidence": 0.6,
            "source": "heuristic",
        }
    parts = domain.split(".")
    for part in parts[1:]:
        if part in CORPORATE_TLD_HINTS:
            industry, _ = CORPORATE_TLD_HINTS[part]
            return {
                "kind": "business",
                "industry": industry,
                "company": _company_from_domain(domain),
                "confidence": 0.8,
                "source": "heuristic",
            }
    return {
        "kind": "business",
        "industry": "",
        "company": _company_from_domain(domain),
        "confidence": 0.65,
        "source": "heuristic",
    }


_PROMPT = """You are classifying email domains for a mailing-list tool.

For each domain below, decide whether addresses at that domain belong to a
business/organisation or to a private individual, and infer what you can
about the organisation.

Return ONLY a JSON object. No prose, no markdown fences. Shape:

{{"domain.com": {{"kind": "business", "industry": "fintech",
  "company": "Domain Inc", "confidence": 0.9}}}}

Rules:
- "kind" is exactly "business" or "individual".
- Free consumer webmail (gmail.com, yahoo.com, outlook.com, ...) is "individual".
- "industry" is one or two lowercase words, or "" if you cannot tell.
- "company" is the organisation's display name, or "" for individuals.
- "confidence" is 0.0-1.0 — be honest, use low values when guessing.

Domains:
{domains}
"""


def _call_gemini(domains):
    """Classify a batch of domains. Raises on any failure."""
    import google.generativeai as genai

    genai.configure(api_key=config.GEMINI_API_KEY)
    model = genai.GenerativeModel(config.GEMINI_MODEL)
    response = model.generate_content(_PROMPT.format(domains="\n".join(domains)))

    text = (response.text or "").strip()
    text = re.sub(r"^```(?:json)?", "", text).strip()
    text = re.sub(r"```$", "", text).strip()
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("model did not return an object")
    return data


def classify_domains(domains):
    """
    Return {domain: attributes} for every domain requested.

    Reads the cache first, calls the model only for what is missing, and
    falls back per-batch rather than per-list so one bad response does not
    discard good results.
    """
    results = {}
    missing = []

    for domain in domains:
        cached = store.cached_domain(domain)
        if cached and cached["kind"]:
            results[domain] = {
                "kind": cached["kind"],
                "industry": cached["industry"],
                "company": cached["company"],
                "confidence": cached["confidence"],
                "source": cached["source"],
            }
        else:
            missing.append(domain)

    # Free providers never need a model call.
    still_missing = []
    for domain in missing:
        if domain in validation.FREE_PROVIDERS or domain in validation.DISPOSABLE_PROVIDERS:
            attrs = heuristic_domain(domain)
            results[domain] = attrs
            store.cache_domain(domain, attrs["kind"], attrs["industry"], attrs["company"],
                               attrs["confidence"], attrs["source"])
        else:
            still_missing.append(domain)

    if still_missing and config.GEMINI_API_KEY and not config.TESTING:
        size = max(1, config.ENRICH_BATCH_SIZE)
        for i in range(0, len(still_missing), size):
            batch = still_missing[i:i + size]
            try:
                data = _call_gemini(batch)
            except Exception:
                data = {}
            for domain in batch:
                raw = data.get(domain) if isinstance(data.get(domain), dict) else None
                if raw and str(raw.get("kind", "")).lower() in ("business", "individual"):
                    attrs = {
                        "kind": str(raw["kind"]).lower(),
                        "industry": str(raw.get("industry", ""))[:60],
                        "company": str(raw.get("company", ""))[:120],
                        "confidence": max(0.0, min(1.0, float(raw.get("confidence", 0.5) or 0.5))),
                        "source": "gemini",
                    }
                else:
                    attrs = heuristic_domain(domain)
                results[domain] = attrs
                store.cache_domain(domain, attrs["kind"], attrs["industry"], attrs["company"],
                                   attrs["confidence"], attrs["source"])
    else:
        for domain in still_missing:
            attrs = heuristic_domain(domain)
            results[domain] = attrs
            store.cache_domain(domain, attrs["kind"], attrs["industry"], attrs["company"],
                               attrs["confidence"], attrs["source"])

    return results


def enrich_contacts(user_id, contacts, progress_cb=None):
    """
    Enrich a list of contact dicts in place in the database.

    Returns a summary: how many were touched, how many came from the model
    versus the fallback, and how many domains were served from cache.
    """
    domains = sorted({c["domain"] or validation.domain_of(c["email"]) for c in contacts})
    attributes = classify_domains(domains)

    counts = {"total": 0, "gemini": 0, "heuristic": 0, "domains": len(domains)}

    for index, contact in enumerate(contacts):
        domain = contact["domain"] or validation.domain_of(contact["email"])
        attrs = attributes.get(domain) or heuristic_domain(domain)
        first, last = _guess_names(contact["email"])
        role = validation.is_role_account(contact["email"])

        seniority = ""
        local = validation.local_of(contact["email"])
        for pattern, label in SENIORITY_HINTS:
            if re.search(pattern, local):
                seniority = label
                break

        fields = {
            "kind": attrs["kind"],
            "industry": attrs["industry"],
            "confidence": attrs["confidence"],
            "enriched_by": attrs["source"],
            "role_account": 1 if role else 0,
            "region": _region_from_domain(domain),
            "seniority": seniority,
        }
        if attrs["kind"] == "business" and not contact.get("company"):
            fields["company"] = attrs["company"] or _company_from_domain(domain)
        if first and not contact.get("first_name"):
            fields["first_name"] = first
        if last and not contact.get("last_name"):
            fields["last_name"] = last

        store.upsert_contact(user_id, contact["email"], **fields)

        counts["total"] += 1
        counts[attrs["source"] if attrs["source"] in counts else "heuristic"] += 1
        if progress_cb and index % 10 == 0:
            progress_cb(index + 1, len(contacts))

    return counts
