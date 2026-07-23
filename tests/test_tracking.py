import security
import tracking


def test_open_token_round_trips():
    token = security.sign("open", 42)
    assert tracking.decode_open(token) == 42


def test_tokens_are_purpose_bound():
    # A token minted for unsubscribe must not work as an open token.
    token = security.sign("unsubscribe", {"u": 1, "e": "a@b.com", "r": 3})
    assert tracking.decode_open(token) is None


def test_forged_token_is_rejected():
    assert tracking.decode_open("not-a-real-token") is None


def test_links_are_rewritten_but_tracking_urls_are_not():
    body = "See https://example.com/pricing for details."
    rewritten = tracking.rewrite_links(body, 7)
    assert "https://example.com/pricing" not in rewritten
    assert "/t/c/" in rewritten
    # Rewriting twice must not double-wrap.
    assert tracking.rewrite_links(rewritten, 7).count("/t/c/") == 1


def test_click_token_carries_destination():
    url = tracking.click_url(9, "https://example.com/x")
    token = url.rsplit("/", 1)[-1]
    recipient_id, target = tracking.decode_click(token)
    assert recipient_id == 9 and target == "https://example.com/x"


def test_html_body_contains_pixel_and_unsubscribe():
    html = tracking.build_html("Hello there", 5, "https://example.com/u/abc")
    assert "/t/o/" in html
    assert "https://example.com/u/abc" in html
