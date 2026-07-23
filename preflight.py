"""
Deliverability preflight — the postal inspection.

Reaching the inbox is a different problem from reaching the mail server.
This module runs the checks a receiving spam filter would run, before the
campaign leaves the building, and returns an itemised score so the writer
can see exactly what is costing them placement.

Two families of check:

  Content   spam-trigger vocabulary, shouting, punctuation, link density,
            unsubscribe affordance, subject construction, personalisation.

  Identity  does the sending domain publish SPF, DKIM and DMARC records?
            These are the single largest factor in whether Gmail trusts a
            sender, and they are invisible in every campaign tool that
            does not go looking for them.

Identity checks need dnspython and a network. When either is missing the
check is reported as "not verified" and carries no deduction — a score is
only ever built from evidence actually gathered.
"""

import re

import config

SPAM_TERMS = [
    ("act now", 6), ("apply now", 4), ("bonus", 3), ("buy direct", 5),
    ("cash bonus", 6), ("cheap", 4), ("click here", 5), ("congratulations", 4),
    ("credit card offer", 7), ("dear friend", 6), ("discount", 3),
    ("do not delete", 6), ("double your", 7), ("earn money", 7),
    ("eliminate debt", 8), ("exclusive deal", 4), ("expire", 3),
    ("free access", 5), ("free gift", 6), ("free money", 8), ("free trial", 3),
    ("guarantee", 5), ("income", 3), ("increase sales", 4), ("instant", 3),
    ("limited time", 4), ("lowest price", 5), ("make money", 7),
    ("miracle", 6), ("no catch", 6), ("no cost", 5), ("no credit check", 8),
    ("no obligation", 5), ("one time offer", 6), ("only $", 4),
    ("order now", 5), ("pre-approved", 7), ("risk free", 6), ("satisfaction", 3),
    ("save big", 5), ("special promotion", 4), ("this isn't spam", 9),
    ("urgent", 5), ("what are you waiting for", 6), ("winner", 6),
    ("work from home", 7), ("100% free", 8), ("$$$", 8),
]

URL_RE = re.compile(r"https?://[^\s<>\"')]+", re.IGNORECASE)
SHORTENERS = {
    "bit.ly", "tinyurl.com", "goo.gl", "t.co", "ow.ly", "is.gd", "buff.ly",
    "rebrand.ly", "cutt.ly", "shorturl.at", "rb.gy",
}

MERGE_TAG_RE = re.compile(r"\{\{[^}]+\}\}")


def _caps_ratio(text):
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return 0.0
    return sum(1 for c in letters if c.isupper()) / len(letters)


def check_content(subject, body):
    """Return (deductions, positives) for the message itself."""
    deductions = []
    positives = []
    haystack = f"{subject}\n{body}".lower()

    hits = [(term, weight) for term, weight in SPAM_TERMS if term in haystack]
    if hits:
        hits.sort(key=lambda h: -h[1])
        total = min(30, sum(w for _, w in hits))
        listed = ", ".join(t for t, _ in hits[:4])
        more = f" (+{len(hits) - 4} more)" if len(hits) > 4 else ""
        deductions.append(("Spam-trigger vocabulary", total, f"{listed}{more}"))
    else:
        positives.append(("Vocabulary", "no common spam triggers found"))

    subject_caps = _caps_ratio(subject)
    if subject_caps > 0.5 and len(subject) > 6:
        deductions.append(("Subject is shouting", 12, f"{round(subject_caps * 100)}% uppercase"))
    elif _caps_ratio(body) > 0.35 and len(body) > 40:
        deductions.append(("Body is shouting", 8, f"{round(_caps_ratio(body) * 100)}% uppercase"))

    bangs = subject.count("!") + body.count("!")
    if bangs >= 5:
        deductions.append(("Excessive exclamation marks", min(10, bangs), f"{bangs} found"))

    if not subject.strip():
        deductions.append(("Missing subject line", 25, "no subject set"))
    elif len(subject) > 78:
        deductions.append(("Subject too long", 6, f"{len(subject)} chars, truncated on mobile"))
    elif len(subject) < 15:
        deductions.append(("Subject very short", 4, f"{len(subject)} chars"))
    else:
        positives.append(("Subject length", f"{len(subject)} characters, displays in full"))

    words = len(re.findall(r"\w+", body))
    urls = URL_RE.findall(body)
    if words < 25:
        deductions.append(("Very little body text", 10, f"{words} words"))
    if urls and words:
        ratio = len(urls) / max(1, words / 100)
        if ratio > 6:
            deductions.append(("High link density", 10, f"{len(urls)} links in {words} words"))
    if len(urls) > 8:
        deductions.append(("Too many links", 8, f"{len(urls)} links"))

    shortened = [u for u in urls if any(s in u.lower() for s in SHORTENERS)]
    if shortened:
        deductions.append(("Link shorteners", 12, f"{len(shortened)} shortened URL(s)"))

    if MERGE_TAG_RE.search(body) or MERGE_TAG_RE.search(subject):
        positives.append(("Personalisation", "merge tags present"))
    else:
        deductions.append(("No personalisation", 4, "same text for every recipient"))

    if words:
        positives.append(("Body length", f"{words} words"))

    return deductions, positives


