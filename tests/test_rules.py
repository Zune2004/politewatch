import pytest
import requests

from helpers import Clock, Response
from politewatch import rules
from politewatch.rules import (
    BACKOFF_CAP_SECONDS,
    HOST_GAP_SECONDS,
    USER_AGENT,
    Rules,
    is_challenge,
    parse_retry_after,
)

URL = "https://example.com/page"
HOST = "example.com"


def install_robots(monkeypatch, text="", status=200):
    calls = []

    def get(url, **kwargs):
        calls.append((url, kwargs))
        return Response(status, text)

    monkeypatch.setattr("requests.get", get)
    return calls


def test_user_agent_names_the_tool():
    assert USER_AGENT.startswith("politewatch/0.2")
    assert "github.com/Zune2004/politewatch" in USER_AGENT


def test_robots_allows(monkeypatch):
    install_robots(monkeypatch, "User-agent: *\nAllow: /\n")
    allowed, reason = Rules({}).allowed(URL)
    assert allowed is True
    assert "robots.txt" in reason


def test_robots_disallows_and_quotes_the_rule(monkeypatch):
    install_robots(monkeypatch, "User-agent: *\nDisallow: /private\n")
    allowed, reason = Rules({}).allowed("https://example.com/private/x")
    assert allowed is False
    assert "Disallow: /private" in reason


def test_robots_404_allows_everything(monkeypatch):
    install_robots(monkeypatch, status=404)
    allowed, reason = Rules({}).allowed(URL)
    assert allowed is True
    assert "404" in reason


def test_robots_500_disallows_for_now(monkeypatch):
    install_robots(monkeypatch, status=500)
    assert Rules({}).allowed(URL)[0] is False


def test_robots_network_error_disallows_for_now(monkeypatch):
    def get(url, **kwargs):
        raise requests.ConnectionError("offline")

    monkeypatch.setattr("requests.get", get)
    assert Rules({}).allowed(URL)[0] is False


def test_robots_request_uses_our_user_agent_and_15s_timeout(monkeypatch):
    calls = install_robots(monkeypatch, "User-agent: *\nAllow: /\n")
    Rules({}).allowed(URL)
    sent_url, kwargs = calls[0]
    assert sent_url == "https://example.com/robots.txt"
    assert kwargs["headers"] == {"User-Agent": USER_AGENT}
    assert kwargs["timeout"] == 15


def test_robots_is_cached_for_24_hours(monkeypatch):
    calls = install_robots(monkeypatch, "User-agent: *\nAllow: /\n")
    clock = Clock()
    engine = Rules({}, clock=clock)
    engine.allowed(URL)
    engine.allowed(URL)
    assert len(calls) == 1
    clock.advance(rules.ROBOTS_MAX_AGE_SECONDS + 1)
    engine.allowed(URL)
    assert len(calls) == 2


def test_unavailable_robots_is_retried_next_round(monkeypatch):
    calls = install_robots(monkeypatch, status=503)
    clock = Clock()
    engine = Rules({}, clock=clock)
    engine.allowed(URL)
    engine.allowed(URL)
    assert len(calls) == 1
    clock.advance(rules.ROBOTS_UNAVAILABLE_CACHE_SECONDS + 1)
    engine.allowed(URL)
    assert len(calls) == 2


def test_robots_429_treated_as_unavailable(monkeypatch):
    calls = install_robots(monkeypatch, status=429)
    engine = Rules({})
    cached = engine._load_robots(URL)
    assert cached["status"] == "unavailable"
    assert cached["code"] == 429



def test_crawl_delay_comes_from_robots(monkeypatch):
    install_robots(monkeypatch, "User-agent: *\nCrawl-delay: 1200\n")
    assert Rules({}).crawl_delay(URL) == 1200


