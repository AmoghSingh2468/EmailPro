"""
Merge-tag rendering.

Campaign bodies are user-authored templates rendered per recipient. That
makes them untrusted input executing in a template engine, so rendering
happens in a SandboxedEnvironment with no access to attributes, globals or
imports — a body containing {{ ''.__class__ }} raises rather than escaping
into the interpreter.

Undefined tags render empty instead of raising, so a missing first name
produces a slightly plainer sentence rather than a failed send. Authors
are expected to write {{ first_name or 'there' }} for a proper fallback,
which the composer offers as a one-click snippet.
"""

from jinja2 import ChainableUndefined
from jinja2.exceptions import SecurityError, TemplateError
from jinja2.sandbox import SandboxedEnvironment

TAGS = [
    ("first_name", "Recipient's first name"),
    ("last_name", "Recipient's last name"),
    ("full_name", "First and last name"),
    ("email", "Recipient's email address"),
    ("company", "Company name"),
    ("domain", "Email domain"),
    ("industry", "Inferred industry"),
    ("kind", "business or individual"),
    ("sender_name", "Your display name"),
    ("unsubscribe_url", "One-click unsubscribe link"),
]

_env = SandboxedEnvironment(undefined=ChainableUndefined, autoescape=False)


def context_for(contact, sender_name="", unsubscribe_url=""):
    first = (contact.get("first_name") or "").strip()
    last = (contact.get("last_name") or "").strip()
    return {
        "first_name": first,
        "last_name": last,
        "full_name": (first + " " + last).strip(),
        "email": contact.get("email", ""),
        "company": (contact.get("company") or "").strip(),
        "domain": contact.get("domain", ""),
        "industry": (contact.get("industry") or "").strip(),
        "kind": contact.get("kind", ""),
        "seniority": (contact.get("seniority") or "").strip(),
        "sender_name": sender_name,
        "unsubscribe_url": unsubscribe_url,
    }


def render(template_text, context):
    """Render a template. Falls back to the raw text if it will not compile."""
    try:
        return _env.from_string(template_text or "").render(**context)
    except (SecurityError, TemplateError, TypeError, ValueError):
        return template_text or ""


def validate(template_text):
    """Return (ok, error_message) without rendering."""
    try:
        _env.from_string(template_text or "")
        return True, ""
    except SecurityError:
        return False, "That template uses something the sandbox does not allow."
    except TemplateError as exc:
        return False, str(exc)


def preview(template_text, contact=None, sender_name="You"):
    sample = contact or {
        "first_name": "Priya",
        "last_name": "Sharma",
        "email": "priya.sharma@northwind.com",
        "company": "Northwind",
        "domain": "northwind.com",
        "industry": "logistics",
        "kind": "business",
    }
    return render(
        template_text,
        context_for(sample, sender_name=sender_name, unsubscribe_url="https://example.com/u/preview"),
    )