def check_dns(domain):
    """
    Look up SPF, DMARC and DKIM records for a sending domain.

    Returns a list of {name, state, detail} where state is one of
    "pass", "fail" or "unknown".
    """
    results = []

    def unknown(name, detail):
        return {"name": name, "state": "unknown", "detail": detail}

    if not domain:
        return [unknown(n, "no sender domain set") for n in ("SPF", "DKIM", "DMARC", "MX")]

    if config.TESTING:
        return [unknown(n, "skipped in test mode") for n in ("SPF", "DKIM", "DMARC", "MX")]

    try:
        import dns.resolver
    except ImportError:
        return [unknown(n, "dnspython not installed") for n in ("SPF", "DKIM", "DMARC", "MX")]

    resolver = dns.resolver.Resolver()
    resolver.timeout = config.DNS_TIMEOUT
    resolver.lifetime = config.DNS_TIMEOUT

    def txt(name):
        answers = resolver.resolve(name, "TXT")
        out = []
        for record in answers:
            out.append(b"".join(record.strings).decode("utf-8", "ignore"))
        return out

    # SPF
    try:
        records = [r for r in txt(domain) if r.lower().startswith("v=spf1")]
        if records:
            policy = records[0]
            strict = "-all" in policy
            results.append({
                "name": "SPF",
                "state": "pass",
                "detail": "hard fail policy" if strict else "soft fail policy (~all)",
            })
        else:
            results.append({"name": "SPF", "state": "fail", "detail": "no SPF record published"})
    except Exception as exc:
        results.append(unknown("SPF", f"lookup failed ({type(exc).__name__})"))

    # DMARC
    try:
        records = [r for r in txt(f"_dmarc.{domain}") if r.lower().startswith("v=dmarc1")]
        if records:
            policy = records[0].lower()
            mode = "none"
            for candidate in ("reject", "quarantine", "none"):
                if f"p={candidate}" in policy:
                    mode = candidate
                    break
            state = "pass" if mode in ("reject", "quarantine") else "fail"
            detail = f"policy p={mode}" + ("" if state == "pass" else ", not enforced")
            results.append({"name": "DMARC", "state": state, "detail": detail})
        else:
            results.append({"name": "DMARC", "state": "fail", "detail": "no DMARC record"})
    except Exception as exc:
        results.append(unknown("DMARC", f"lookup failed ({type(exc).__name__})"))

    # DKIM — selectors are not discoverable, so common ones are probed.
    found = None
    for selector in ("google", "default", "selector1", "selector2", "k1", "mail", "s1"):
        try:
            records = txt(f"{selector}._domainkey.{domain}")
            if any("p=" in r for r in records):
                found = selector
                break
        except Exception:
            continue
    if found:
        results.append({"name": "DKIM", "state": "pass", "detail": f"selector '{found}' publishes a key"})
    else:
        results.append({
            "name": "DKIM",
            "state": "unknown",
            "detail": "no key found at common selectors (may use a custom one)",
        })

    # MX
    try:
        answers = resolver.resolve(domain, "MX")
        hosts = sorted(str(r.exchange).rstrip(".") for r in answers)[:2]
        results.append({"name": "MX", "state": "pass", "detail": ", ".join(hosts)})
    except Exception:
        results.append({"name": "MX", "state": "fail", "detail": "no mail exchanger found"})

    return results


def run(subject, body, sender_email="", has_unsubscribe=True):
    """
    Run the full inspection.

    Returns a dict with a 0-100 score, a letter grade, the itemised
    deductions, the things that passed, and the DNS findings.
    """
    deductions, positives = check_content(subject or "", body or "")

    if not has_unsubscribe:
        deductions.append(
            ("No unsubscribe link", 20, "required by CAN-SPAM and GDPR")
        )
    else:
        positives.append(("Unsubscribe", "one-click link and List-Unsubscribe header added"))

    domain = sender_email.split("@")[-1].lower() if "@" in sender_email else ""
    dns_results = check_dns(domain)

    for check in dns_results:
        if check["state"] == "fail":
            weight = {"SPF": 15, "DMARC": 10, "DKIM": 12, "MX": 20}.get(check["name"], 5)
            deductions.append((f"{check['name']} not configured", weight, check["detail"]))
        elif check["state"] == "pass":
            positives.append((check["name"], check["detail"]))

    score = max(0, 100 - sum(weight for _, weight, _ in deductions))
    if score >= 90:
        grade, verdict = "A", "clear for dispatch"
    elif score >= 75:
        grade, verdict = "B", "good, minor issues"
    elif score >= 60:
        grade, verdict = "C", "risky — likely to lose placement"
    elif score >= 40:
        grade, verdict = "D", "poor — expect spam folder"
    else:
        grade, verdict = "F", "held — fix before sending"

    return {
        "score": score,
        "grade": grade,
        "verdict": verdict,
        "blocking": score < 40,
        "deductions": [
            {"name": n, "weight": w, "detail": d} for n, w, d in sorted(deductions, key=lambda x: -x[1])
        ],
        "positives": [{"name": n, "detail": d} for n, d in positives],
        "dns": dns_results,
        "domain": domain,
    }
