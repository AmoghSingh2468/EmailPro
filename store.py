"""
Data access layer.

Every SQL statement in the application lives here, so routes and the
worker deal in dictionaries and never in cursors.
"""

import json
from datetime import datetime, timedelta, timezone

from werkzeug.security import check_password_hash, generate_password_hash

import config
import security
from db import get_db


def utcnow():
    """Naive UTC timestamp — the single time source for the whole app."""
    return datetime.now(timezone.utc).replace(tzinfo=None)

DEFAULT_BODY = (
    "Hi {{ first_name or 'there' }},\n\n"
    "I'm getting in touch about something I think {{ company or 'your team' }} "
    "would find useful.\n\n"
    "Best,\n"
)


def _now():
    return utcnow().strftime("%Y-%m-%d %H:%M:%S")


def _row(row):
    return dict(row) if row is not None else None


def _rows(rows):
    return [dict(r) for r in rows]


# ==========================================================================
# users
# ==========================================================================


def username_taken(username):
    with get_db() as conn:
        return (
            conn.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone()
            is not None
        )


def create_user(username, password):
    with get_db() as conn:
        cur = conn.execute(
            "INSERT INTO users (username, password_hash, email_delay, daily_cap) VALUES (?,?,?,?)",
            (
                username,
                generate_password_hash(password),
                config.DEFAULT_DELAY_SECONDS,
                config.DEFAULT_DAILY_CAP,
            ),
        )
        return cur.lastrowid


def verify_login(username, password):
    with get_db() as conn:
        row = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    if row and check_password_hash(row["password_hash"], password):
        return dict(row)
    return None


def get_user(user_id):
    with get_db() as conn:
        return _row(conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone())


def get_settings(user_id):
    row = get_user(user_id)
    if not row:
        return {}
    return {
        "sender_email": row["sender_email"] or "",
        "sender_name": row["sender_name"] or "",
        "transport": row["transport"] or "console",
        "credential": security.decrypt(row["credential_enc"]),
        "has_credential": bool(row["credential_enc"]),
        "email_delay": row["email_delay"] if row["email_delay"] is not None else 3,
        "daily_cap": row["daily_cap"] or config.DEFAULT_DAILY_CAP,
        "dedupe_enabled": bool(row["dedupe_enabled"]),
        "verify_on_import": bool(row["verify_on_import"]),
    }


def update_settings(user_id, *, sender_email=None, sender_name=None, transport=None,
                    credential=None, keep_credential=False, email_delay=None,
                    daily_cap=None, dedupe_enabled=None, verify_on_import=None):
    fields, values = [], []

    def add(column, value):
        fields.append(f"{column} = ?")
        values.append(value)

    if sender_email is not None:
        add("sender_email", sender_email)
    if sender_name is not None:
        add("sender_name", sender_name)
    if transport is not None:
        add("transport", transport)
    if credential is not None and not keep_credential:
        add("credential_enc", security.encrypt(credential) if credential else "")
    if email_delay is not None:
        add("email_delay", email_delay)
    if daily_cap is not None:
        add("daily_cap", daily_cap)
    if dedupe_enabled is not None:
        add("dedupe_enabled", 1 if dedupe_enabled else 0)
    if verify_on_import is not None:
        add("verify_on_import", 1 if verify_on_import else 0)

    if not fields:
        return
    values.append(user_id)
    with get_db() as conn:
        conn.execute(f"UPDATE users SET {', '.join(fields)} WHERE id = ?", values)


# ==========================================================================
# contacts
# ==========================================================================


def upsert_contact(user_id, email, **fields):
    """Insert a contact, or update the non-empty fields of an existing one."""
    email = email.strip()
    domain = email.split("@")[-1].lower() if "@" in email else ""
    with get_db() as conn:
        existing = conn.execute(
            "SELECT id FROM contacts WHERE user_id = ? AND email = ?", (user_id, email)
        ).fetchone()
        if existing:
            if fields:
                sets = ", ".join(f"{k} = ?" for k in fields)
                conn.execute(
                    f"UPDATE contacts SET {sets} WHERE id = ?",
                    list(fields.values()) + [existing["id"]],
                )
            return existing["id"], False
        columns = ["user_id", "email", "domain"] + list(fields.keys())
        marks = ",".join("?" * len(columns))
        cur = conn.execute(
            f"INSERT INTO contacts ({','.join(columns)}) VALUES ({marks})",
            [user_id, email, domain] + list(fields.values()),
        )
        return cur.lastrowid, True


