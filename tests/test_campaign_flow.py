"""
End-to-end tests against the real campaign engine.

These do not mock the transport. They run the actual worker with the dry-run
transport, which writes real RFC-822 files, so the code path under test is
the same one a production send takes right up to the socket.
"""

import io

import store
import worker


def _post(client, url, data):
    with client.session_transaction() as session:
        data["csrf_token"] = session["_csrf"]
    return client.post(url, data=data, follow_redirects=True)


def _import_contacts(client, rows):
    csv_bytes = ("email,first_name,company\n" + "\n".join(rows)).encode()
    with client.session_transaction() as session:
        token = session["_csrf"]
    return client.post(
        "/contacts/import",
        data={"csrf_token": token, "csv_file": (io.BytesIO(csv_bytes), "list.csv")},
        content_type="multipart/form-data",
        follow_redirects=True,
    )


def test_import_grades_and_enriches(client, account):
    _import_contacts(client, [
        "priya@northwind.com,Priya,Northwind",
        "sam@gmail.com,Sam,",
        "info@acme.co.uk,,Acme",
        "broken-address,,",
    ])
    worker.drain()

    counts = store.contact_counts(account)
    assert counts["total"] == 3          # the invalid row is dropped
    assert counts["individual"] >= 1     # gmail.com resolves to individual
    assert counts["business"] >= 2

    contacts = store.list_contacts(account)
    assert all(c["grade"] for c in contacts), "every address should be graded"
    assert any(c["role_account"] for c in contacts), "info@ should be a role account"
    assert any(c["first_name"] == "Priya" for c in contacts)


def test_full_dispatch_writes_messages_and_records_events(client, account):
    _import_contacts(client, ["a@northwind.com,Ann,Northwind", "b@acme.com,Bob,Acme"])
    worker.drain()

    _post(client, "/compose", {
        "name": "Test run",
        "subject": "A shorter route for your dispatch runs",
        "body": "Hi {{ first_name or 'there' }},\n\nSee https://example.com/pricing for details.\n\nThanks.",
        "audience": "all",
    })
    campaign = store.list_campaigns(account)[0]

    # Sending is refused until the campaign has been inspected.
    _post(client, f"/campaigns/{campaign['id']}/send", {})
    assert store.campaign_stats(campaign["id"])["total"] == 0

    _post(client, f"/campaigns/{campaign['id']}/preflight", {})
    assert store.get_campaign(campaign["id"])["preflight_score"] > 0

    _post(client, f"/campaigns/{campaign['id']}/send", {})
    worker.drain()

    stats = store.campaign_stats(campaign["id"])
    assert stats["sent"] == 2
    assert stats["failed"] == 0
    assert store.get_campaign(campaign["id"])["status"] == "sent"


def test_open_and_click_are_recorded_once(client, account):
    _import_contacts(client, ["a@northwind.com,Ann,Northwind"])
    worker.drain()
    _post(client, "/compose", {
        "subject": "A quick note about your dispatch runs",
        "body": "Hello, please read https://example.com/x for the details we discussed.",
        "audience": "all",
    })
    campaign = store.list_campaigns(account)[0]
    _post(client, f"/campaigns/{campaign['id']}/preflight", {})
    _post(client, f"/campaigns/{campaign['id']}/send", {})
    worker.drain()

    recipient = store.campaign_recipients(campaign["id"])[0]

    import security
    open_token = security.sign("open", recipient["id"])
    client.get(f"/t/o/{open_token}.gif")
    client.get(f"/t/o/{open_token}.gif")   # a second load must not double count

    assert store.campaign_stats(campaign["id"])["opens"] == 1

    click_token = security.sign("click", {"r": recipient["id"], "u": "https://example.com/x"})
    response = client.get(f"/t/c/{click_token}")
    assert response.status_code == 302
    assert response.headers["Location"] == "https://example.com/x"
    assert store.campaign_stats(campaign["id"])["clicks"] == 1


