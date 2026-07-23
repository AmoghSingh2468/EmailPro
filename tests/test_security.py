import io

import security
import store


def test_credentials_round_trip_and_are_not_plaintext():
    token = security.encrypt("hunter2-app-password")
    assert token != "hunter2-app-password"
    assert security.decrypt(token) == "hunter2-app-password"
    assert security.decrypt("garbage") == ""


def test_api_keys_are_stored_hashed(app_ctx):
    user_id = store.create_user("keyholder", "password123")
    key = store.create_api_key(user_id, "ci")
    assert store.user_for_api_key(key) == user_id
    assert store.user_for_api_key(key + "x") is None


def test_post_without_csrf_token_is_rejected(client, account):
    response = client.post("/settings", data={"sender_email": "a@b.com"})
    assert response.status_code == 400


def test_login_is_rate_limited(client):
    security.reset_rate_limits()
    client.get("/login")
    with client.session_transaction() as session:
        token = session["_csrf"]
    codes = [
        client.post("/login", data={
            "csrf_token": token, "username": "nobody", "password": "wrong"
        }).status_code
        for _ in range(12)
    ]
    assert 429 in codes


def test_attachment_filename_cannot_escape_the_upload_directory(client, account, tmp_path):
    import os

    import config

    with client.session_transaction() as session:
        token = session["_csrf"]
    client.post("/compose", data={
        "csrf_token": token,
        "subject": "Attachment path traversal check",
        "body": "Body text that is long enough for the form to accept it.",
        "audience": "all",
        "attachment": (io.BytesIO(b"payload"), "../../escaped.txt"),
    }, content_type="multipart/form-data", follow_redirects=True)

    campaign = store.list_campaigns(account)[0]
    saved = campaign["attachment_path"]
    assert saved
    # secure_filename must have flattened the traversal.
    assert ".." not in saved
    assert os.path.abspath(saved).startswith(os.path.abspath(config.UPLOAD_FOLDER))


def test_one_account_cannot_read_anothers_campaign(client, account, app_ctx):
    other = store.create_user("intruder", "password123")
    campaign_id = store.create_campaign(other, name="Private", subject="Secret")
    assert client.get(f"/campaigns/{campaign_id}").status_code == 404


def test_favicon_assets_are_served(client):
    for path in ("/static/favicon.svg", "/static/favicon.ico",
                 "/static/apple-touch-icon.png", "/static/site.webmanifest"):
        assert client.get(path).status_code == 200, path