def test_host_gap_skips_a_second_fetch(monkeypatch):
    install_robots(monkeypatch, "User-agent: *\nAllow: /\n")
    clock = Clock()
    engine = Rules({}, clock=clock)
    assert engine.due(URL)[0] is True
    engine.record_success(URL)
    due, reason = engine.due(URL)
    assert due is False
    assert reason == "waiting (site pacing)"
    clock.advance(HOST_GAP_SECONDS + 1)
    assert engine.due(URL)[0] is True


def test_larger_crawl_delay_wins_over_the_host_gap(monkeypatch):
    install_robots(monkeypatch, "User-agent: *\nCrawl-delay: 1200\n")
    clock = Clock()
    engine = Rules({}, clock=clock)
    engine.allowed(URL)  # caches robots.txt, so pacing can see the crawl-delay
    engine.record_success(URL)
    clock.advance(HOST_GAP_SECONDS + 1)
    assert engine.due(URL)[0] is False
    clock.advance(1200)
    assert engine.due(URL)[0] is True


def test_permission_skips_robots_entirely(monkeypatch):
    def get(url, **kwargs):
        raise AssertionError("robots.txt must not be fetched")

    monkeypatch.setattr("requests.get", get)
    watch = {"name": "A", "i_have_permission": "written OK, 2026-11"}
    assert Rules({}).allowed(URL, watch)[0] is True


def test_permission_skips_the_300s_gap_but_keeps_a_30s_floor(monkeypatch):
    clock = Clock()
    engine = Rules({}, clock=clock)
    watch = {"name": "A", "i_have_permission": "written OK, 2026-11"}
    engine.record_success(URL)
    clock.advance(28.5)  # the floor minus the 1 s timer tolerance is 29 s
    assert engine.due(URL, watch)[0] is False
    clock.advance(2)
    assert engine.due(URL, watch)[0] is True


def test_a_round_a_few_ms_early_is_not_pushed_to_the_next_round(monkeypatch):
    monkeypatch.setattr("requests.get", lambda url, **kwargs: Response(404, ""))
    clock = Clock()
    engine = Rules({}, clock=clock)
    engine.record_success(URL)
    clock.advance(299.995)
    assert engine.due(URL, {"name": "A"})[0] is True
    clock.advance(-1.5)
    assert engine.due(URL, {"name": "A"})[0] is False


def test_permission_still_obeys_back_off(monkeypatch):
    clock = Clock()
    engine = Rules({}, clock=clock)
    watch = {"name": "A", "i_have_permission": "written OK, 2026-11"}
    engine.record_block(URL)
    clock.advance(301)
    due, reason = engine.due(URL, watch)
    assert due is False
    assert "back-off" in reason


def test_backoff_uses_retry_after_when_larger_than_600(monkeypatch):
    clock = Clock()
    engine = Rules({}, clock=clock)
    pause = engine.record_block(URL, retry_after=1800)
    assert pause == 1800
    assert engine.state["hosts"][HOST]["backoff_until"] == clock.now + 1800


def test_backoff_has_a_600_second_minimum(monkeypatch):
    clock = Clock()
    engine = Rules({}, clock=clock)
    assert engine.record_block(URL, retry_after=0) == 600


def test_backoff_doubles_on_repeats_and_caps_at_six_hours(monkeypatch):
    clock = Clock()
    engine = Rules({}, clock=clock)
    first = engine.record_block(URL)
    second = engine.record_block(URL)
    assert first == 600
    assert second == 1200
    for _ in range(20):
        last = engine.record_block(URL)
    assert last == BACKOFF_CAP_SECONDS


def test_success_resets_backoff(monkeypatch):
    clock = Clock()
    engine = Rules({}, clock=clock)
    engine.record_block(URL)
    assert engine.backoff(URL)[0] is True
    engine.record_success(URL)
    assert engine.backoff(URL)[0] is False
    assert engine.state["hosts"][HOST].get("backoff_level") is None


@pytest.mark.parametrize(
    "title",
    ["Just a moment...", "Attention Required! | Cloudflare", "Please solve this CAPTCHA"],
)
def test_challenge_titles_are_recognised(title):
    assert is_challenge(title) is True