def test_unsubscribe_suppresses_and_excludes_from_future_sends(client, account):
    _import_contacts(client, ["a@northwind.com,Ann,Northwind", "b@acme.com,Bob,Acme"])
    worker.drain()

    import security
    token = security.sign("unsubscribe", {"u": account, "e": "a@northwind.com", "r": None})

    with client.session_transaction() as session:
        csrf = session["_csrf"]
    client.post(f"/u/{token}", data={"csrf_token": csrf})

    assert store.is_suppressed(account, "a@northwind.com")
    remaining = [c["email"] for c in store.contacts_for_audience(account, "all")]
    assert "a@northwind.com" not in remaining
    assert "b@acme.com" in remaining


def test_ab_test_splits_the_audience_and_picks_a_winner(client, account):
    _import_contacts(client, [f"user{i}@northwind.com,User{i},Northwind" for i in range(10)])
    worker.drain()

    _post(client, "/compose", {
        "subject": "A shorter route for your dispatch runs",
        "body": "Hello there, this is a reasonably long body for the inspection to score. " * 3,
        "audience": "all",
        "ab_enabled": "on",
        "ab_variants": "A shorter route for your runs\nCutting a step from your process",
        "ab_fraction": "0.5",
        "ab_wait_minutes": "0",
    })
    campaign = store.list_campaigns(account)[0]
    _post(client, f"/campaigns/{campaign['id']}/preflight", {})
    _post(client, f"/campaigns/{campaign['id']}/send", {})
    worker.drain()

    # Only the test group goes out first, split across both variants.
    variants = store.variant_stats(campaign["id"])
    assert {v["variant"] for v in variants} == {"A", "B"}
    assert store.get_campaign(campaign["id"])["status"] == "ab_waiting"

    # Give variant A an open so it wins deterministically.
    a_recipient = next(r for r in store.campaign_recipients(campaign["id"]) if r["variant"] == "A")
    store.record_event(account, "open", campaign["id"], a_recipient["id"], a_recipient["email"])

    worker.decide_ab_winners()
    worker.drain()

    decided = store.get_campaign(campaign["id"])
    assert decided["ab_winner"] == "A shorter route for your runs"
    assert store.campaign_stats(campaign["id"])["sent"] == 10


def test_suppressed_contacts_are_skipped_mid_run(client, account):
    _import_contacts(client, ["a@northwind.com,Ann,", "b@acme.com,Bob,"])
    worker.drain()
    store.suppress(account, "b@acme.com", "test")

    _post(client, "/compose", {
        "subject": "A note about your dispatch runs today",
        "body": "Hello there, this body is long enough to pass the inspection cleanly. " * 3,
        "audience": "all",
    })
    campaign = store.list_campaigns(account)[0]
    _post(client, f"/campaigns/{campaign['id']}/preflight", {})
    _post(client, f"/campaigns/{campaign['id']}/send", {})
    worker.drain()

    stats = store.campaign_stats(campaign["id"])
    assert stats["sent"] == 1


def test_follow_up_targets_only_non_openers(client, account):
    _import_contacts(client, ["a@northwind.com,Ann,", "b@acme.com,Bob,"])
    worker.drain()
    _post(client, "/compose", {
        "subject": "A note about your dispatch runs today",
        "body": "Hello there, this body is long enough to pass the inspection cleanly. " * 3,
        "audience": "all",
        "followup_days": "0",
    })
    campaign = store.list_campaigns(account)[0]
    _post(client, f"/campaigns/{campaign['id']}/preflight", {})
    _post(client, f"/campaigns/{campaign['id']}/send", {})
    worker.drain()

    recipients = store.campaign_recipients(campaign["id"])
    store.record_event(account, "open", campaign["id"], recipients[0]["id"], recipients[0]["email"])

    store.update_campaign(campaign["id"], followup_days=1, followup_subject="Re: following up",
                          finished_at="2000-01-01 00:00:00", followup_done=0)
    worker.schedule_followups()
    worker.drain()

    campaigns = store.list_campaigns(account)
    follow = next(c for c in campaigns if c["parent_id"] == campaign["id"])
    assert store.campaign_stats(follow["id"])["sent"] == 1


def test_disposable_addresses_are_held_back(client, account):
    _import_contacts(client, [
        "real@northwind.com,Real,Northwind",
        "throwaway@mailinator.com,Junk,",
    ])
    worker.drain()
    audience = [c["email"] for c in store.contacts_for_audience(account, "all")]
    assert "real@northwind.com" in audience
    assert "throwaway@mailinator.com" not in audience
