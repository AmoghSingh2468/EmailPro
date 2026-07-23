"""
Engagement tracking.

Every tracked URL carries a signed token identifying the recipient row —
never a raw database id — so the links cannot be enumerated or forged to
attribute engagement to someone else, and an unsubscribe link cannot be
turned into an open-tracking link by editing the path.

Honest limitation, stated here and in the README: Gmail proxies and caches
images, and Apple Mail Privacy Protection pre-fetches them. Open rates are
therefore a directional signal, not a headcount. Click tracking is
reliable; open tracking is not, and the analytics view labels it as such.
"""

import re

import config
import security

# 1x1 transparent GIF
PIXEL = bytes.fromhex(
    "47494638396101000100800000000000ffffff21f90401000000002c00000000"
    "010001000002024401003b"
)

_URL_RE = re.compile(r"(?<![\w@.])(https?://[^\s<>\"')\]]+)", re.IGNORECASE)


def open_url(recipient_id):
    return f"{config.BASE_URL}/t/o/{security.sign('open', recipient_id)}.gif"


def click_url(recipient_id, target):
    token = security.sign("click", {"r": recipient_id, "u": target})
    return f"{config.BASE_URL}/t/c/{token}"


def unsubscribe_url(user_id, email, recipient_id=None):
    token = security.sign("unsubscribe", {"u": user_id, "e": email, "r": recipient_id})
    return f"{config.BASE_URL}/u/{token}"


def rewrite_links(text, recipient_id):
    """Replace every http(s) URL in `text` with a tracked redirect."""

    def replace(match):
        target = match.group(1)
        if f"{config.BASE_URL}/u/" in target or f"{config.BASE_URL}/t/" in target:
            return target
        return click_url(recipient_id, target)

    return _URL_RE.sub(replace, text or "")


def decode_open(token):
    return security.unsign("open", token)


def decode_click(token):
    payload = security.unsign("click", token)
    if isinstance(payload, dict) and "r" in payload and "u" in payload:
        return payload["r"], payload["u"]
    return None, None


def decode_unsubscribe(token):
    payload = security.unsign("unsubscribe", token)
    if isinstance(payload, dict) and "u" in payload and "e" in payload:
        return payload["u"], payload["e"], payload.get("r")
    return None, None, None


def build_html(plain_body, recipient_id, unsubscribe_link):
    """
    Wrap a plain-text body in minimal, client-safe HTML with a tracking
    pixel and a visible unsubscribe footer.

    Deliberately table-free and inline-styled: the goal is a message that
    renders identically in Outlook, Gmail and Apple Mail, not a designed
    newsletter.
    """
    paragraphs = [p.strip() for p in (plain_body or "").split("\n\n") if p.strip()]
    blocks = "".join(
        "<p style=\"margin:0 0 16px;\">{}</p>".format(p.replace("\n", "<br>"))
        for p in paragraphs
    )
    pixel = f'<img src="{open_url(recipient_id)}" width="1" height="1" alt="" style="display:block;border:0;">'
    return (
        '<div style="font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;'
        'font-size:15px;line-height:1.6;color:#23201a;max-width:600px;">'
        f"{blocks}"
        '<hr style="border:none;border-top:1px solid #d4cbb8;margin:28px 0 14px;">'
        '<p style="font-size:12px;color:#6b6455;margin:0;">'
        f'You received this because you are on our contact list. '
        f'<a href="{unsubscribe_link}" style="color:#6b6455;">Unsubscribe</a>.'
        "</p>"
        f"{pixel}"
        "</div>"
    )
