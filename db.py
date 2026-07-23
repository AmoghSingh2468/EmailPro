"""
SQLite connection handling and schema migrations.

Migrations are a plain ordered list applied against PRAGMA user_version,
so upgrading an existing database is a single call to `migrate()` with no
external tooling. Alembic would be the right answer once this moves to
Postgres; for a single-file SQLite deployment it would be ceremony.
"""

import os
import sqlite3
from contextlib import contextmanager

import config

_SCHEMA = [
    # -- 1: accounts ------------------------------------------------------
    """
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT UNIQUE NOT NULL,
        password_hash TEXT NOT NULL,
        sender_email TEXT DEFAULT '',
        sender_name TEXT DEFAULT '',
        transport TEXT DEFAULT 'console',
        credential_enc TEXT DEFAULT '',
        email_delay INTEGER DEFAULT 3,
        daily_cap INTEGER DEFAULT 450,
        dedupe_enabled INTEGER DEFAULT 1,
        verify_on_import INTEGER DEFAULT 1,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS contacts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        email TEXT NOT NULL,
        domain TEXT DEFAULT '',
        first_name TEXT DEFAULT '',
        last_name TEXT DEFAULT '',
        company TEXT DEFAULT '',
        kind TEXT DEFAULT 'unknown',
        industry TEXT DEFAULT '',
        seniority TEXT DEFAULT '',
        role_account INTEGER DEFAULT 0,
        region TEXT DEFAULT '',
        confidence REAL DEFAULT 0,
        enriched_by TEXT DEFAULT '',
        grade TEXT DEFAULT '',
        grade_reason TEXT DEFAULT '',
        status TEXT DEFAULT 'active',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(user_id, email),
        FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
    );
    CREATE INDEX IF NOT EXISTS idx_contacts_user ON contacts(user_id, status);
    CREATE INDEX IF NOT EXISTS idx_contacts_kind ON contacts(user_id, kind);

    CREATE TABLE IF NOT EXISTS campaigns (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        name TEXT DEFAULT '',
        subject TEXT DEFAULT '',
        body TEXT DEFAULT '',
        audience TEXT DEFAULT 'all',
        status TEXT DEFAULT 'draft',
        preflight_score INTEGER DEFAULT 0,
        preflight_json TEXT DEFAULT '',
        attachment_path TEXT DEFAULT '',
        ab_enabled INTEGER DEFAULT 0,
        ab_variants TEXT DEFAULT '',
        ab_fraction REAL DEFAULT 0.3,
        ab_wait_minutes INTEGER DEFAULT 60,
        ab_winner TEXT DEFAULT '',
        ab_decided_at TEXT DEFAULT '',
        followup_days INTEGER DEFAULT 0,
        followup_subject TEXT DEFAULT '',
        followup_done INTEGER DEFAULT 0,
        parent_id INTEGER DEFAULT NULL,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        started_at TEXT DEFAULT '',
        finished_at TEXT DEFAULT '',
        FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
    );
    CREATE INDEX IF NOT EXISTS idx_campaigns_user ON campaigns(user_id, created_at);

    CREATE TABLE IF NOT EXISTS recipients (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        campaign_id INTEGER NOT NULL,
        contact_id INTEGER,
        email TEXT NOT NULL,
        variant TEXT DEFAULT 'A',
        status TEXT DEFAULT 'queued',
        attempts INTEGER DEFAULT 0,
        error TEXT DEFAULT '',
        sent_at TEXT DEFAULT '',
        FOREIGN KEY(campaign_id) REFERENCES campaigns(id) ON DELETE CASCADE
    );
    CREATE INDEX IF NOT EXISTS idx_recipients_campaign ON recipients(campaign_id, status);

    CREATE TABLE IF NOT EXISTS events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        campaign_id INTEGER,
        recipient_id INTEGER,
        email TEXT DEFAULT '',
        type TEXT NOT NULL,
        meta TEXT DEFAULT '',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    );
    CREATE INDEX IF NOT EXISTS idx_events_campaign ON events(campaign_id, type);
    CREATE INDEX IF NOT EXISTS idx_events_recipient ON events(recipient_id, type);

    CREATE TABLE IF NOT EXISTS suppression (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        email TEXT NOT NULL,
        reason TEXT DEFAULT '',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(user_id, email)
    );

    CREATE TABLE IF NOT EXISTS jobs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        campaign_id INTEGER,
        type TEXT DEFAULT 'send',
        state TEXT DEFAULT 'pending',
        progress INTEGER DEFAULT 0,
        total INTEGER DEFAULT 0,
        message TEXT DEFAULT '',
        run_after TEXT DEFAULT '',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT DEFAULT CURRENT_TIMESTAMP
    );
    CREATE INDEX IF NOT EXISTS idx_jobs_state ON jobs(state, run_after);

    CREATE TABLE IF NOT EXISTS domain_cache (
        domain TEXT PRIMARY KEY,
        kind TEXT DEFAULT '',
        industry TEXT DEFAULT '',
        company TEXT DEFAULT '',
        confidence REAL DEFAULT 0,
        source TEXT DEFAULT '',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS api_keys (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        label TEXT DEFAULT '',
        key_hash TEXT NOT NULL,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    );
    CREATE INDEX IF NOT EXISTS idx_apikeys_hash ON api_keys(key_hash);
    """,
]


@contextmanager
def get_db():
    directory = os.path.dirname(config.DB_PATH)
    if directory:
        os.makedirs(directory, exist_ok=True)
    conn = sqlite3.connect(config.DB_PATH, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def migrate():
    """Apply any migrations the database hasn't seen yet."""
    with get_db() as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        for index, script in enumerate(_SCHEMA, start=1):
            if index > version:
                conn.executescript(script)
                conn.execute(f"PRAGMA user_version = {index}")


def reset():
    """Drop the database file entirely. Used by the test suite."""
    if os.path.exists(config.DB_PATH):
        os.remove(config.DB_PATH)
    for suffix in ("-wal", "-shm"):
        path = config.DB_PATH + suffix
        if os.path.exists(path):
            os.remove(path)
