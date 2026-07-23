import enrichment
import store


def test_free_providers_classify_as_individual():
    assert enrichment.heuristic_domain("gmail.com")["kind"] == "individual"
    assert enrichment.heuristic_domain("northwind.com")["kind"] == "business"
    assert enrichment.heuristic_domain("mit.edu")["industry"] == "education"


def test_domains_are_cached_not_reclassified(app_ctx):
    first = enrichment.classify_domains(["northwind.com"])
    assert store.cached_domain("northwind.com") is not None
    second = enrichment.classify_domains(["northwind.com"])
    assert first["northwind.com"]["kind"] == second["northwind.com"]["kind"]


def test_names_are_derived_from_the_local_part():
    assert enrichment._guess_names("priya.sharma@x.com") == ("Priya", "Sharma")
    assert enrichment._guess_names("info@x.com") == ("", "")


def test_enrichment_fills_contact_attributes(app_ctx):
    user_id = store.create_user("enricher", "password123")
    store.upsert_contact(user_id, "priya.sharma@northwind.com")
    store.upsert_contact(user_id, "sam@gmail.com")

    counts = enrichment.enrich_contacts(user_id, store.unenriched_contacts(user_id))
    assert counts["total"] == 2

    rows = {c["email"]: c for c in store.list_contacts(user_id)}
    assert rows["priya.sharma@northwind.com"]["kind"] == "business"
    assert rows["priya.sharma@northwind.com"]["first_name"] == "Priya"
    assert rows["sam@gmail.com"]["kind"] == "individual"
    assert rows["sam@gmail.com"]["confidence"] > 0
