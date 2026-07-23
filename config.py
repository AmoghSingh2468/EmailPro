"""
Shared, app-wide configuration for EmailPro.

Per-user sending credentials live in the database (encrypted at rest),
not here — every account sends through its own transport. What stays
global is the stuff that belongs to the deployment itself.

    EMAILPRO_SECRET_KEY   sessions, signed tracking tokens, credential encryption
    GEMINI_API_KEY        contact enrichment (optional; degrades to heuristics)
    EMAILPRO_BASE_URL     public origin used to build open/click/unsubscribe links
"""

import os

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # pragma: no cover - dotenv is optional at runtime
    pass


def _int(name, default):
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


# --- App -----------------------------------------------------------------
SECRET_KEY = os.environ.get("EMAILPRO_SECRET_KEY", "emailpro-dev-secret-change-me")
BASE_URL = os.environ.get("EMAILPRO_BASE_URL", "http://127.0.0.1:5000").rstrip("/")
DATA_DIR = os.environ.get("EMAILPRO_DATA_DIR", "data")
DB_PATH = os.environ.get("EMAILPRO_DB", os.path.join(DATA_DIR, "emailpro.db"))
UPLOAD_FOLDER = os.environ.get("EMAILPRO_UPLOADS", os.path.join(DATA_DIR, "uploads"))
MAX_UPLOAD_BYTES = _int("EMAILPRO_MAX_UPLOAD_BYTES", 8 * 1024 * 1024)

# --- SMTP defaults (per-user credentials override the address itself) ----
SMTP_HOST = os.environ.get("EMAILPRO_SMTP_HOST", "smtp.gmail.com")
SMTP_PORT = _int("EMAILPRO_SMTP_PORT", 465)
SMTP_TIMEOUT = _int("EMAILPRO_SMTP_TIMEOUT", 20)

# --- Enrichment ----------------------------------------------------------
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.0-flash")
ENRICH_BATCH_SIZE = _int("EMAILPRO_ENRICH_BATCH", 40)

# --- Sending policy ------------------------------------------------------
DEFAULT_DELAY_SECONDS = _int("EMAILPRO_DELAY", 3)
DEFAULT_DAILY_CAP = _int("EMAILPRO_DAILY_CAP", 450)  # Gmail free tier is ~500
MAX_SEND_RETRIES = _int("EMAILPRO_MAX_RETRIES", 3)
BOUNCE_CIRCUIT_THRESHOLD = float(os.environ.get("EMAILPRO_BOUNCE_THRESHOLD", "0.15"))
BOUNCE_CIRCUIT_MIN_SAMPLE = _int("EMAILPRO_BOUNCE_MIN_SAMPLE", 20)

# --- Verification --------------------------------------------------------
VERIFY_MX = os.environ.get("EMAILPRO_VERIFY_MX", "1") not in ("0", "false", "False")
DNS_TIMEOUT = float(os.environ.get("EMAILPRO_DNS_TIMEOUT", "2.5"))

TESTING = os.environ.get("EMAILPRO_TESTING", "") == "1"
