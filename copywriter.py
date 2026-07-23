"""
Copy assistance.

Two jobs, both optional and both degrading to something deterministic when
no model is available:

  variants(...)  alternative subject lines for the A/B test
  tailor(...)    rewrites a body for a segment, which is what finally makes
                 the business/individual split do real work — a business
                 contact gets a value-led, formal message, an individual
                 gets a shorter, plainer one, from the same source draft

Everything produced here is marked in the interface as machine-written, in
iris, with the original always one click away. The user is the editor, not
the recipient of a fait accompli.
"""

import re

import config

TONES = {
    "business": (
        "Formal but not stiff. Lead with the concrete business outcome. "
        "Reference their company by name. No exclamation marks."
    ),
    "individual": (
        "Warm and conversational, shorter sentences, first person. "
        "No corporate vocabulary, no jargon."
    ),
}


def available():
    return bool(config.GEMINI_API_KEY) and not config.TESTING


def _generate(prompt):
    import google.generativeai as genai

    genai.configure(api_key=config.GEMINI_API_KEY)
    model = genai.GenerativeModel(config.GEMINI_MODEL)
    return (model.generate_content(prompt).text or "").strip()


def _fallback_variants(subject):
    subject = (subject or "").strip() or "A quick note"
    stripped = re.sub(r"^(re:|fwd:)\s*", "", subject, flags=re.I).strip()
    words = stripped.split()
    short = " ".join(words[:6]) if len(words) > 6 else stripped
    return [
        stripped,
        f"Quick question about {short.lower()}" if len(short) < 40 else f"About {short}",
        f"{short} — worth a look?",
    ][:3]


def variants(subject, body, count=3):
    """Return (variants, source) where source is 'gemini' or 'template'."""
    if not available():
        return _fallback_variants(subject), "template"

    prompt = (
        f"Write {count} alternative subject lines for this email. They will be A/B tested, "
        "so make them meaningfully different in angle, not reworded versions of each other.\n\n"
        "Rules: under 60 characters, sentence case, no emoji, no exclamation marks, "
        "no words that trigger spam filters (free, guarantee, act now, urgent).\n"
        "Return one per line, nothing else — no numbering, no quotes.\n\n"
        f"Current subject: {subject}\n\nBody:\n{body[:1500]}"
    )
    try:
        text = _generate(prompt)
    except Exception:
        return _fallback_variants(subject), "template"

    lines = [re.sub(r'^[\s\d.\-*"]+|"$', "", line).strip() for line in text.splitlines()]
    lines = [line for line in lines if 5 < len(line) <= 90][:count]
    if not lines:
        return _fallback_variants(subject), "template"
    return lines, "gemini"


def tailor(body, segment, subject=""):
    """Rewrite a body for one audience segment. Returns (text, source)."""
    tone = TONES.get(segment, TONES["business"])
    if not available():
        return body, "template"

    prompt = (
        "Rewrite this email for a specific audience. Keep the same offer, the same call to "
        "action and any {{ merge_tags }} exactly as written — merge tags must survive "
        "untouched. Do not invent facts, prices or names.\n\n"
        f"Audience: {segment}\nTone: {tone}\n\n"
        f"Subject: {subject}\n\nBody:\n{body}\n\n"
        "Return only the rewritten body."
    )
    try:
        text = _generate(prompt)
    except Exception:
        return body, "template"
    return (text or body).strip(), "gemini"
