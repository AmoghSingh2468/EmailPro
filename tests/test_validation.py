import validation


def test_syntax_rejects_obvious_junk():
    assert validation.is_valid_syntax("priya@northwind.com")
    assert not validation.is_valid_syntax("priya@@northwind.com")
    assert not validation.is_valid_syntax("no-at-sign.com")
    assert not validation.is_valid_syntax("trailing..dots@x.com")
    assert not validation.is_valid_syntax("")


def test_role_accounts_are_detected():
    assert validation.is_role_account("info@acme.com")
    assert validation.is_role_account("no-reply@acme.com")
    assert not validation.is_role_account("priya.sharma@acme.com")


def test_grades_reflect_risk():
    # MX lookups are disabled under EMAILPRO_TESTING, so grades come from
    # syntax, provider reputation and local-part shape alone.
    assert validation.grade("priya@northwind.com")[0] == "B"
    assert validation.grade("info@northwind.com")[0] == "B"
    assert validation.grade("throwaway@mailinator.com")[0] == "D"
    assert validation.grade("not-an-email")[0] == "F"


def test_clean_list_dedupes_case_insensitively():
    cleaned = validation.clean_list(
        ["A@x.com", "a@x.com", "  b@x.com  ", "junk", None, ""]
    )
    assert cleaned == ["A@x.com", "b@x.com"]
