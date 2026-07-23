"""
Address verification — the legibility check on the envelope.

Grading an address before it is ever sent to protects sender reputation:
a list full of dead addresses produces bounces, bounces produce spam
folder placement for everyone else on the list.

Grades:
    A  deliverable-looking: valid syntax, real MX, personal mailbox
    B  valid with a caveat (role account, or MX not checkable right now)
    C  free webmail with a suspicious local part, or no MX record found
    D  disposable / throwaway provider
    F  syntactically invalid — never sent to

MX lookup requires dnspython and a network. When either is missing the
grade degrades to B rather than failing, and `mx_checked` records that
the check did not actually run, so the UI never claims more than it knows.
"""

import re

import config

EMAIL_RE = re.compile(r"^[a-zA-Z0-9_.+\-]+@[a-zA-Z0-9\-]+(\.[a-zA-Z0-9\-]+)+$")

FREE_PROVIDERS = {
    "gmail.com", "yahoo.com", "yahoo.co.in", "outlook.com", "hotmail.com",
    "icloud.com", "aol.com", "live.com", "protonmail.com", "proton.me",
    "rediffmail.com", "yandex.com", "gmx.com", "mail.com", "zoho.com",
    "msn.com", "me.com", "inbox.com",
}

DISPOSABLE_PROVIDERS = {
    "mailinator.com", "tempmail.com", "temp-mail.org", "guerrillamail.com",
    "10minutemail.com", "throwawaymail.com", "yopmail.com", "trashmail.com",
    "sharklasers.com", "getnada.com", "dispostable.com", "maildrop.cc",
    "fakeinbox.com", "mailnesia.com", "spamgourmet.com", "mintemail.com",
}

ROLE_LOCALS = {
    "info", "sales", "support", "admin", "contact", "hello", "help",
    "billing", "office", "team", "marketing", "careers", "jobs", "hr",
    "noreply", "no-reply", "donotreply", "postmaster", "webmaster",
    "abuse", "enquiries", "inquiries", "service", "accounts",
}

_mx_cache = {}


def domain_of(address):
    return address.split("@")[-1].lower() if "@" in address else ""


def local_of(address):
    return address.split("@")[0].lower() if "@" in address else address.lower()


def is_valid_syntax(address):
    if not address:
        return False
    address = address.strip()
    if len(address) > 254 or ".." in address:
        return False
    return bool(EMAIL_RE.match(address))


def is_role_account(address):
    local = local_of(address)
    return local in ROLE_LOCALS or local.split("+")[0] in ROLE_LOCALS


def has_mx(domain):
    """Return True/False/None — None means the check could not be performed."""
    if not config.VERIFY_MX or config.TESTING:
        return None
    if domain in _mx_cache:
        return _mx_cache[domain]
    try:
        import dns.resolver
    except ImportError:
        return None
    try:
        resolver = dns.resolver.Resolver()
        resolver.lifetime = config.DNS_TIMEOUT
        resolver.timeout = config.DNS_TIMEOUT
        answers = resolver.resolve(domain, "MX")
        result = len(answers) > 0
    except Exception:
        try:
            resolver.resolve(domain, "A")
            result = False
        except Exception:
            result = None
    _mx_cache[domain] = result
    return result


def grade(address, check_mx=True):
    """Return (grade, reason) for a single address."""
    address = (address or "").strip()
    if not is_valid_syntax(address):
        return "F", "invalid syntax"

    domain = domain_of(address)
    local = local_of(address)

    if domain in DISPOSABLE_PROVIDERS:
        return "D", "disposable provider"

    if len(local) > 3 and re.fullmatch(r"[a-z]{8,}\d{3,}", local):
        return "C", "machine-generated local part"

    mx = has_mx(domain) if check_mx else None
    if mx is False:
        return "C", "no MX record"

    if is_role_account(address):
        return "B", "role account, not a person"

    if mx is None:
        return "B", "MX not verified"

    return "A", "deliverable"


def grade_many(addresses, check_mx=True):
    return {a: grade(a, check_mx=check_mx) for a in addresses}


def normalize(address):
    return (address or "").strip()


def clean_list(addresses, dedupe=True):
    """Drop blanks and invalid syntax; optionally de-duplicate case-insensitively."""
    seen = set()
    out = []
    for raw in addresses:
        if raw is None:
            continue
        address = normalize(str(raw))
        if not is_valid_syntax(address):
            continue
        key = address.lower()
        if dedupe and key in seen:
            continue
        seen.add(key)
        out.append(address)
    return out