def list_contacts(user_id, kind=None, status=None, grade=None, search=None, limit=500):
    clauses = ["user_id = ?"]
    values = [user_id]
    if kind and kind != "all":
        clauses.append("kind = ?")
        values.append(kind)
    if status:
        clauses.append("status = ?")
        values.append(status)
    if grade:
        clauses.append("grade = ?")
        values.append(grade)
    if search:
        clauses.append("(email LIKE ? OR company LIKE ? OR first_name LIKE ?)")
        values.extend([f"%{search}%"] * 3)
    values.append(limit)
    with get_db() as conn:
        return _rows(
            conn.execute(
                f"SELECT * FROM contacts WHERE {' AND '.join(clauses)} "
                "ORDER BY created_at DESC, id DESC LIMIT ?",
                values,
            ).fetchall()
        )


def contact_counts(user_id):
    with get_db() as conn:
        rows = conn.execute(
            "SELECT kind, COUNT(*) c FROM contacts WHERE user_id = ? AND status='active' GROUP BY kind",
            (user_id,),
        ).fetchall()
        counts = {r["kind"]: r["c"] for r in rows}
        total = conn.execute(
            "SELECT COUNT(*) c FROM contacts WHERE user_id = ? AND status='active'", (user_id,)
        ).fetchone()["c"]
        unenriched = conn.execute(
            "SELECT COUNT(*) c FROM contacts WHERE user_id = ? AND status='active' "
            "AND (kind = 'unknown' OR kind = '')",
            (user_id,),
        ).fetchone()["c"]
        risky = conn.execute(
            "SELECT COUNT(*) c FROM contacts WHERE user_id = ? AND grade IN ('D','F')",
            (user_id,),
        ).fetchone()["c"]
    return {
        "total": total,
        "business": counts.get("business", 0),
        "individual": counts.get("individual", 0),
        "unknown": counts.get("unknown", 0) + counts.get("", 0),
        "unenriched": unenriched,
        "risky": risky,
    }


def contacts_for_audience(user_id, audience):
    """Resolve an audience selector to a list of sendable contacts."""
    clauses = ["c.user_id = ?", "c.status = 'active'",
               "(c.grade IS NULL OR c.grade NOT IN ('D', 'F'))"]
    values = [user_id]
    if audience in ("business", "individual"):
        clauses.append("c.kind = ?")
        values.append(audience)
    with get_db() as conn:
        return _rows(
            conn.execute(
                f"""SELECT c.* FROM contacts c
                    LEFT JOIN suppression s
                      ON s.user_id = c.user_id AND s.email = c.email
                    WHERE {' AND '.join(clauses)} AND s.id IS NULL
                    ORDER BY c.id""",
                values,
            ).fetchall()
        )


def unenriched_contacts(user_id, limit=2000):
    with get_db() as conn:
        return _rows(
            conn.execute(
                "SELECT * FROM contacts WHERE user_id = ? AND status='active' "
                "AND (kind = 'unknown' OR kind = '') LIMIT ?",
                (user_id, limit),
            ).fetchall()
        )


def ungraded_contacts(user_id, limit=2000):
    with get_db() as conn:
        return _rows(
            conn.execute(
                "SELECT * FROM contacts WHERE user_id = ? AND (grade = '' OR grade IS NULL) LIMIT ?",
                (user_id, limit),
            ).fetchall()
        )


def set_contact_status(user_id, email, status):
    with get_db() as conn:
        conn.execute(
            "UPDATE contacts SET status = ? WHERE user_id = ? AND email = ?",
            (status, user_id, email),
        )


def delete_contacts(user_id, ids):
    if not ids:
        return
    marks = ",".join("?" * len(ids))
    with get_db() as conn:
        conn.execute(
            f"DELETE FROM contacts WHERE user_id = ? AND id IN ({marks})", [user_id] + list(ids)
        )


# ==========================================================================
# domain enrichment cache
# ==========================================================================


def cached_domain(domain):
    with get_db() as conn:
        return _row(
            conn.execute("SELECT * FROM domain_cache WHERE domain = ?", (domain,)).fetchone()
        )


def cache_domain(domain, kind, industry="", company="", confidence=0.0, source="gemini"):
    with get_db() as conn:
        conn.execute(
            "INSERT INTO domain_cache (domain, kind, industry, company, confidence, source) "
            "VALUES (?,?,?,?,?,?) ON CONFLICT(domain) DO UPDATE SET "
            "kind=excluded.kind, industry=excluded.industry, company=excluded.company, "
            "confidence=excluded.confidence, source=excluded.source",
            (domain, kind, industry, company, confidence, source),
        )


