import preflight


def test_clean_message_scores_well():
    result = preflight.run(
        "A shorter route for your dispatch runs",
        "Hi {{ first_name }},\n\n" + ("We rebuilt how routing works for teams like yours "
        "and cut a manual step out of the process. Happy to walk you through it. " * 3),
        sender_email="me@northwind.com",
    )
    assert result["score"] >= 70
    assert not result["blocking"]


def test_spam_vocabulary_is_penalised():
    clean = preflight.run("Quarterly update", "Here is the update. " * 20,
                          sender_email="me@x.com")
    spammy = preflight.run(
        "ACT NOW!!! FREE MONEY GUARANTEE!!!",
        "CLICK HERE for your FREE GIFT! 100% FREE! No credit check! " * 5,
        sender_email="me@x.com",
    )
    assert spammy["score"] < clean["score"]
    assert any("Spam-trigger" in d["name"] for d in spammy["deductions"])


def test_missing_subject_is_heavily_penalised():
    result = preflight.run("", "Some body text here that is long enough. " * 10)
    assert any("Missing subject" in d["name"] for d in result["deductions"])


def test_missing_unsubscribe_is_flagged():
    result = preflight.run("Hello there friends", "Body. " * 40, has_unsubscribe=False)
    assert any("unsubscribe" in d["name"].lower() for d in result["deductions"])


def test_link_shorteners_are_flagged():
    result = preflight.run(
        "Have a look at this update",
        "Read more at https://bit.ly/abc123 when you have a moment. " * 8,
    )
    assert any("shorten" in d["name"].lower() for d in result["deductions"])


def test_score_never_leaves_range():
    result = preflight.run("$$$ FREE MONEY WINNER $$$", "ACT NOW!!!!! " * 30)
    assert 0 <= result["score"] <= 100
    assert result["grade"] in list("ABCDF")
