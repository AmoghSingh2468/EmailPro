import store


def test_api_requires_a_key(client, account):
    assert client.get("/api/v1/contacts").status_code == 401


def test_api_lists_and_creates_contacts(client, account):
    key = store.create_api_key(account, "test")
    headers = {"Authorization": f"Bearer {key}"}

    created = client.post("/api/v1/contacts", json={
        "email": "api@northwind.com", "first_name": "Api", "company": "Northwind",
    }, headers=headers)
    assert created.status_code == 201

    listed = client.get("/api/v1/contacts", headers=headers)
    emails = [c["email"] for c in listed.get_json()["contacts"]]
    assert "api@northwind.com" in emails


def test_api_rejects_invalid_addresses(client, account):
    key = store.create_api_key(account, "test")
    response = client.post("/api/v1/contacts", json={"email": "nope"},
                           headers={"Authorization": f"Bearer {key}"})
    assert response.status_code == 400


def test_api_preflight_scores_a_draft(client, account):
    key = store.create_api_key(account, "test")
    response = client.post("/api/v1/preflight", json={
        "subject": "A reasonable subject line here",
        "body": "A body with enough words in it to look like a real message. " * 5,
        "sender_email": "me@northwind.com",
    }, headers={"Authorization": f"Bearer {key}"})
    data = response.get_json()
    assert 0 <= data["score"] <= 100
    assert data["grade"] in list("ABCDF")
