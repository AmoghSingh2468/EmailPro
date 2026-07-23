import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

os.environ["EMAILPRO_TESTING"] = "1"
os.environ["EMAILPRO_SECRET_KEY"] = "test-secret-key-not-for-production"
os.environ["EMAILPRO_DELAY"] = "0"


@pytest.fixture()
def app_ctx(tmp_path, monkeypatch):
    """A fresh application with an isolated database and outbox."""
    import config

    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setattr(config, "UPLOAD_FOLDER", str(tmp_path / "uploads"))
    monkeypatch.setattr(config, "TESTING", True)
    monkeypatch.setattr(config, "GEMINI_API_KEY", "")
    monkeypatch.setattr(config, "BASE_URL", "http://testserver")

    import db

    db.migrate()

    import app as app_module

    app_module.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    yield app_module


@pytest.fixture()
def client(app_ctx):
    return app_ctx.app.test_client()


@pytest.fixture()
def account(client):
    """A signed-in account. Returns its user id."""
    client.get("/signup")
    with client.session_transaction() as session:
        token = session["_csrf"]
    client.post("/signup", data={
        "csrf_token": token, "username": "tester",
        "password": "correct-horse", "confirm": "correct-horse",
    }, follow_redirects=True)
    with client.session_transaction() as session:
        return session["user_id"]


@pytest.fixture()
def token(client):
    client.get("/")
    with client.session_transaction() as session:
        return session.get("_csrf")