def test_normal_titles_are_not_challenges():
    assert is_challenge("Example shop") is False
    assert is_challenge(None) is False


def test_block_statuses():
    assert rules.BLOCK_STATUSES == {403, 429, 503}


@pytest.mark.parametrize("value,expected", [("1200", 1200.0), ("", None), (None, None), ("soon", None)])
def test_parse_retry_after(value, expected):
    assert parse_retry_after(value) == expected


def test_parse_retry_after_http_date():
    import email.utils
    date_str = "Wed, 21 Oct 2026 07:28:00 GMT"
    target_dt = email.utils.parsedate_to_datetime(date_str)
    # Set clock to 28 minutes (1680s) before target_dt
    clock_time = target_dt.timestamp() - 1680
    assert parse_retry_after(date_str, clock=lambda: clock_time) == 1680.0
    # If date is in the past, return 0.0
    assert parse_retry_after(date_str, clock=lambda: target_dt.timestamp() + 10) == 0.0


def test_robots_wildcard_query_blocks_and_allows(monkeypatch):
    install_robots(monkeypatch, "User-agent: *\nDisallow: /*?\n")
    engine = Rules({})
    allowed1, reason1 = engine.allowed("https://example.com/items/x?frmtid=1")
    assert allowed1 is False
    assert "Disallow: /*?" in reason1
    allowed2, reason2 = engine.allowed("https://example.com/page")
    assert allowed2 is True


def test_robots_end_anchor_dollar(monkeypatch):
    install_robots(monkeypatch, "User-agent: *\nDisallow: /*.pdf$\n")
    engine = Rules({})
    assert engine.allowed("https://example.com/a.pdf")[0] is False
    assert engine.allowed("https://example.com/a.pdf?x=1")[0] is True


def test_robots_longest_match_wins(monkeypatch):
    install_robots(monkeypatch, "User-agent: *\nDisallow: /shop\nAllow: /shop/public\n")
    engine = Rules({})
    allowed, reason = engine.allowed("https://example.com/shop/public/item")
    assert allowed is True
    assert "Allow: /shop/public" in reason


def test_robots_equal_length_allow_wins(monkeypatch):
    install_robots(monkeypatch, "User-agent: *\nDisallow: /shop\nAllow: /shop\n")
    engine = Rules({})
    allowed, reason = engine.allowed("https://example.com/shop")
    assert allowed is True
    assert "Allow: /shop" in reason


def test_robots_product_token_group_overrides_star(monkeypatch):
    text = (
        "User-agent: *\n"
        "Disallow: /public\n"
        "Allow: /secret\n"
        "\n"
        "User-agent: politewatch\n"
        "Allow: /public\n"
        "Disallow: /secret\n"
    )
    install_robots(monkeypatch, text)
    engine = Rules({})
    assert engine.allowed("https://example.com/public")[0] is True
    assert engine.allowed("https://example.com/secret")[0] is False


def test_robots_txt_itself_always_allowed(monkeypatch):
    install_robots(monkeypatch, "User-agent: *\nDisallow: /\n")
    engine = Rules({})
    assert engine.allowed("https://example.com/robots.txt")[0] is True


def test_robots_empty_disallow_matches_nothing(monkeypatch):
    install_robots(monkeypatch, "User-agent: *\nDisallow:\n")
    engine = Rules({})
    assert engine.allowed("https://example.com/any")[0] is True





def test_a_versioned_politewatch_group_still_applies(monkeypatch):
    from politewatch import rules as R
    import types
    monkeypatch.setattr(R.requests, "get", lambda url, **k: types.SimpleNamespace(
        status_code=200, text="user-agent: PoliteWatch/2.0\ndisallow: /p\n\nuser-agent: *\nallow: /\n", headers={}))
    assert R.Rules({}, clock=lambda: 1.0).allowed("https://e.com/p")[0] is False