# ==========================================================================
# suppression
# ==========================================================================


def suppress(user_id, email, reason):
    with get_db() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO suppression (user_id, email, reason) VALUES (?,?,?)",
            (user_id, email.strip().lower(), reason),
        )
        conn.execute(
            "UPDATE contacts SET status = 'suppressed' WHERE user_id = ? AND lower(email) = ?",
            (user_id, email.strip().lower()),
        )


def is_suppressed(user_id, email):
    with get_db() as conn:
        return (
            conn.execute(
                "SELECT 1 FROM suppression WHERE user_id = ? AND email = ?",
                (user_id, email.strip().lower()),
            ).fetchone()
            is not None
        )


def list_suppression(user_id, limit=500):
    with get_db() as conn:
        return _rows(
            conn.execute(
                "SELECT * FROM suppression WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
                (user_id, limit),
            ).fetchall()
        )


# ==========================================================================
# campaigns
# ==========================================================================


def create_campaign(user_id, **fields):
    columns = ["user_id"] + list(fields.keys())
    marks = ",".join("?" * len(columns))
    with get_db() as conn:
        cur = conn.execute(
            f"INSERT INTO campaigns ({','.join(columns)}) VALUES ({marks})",
            [user_id] + list(fields.values()),
        )
        return cur.lastrowid


def update_campaign(campaign_id, **fields):
    if not fields:
        return
    sets = ", ".join(f"{k} = ?" for k in fields)
    with get_db() as conn:
        conn.execute(
            f"UPDATE campaigns SET {sets} WHERE id = ?", list(fields.values()) + [campaign_id]
        )


def get_campaign(campaign_id, user_id=None):
    query = "SELECT * FROM campaigns WHERE id = ?"
    values = [campaign_id]
    if user_id is not None:
        query += " AND user_id = ?"
        values.append(user_id)
    with get_db() as conn:
        return _row(conn.execute(query, values).fetchone())


def list_campaigns(user_id, limit=50):
    with get_db() as conn:
        return _rows(
            conn.execute(
                "SELECT * FROM campaigns WHERE user_id = ? ORDER BY id DESC LIMIT ?",
                (user_id, limit),
            ).fetchall()
        )


def add_recipients(campaign_id, entries):
    """entries: list of (contact_id, email, variant)."""
    with get_db() as conn:
        conn.executemany(
            "INSERT INTO recipients (campaign_id, contact_id, email, variant) VALUES (?,?,?,?)",
            [(campaign_id, c, e, v) for c, e, v in entries],
        )


def queued_recipients(campaign_id, limit=None):
    query = "SELECT * FROM recipients WHERE campaign_id = ? AND status = 'queued' ORDER BY id"
    values = [campaign_id]
    if limit:
        query += " LIMIT ?"
        values.append(limit)
    with get_db() as conn:
        return _rows(conn.execute(query, values).fetchall())


def mark_recipient(recipient_id, status, error="", attempts=None):
    fields = {"status": status, "error": error, "sent_at": _now()}
    if attempts is not None:
        fields["attempts"] = attempts
    sets = ", ".join(f"{k} = ?" for k in fields)
    with get_db() as conn:
        conn.execute(
            f"UPDATE recipients SET {sets} WHERE id = ?", list(fields.values()) + [recipient_id]
        )


def get_recipient(recipient_id):
    with get_db() as conn:
        return _row(
            conn.execute("SELECT * FROM recipients WHERE id = ?", (recipient_id,)).fetchone()
        )


def campaign_recipients(campaign_id, status=None, limit=1000):
    query = "SELECT * FROM recipients WHERE campaign_id = ?"
    values = [campaign_id]
    if status:
        query += " AND status = ?"
        values.append(status)
    query += " ORDER BY id LIMIT ?"
    values.append(limit)
    with get_db() as conn:
        return _rows(conn.execute(query, values).fetchall())


