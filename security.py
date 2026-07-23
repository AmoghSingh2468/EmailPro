"""
Cryptographic and request-safety helpers.

Three separate concerns share one root secret, each with its own salt so
a token from one context can never be replayed in another:

  * credential encryption  — Fernet, for stored provider passwords
  * link signing           — itsdangerous, for open/click/unsubscribe tokens
  * CSRF                   — per-session random token compared on every POST
"""

import base64
import hashlib
import hmac
import secrets
import time
from collections import defaultdict, deque

from cryptography.fernet import Fernet, InvalidToken
from itsdangerous import BadSignature, URLSafeSerializer

import config

# --------------------------------------------------------------------------
# credential encryption at rest
# --------------------------------------------------------------------------


def _fernet():
    key = hashlib.sha256(config.SECRET_KEY.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def encrypt(value: str) -> str:
    if not value:
        return ""
    return _fernet().encrypt(value.encode("utf-8")).decode("utf-8")


def decrypt(token: str) -> str:
    if not token:
        return ""
    try:
        return _fernet().decrypt(token.encode("utf-8")).decode("utf-8")
    except (InvalidToken, ValueError):
        return ""


# --------------------------------------------------------------------------
# signed link tokens
# --------------------------------------------------------------------------

_SALTS = {
    "open": "emailpro-open-v1",
    "click": "emailpro-click-v1",
    "unsubscribe": "emailpro-unsub-v1",
}


def sign(kind: str, payload) -> str:
    """Sign a payload for a specific link purpose."""
    serializer = URLSafeSerializer(config.SECRET_KEY, salt=_SALTS[kind])
    return serializer.dumps(payload)


def unsign(kind: str, token: str):
    """Return the payload, or None if the token is forged or for another purpose."""
    serializer = URLSafeSerializer(config.SECRET_KEY, salt=_SALTS[kind])
    try:
        return serializer.loads(token)
    except BadSignature:
        return None


# --------------------------------------------------------------------------
# API keys
# --------------------------------------------------------------------------


def new_api_key() -> str:
    return "ep_" + secrets.token_urlsafe(32)


def hash_api_key(key: str) -> str:
    return hmac.new(
        config.SECRET_KEY.encode("utf-8"), key.encode("utf-8"), hashlib.sha256
    ).hexdigest()


# --------------------------------------------------------------------------
# CSRF
# --------------------------------------------------------------------------


def issue_csrf(session) -> str:
    token = session.get("_csrf")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf"] = token
    return token


def csrf_ok(session, submitted) -> bool:
    expected = session.get("_csrf")
    if not expected or not submitted:
        return False
    return hmac.compare_digest(expected, submitted)


# --------------------------------------------------------------------------
# in-process rate limiting
#
# Deliberately simple: one dict, no dependency. A multi-process deployment
# needs a shared store (Redis) — see README "Scaling out".
# --------------------------------------------------------------------------

_hits = defaultdict(deque)


def rate_limited(bucket: str, limit: int, window_seconds: int) -> bool:
    """Record a hit; return True if the caller has exceeded the limit."""
    now = time.time()
    q = _hits[bucket]
    while q and now - q[0] > window_seconds:
        q.popleft()
    q.append(now)
    return len(q) > limit


def reset_rate_limits():
    _hits.clear()
