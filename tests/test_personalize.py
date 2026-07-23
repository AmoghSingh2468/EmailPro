import personalize


def test_merge_tags_render():
    contact = {"first_name": "Priya", "company": "Northwind", "email": "p@northwind.com"}
    output = personalize.render(
        "Hi {{ first_name }} at {{ company }}", personalize.context_for(contact)
    )
    assert output == "Hi Priya at Northwind"


def test_missing_tag_renders_empty_not_error():
    output = personalize.render("Hi {{ nickname }}!", personalize.context_for({"email": "a@b.com"}))
    assert output == "Hi !"


def test_fallback_syntax_works():
    output = personalize.render(
        "Hi {{ first_name or 'there' }}", personalize.context_for({"email": "a@b.com"})
    )
    assert output == "Hi there"


def test_sandbox_blocks_attribute_escape():
    # A user-authored body must not be able to reach into the interpreter.
    output = personalize.render(
        "{{ ''.__class__.__mro__ }}", personalize.context_for({"email": "a@b.com"})
    )
    assert "class" not in output.lower()


def test_validate_catches_broken_syntax():
    ok, _ = personalize.validate("Hi {{ first_name }")
    assert not ok