def campaign_stats(campaign_id):
    with get_db() as conn:
        rows = conn.execute(
            "SELECT status, COUNT(*) c FROM recipients WHERE campaign_id = ? GROUP BY status",
            (campaign_id,),
        ).fetchall()
        by_status = {r["status"]: r["c"] for r in rows}
        events = conn.execute(
            "SELECT type, COUNT(DISTINCT recipient_id) c FROM events "
            "WHERE campaign_id = ? GROUP BY type",
            (campaign_id,),
        ).fetchall()
        by_event = {r["type"]: r["c"] for r in events}
        total_clicks = conn.execute(
            "SELECT COUNT(*) c FROM events WHERE campaign_id = ? AND type='click'",
            (campaign_id,),
        ).fetchone()["c"]

    sent = by_status.get("sent", 0)
    failed = by_status.get("failed", 0)
    queued = by_status.get("queued", 0)
    skipped = by_status.get("skipped", 0)
    total = sent + failed + queued + skipped
    opens = by_event.get("open", 0)
    clicks = by_event.get("click", 0)

    def pct(part, whole):
        return round(part / whole * 100, 1) if whole else 0.0

    return {
        "total": total,
        "sent": sent,
        "failed": failed,
        "queued": queued,
        "skipped": skipped,
        "opens": opens,
        "clicks": clicks,
        "total_clicks": total_clicks,
        "unsubscribes": by_event.get("unsubscribe", 0),
        "bounces": by_event.get("bounce", 0),
        "delivery_rate": pct(sent, sent + failed),
        "open_rate": pct(opens, sent),
        "click_rate": pct(clicks, sent),
        "progress_pct": pct(sent + failed + skipped, total),
    }


def variant_stats(campaign_id):
    """Open rate per A/B variant — the input to winner selection."""
    with get_db() as conn:
        rows = conn.execute(
            """SELECT r.variant,
                      COUNT(*) AS sent,
                      COUNT(DISTINCT CASE WHEN e.type='open' THEN e.recipient_id END) AS opens
               FROM recipients r
               LEFT JOIN events e ON e.recipient_id = r.id AND e.type='open'
               WHERE r.campaign_id = ? AND r.status = 'sent'
               GROUP BY r.variant ORDER BY r.variant""",
            (campaign_id,),
        ).fetchall()
    out = []
    for r in rows:
        sent, opens = r["sent"], r["opens"]
        out.append(
            {
                "variant": r["variant"],
                "sent": sent,
                "opens": opens,
                "open_rate": round(opens / sent * 100, 1) if sent else 0.0,
            }
        )
    return out


def non_openers(campaign_id):
    with get_db() as conn:
        return _rows(
            conn.execute(
                """SELECT r.* FROM recipients r
                   WHERE r.campaign_id = ? AND r.status = 'sent'
                     AND NOT EXISTS (
                       SELECT 1 FROM events e
                       WHERE e.recipient_id = r.id AND e.type = 'open')""",
                (campaign_id,),
            ).fetchall()
        )


# ==========================================================================
# events
# ==========================================================================


def record_event(user_id, type_, campaign_id=None, recipient_id=None, email="", meta=""):
    if isinstance(meta, (dict, list)):
        meta = json.dumps(meta)
    with get_db() as conn:
        conn.execute(
            "INSERT INTO events (user_id, campaign_id, recipient_id, email, type, meta) "
            "VALUES (?,?,?,?,?,?)",
            (user_id, campaign_id, recipient_id, email, type_, meta),
        )


def event_exists(recipient_id, type_):
    with get_db() as conn:
        return (
            conn.execute(
                "SELECT 1 FROM events WHERE recipient_id = ? AND type = ?", (recipient_id, type_)
            ).fetchone()
            is not None
        )


def click_breakdown(campaign_id, limit=15):
    with get_db() as conn:
        return _rows(
            conn.execute(
                "SELECT meta AS url, COUNT(*) AS hits, COUNT(DISTINCT recipient_id) AS people "
                "FROM events WHERE campaign_id = ? AND type='click' "
                "GROUP BY meta ORDER BY hits DESC LIMIT ?",
                (campaign_id, limit),
            ).fetchall()
        )


def engagement_by_hour(user_id, days=14):
    since = (utcnow() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    with get_db() as conn:
        return _rows(
            conn.execute(
                "SELECT CAST(strftime('%H', created_at) AS INTEGER) AS hour, COUNT(*) AS opens "
                "FROM events WHERE user_id = ? AND type='open' AND created_at >= ? "
                "GROUP BY hour ORDER BY hour",
                (user_id, since),
            ).fetchall()
        )


def account_totals(user_id):
    with get_db() as conn:
        campaigns = conn.execute(
            "SELECT COUNT(*) c FROM campaigns WHERE user_id = ?", (user_id,)
        ).fetchone()["c"]
        sent = conn.execute(
            "SELECT COUNT(*) c FROM recipients r JOIN campaigns c2 ON c2.id = r.campaign_id "
            "WHERE c2.user_id = ? AND r.status='sent'",
            (user_id,),
        ).fetchone()["c"]
        opens = conn.execute(
            "SELECT COUNT(DISTINCT recipient_id) c FROM events WHERE user_id = ? AND type='open'",
            (user_id,),
        ).fetchone()["c"]
        clicks = conn.execute(
            "SELECT COUNT(DISTINCT recipient_id) c FROM events WHERE user_id = ? AND type='click'",
            (user_id,),
        ).fetchone()["c"]
        suppressed = conn.execute(
            "SELECT COUNT(*) c FROM suppression WHERE user_id = ?", (user_id,)
        ).fetchone()["c"]
    return {
        "campaigns": campaigns,
        "sent": sent,
        "opens": opens,
        "clicks": clicks,
        "suppressed": suppressed,
        "open_rate": round(opens / sent * 100, 1) if sent else 0.0,
        "click_rate": round(clicks / sent * 100, 1) if sent else 0.0,
    }


def sent_today(user_id):
    today = utcnow().strftime("%Y-%m-%d")
    with get_db() as conn:
        return conn.execute(
            "SELECT COUNT(*) c FROM recipients r JOIN campaigns c2 ON c2.id = r.campaign_id "
            "WHERE c2.user_id = ? AND r.status='sent' AND r.sent_at LIKE ?",
            (user_id, today + "%"),
        ).fetchone()["c"]


# ==========================================================================
# jobs
# ==========================================================================


def create_job(user_id, campaign_id, type_="send", total=0, run_after=""):
    with get_db() as conn:
        cur = conn.execute(
            "INSERT INTO jobs (user_id, campaign_id, type, total, run_after) VALUES (?,?,?,?,?)",
            (user_id, campaign_id, type_, total, run_after),
        )
        return cur.lastrowid


def claim_job():
    """Atomically take the next runnable job. Returns the job dict or None."""
    now = _now()
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM jobs WHERE state = 'pending' AND (run_after = '' OR run_after <= ?) "
            "ORDER BY id LIMIT 1",
            (now,),
        ).fetchone()
        if not row:
            return None
        changed = conn.execute(
            "UPDATE jobs SET state='running', updated_at=? WHERE id = ? AND state='pending'",
            (now, row["id"]),
        ).rowcount
        if not changed:
            return None
        return dict(row)


def update_job(job_id, **fields):
    fields["updated_at"] = _now()
    sets = ", ".join(f"{k} = ?" for k in fields)
    with get_db() as conn:
        conn.execute(f"UPDATE jobs SET {sets} WHERE id = ?", list(fields.values()) + [job_id])


def get_job(job_id):
    with get_db() as conn:
        return _row(conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone())


def latest_job_for_campaign(campaign_id):
    with get_db() as conn:
        return _row(
            conn.execute(
                "SELECT * FROM jobs WHERE campaign_id = ? ORDER BY id DESC LIMIT 1",
                (campaign_id,),
            ).fetchone()
        )


def pending_ab_decisions():
    with get_db() as conn:
        return _rows(
            conn.execute(
                "SELECT * FROM campaigns WHERE ab_enabled = 1 AND status = 'ab_waiting'"
            ).fetchall()
        )


def pending_followups():
    with get_db() as conn:
        return _rows(
            conn.execute(
                "SELECT * FROM campaigns WHERE followup_days > 0 AND followup_done = 0 "
                "AND status = 'sent'"
            ).fetchall()
        )


# ==========================================================================
# api keys
# ==========================================================================


def create_api_key(user_id, label):
    key = security.new_api_key()
    with get_db() as conn:
        conn.execute(
            "INSERT INTO api_keys (user_id, label, key_hash) VALUES (?,?,?)",
            (user_id, label, security.hash_api_key(key)),
        )
    return key


def user_for_api_key(key):
    with get_db() as conn:
        row = conn.execute(
            "SELECT user_id FROM api_keys WHERE key_hash = ?", (security.hash_api_key(key),)
        ).fetchone()
    return row["user_id"] if row else None


def list_api_keys(user_id):
    with get_db() as conn:
        return _rows(
            conn.execute(
                "SELECT id, label, created_at FROM api_keys WHERE user_id = ? ORDER BY id DESC",
                (user_id,),
            ).fetchall()
        )


def delete_api_key(user_id, key_id):
    with get_db() as conn:
        conn.execute("DELETE FROM api_keys WHERE user_id = ? AND id = ?", (user_id, key_id))
