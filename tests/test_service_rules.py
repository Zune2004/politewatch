import random
import re
from pathlib import Path
from unittest.mock import patch

from helpers import Clock, Response
from politewatch.rules import Rules, _glob_match, _match_robots, host_key
from politewatch.state import load_state, save_state


def test_glob_against_regex():
    rng = random.Random(9309)
    for _ in range(10000):
        rule, path = ("".join(rng.choices("ab*$/", k=rng.randrange(10))) for _ in range(2))
        anchored = rule.endswith("$")
        pattern = rule[:-1] if anchored else rule
        regex = ".*".join(map(re.escape, pattern.split("*")))
        expected = re.fullmatch(regex, path) if anchored else re.match(regex, path)
        assert _glob_match(pattern, path, anchored) == (expected is not None), (rule, path)


def test_encoded_star_and_internal_dollar():
    rules = "User-agent: *\nDisallow: /a$b%2A$"
    assert not _match_robots(rules, "https://site.test/a$b%2a")[0]
    assert _match_robots(rules, "https://site.test/a$bmore")[0]
    assert _match_robots(rules, "https://site.test/a$b%2Ax")[0]


def test_shared_gap_and_backoff_separate_services():
    clock = Clock()
    r = Rules({}, clock)
    http = "http://site.test/a"
    https = "https://site.test/a"
    with patch("requests.get", side_effect=[
        Response(200, "User-agent: *\nCrawl-delay: 900\nDisallow: /a"),
        Response(404), Response(403),
    ]) as get:
        assert not r.allowed(http)[0]
        assert r.allowed(https)[0]
        assert not r.allowed("https://site.test:8443/a")[0]
        assert not r.allowed("http://site.test:80/a")[0]
        assert r.allowed("https://site.test:443/a")[0]
        assert get.call_count == 3
        r.record_attempt(https)
        assert r.wait_seconds(http) == 900
        assert r.wait_seconds(https) == 900
        r.record_block(http)
        assert r.backoff(https) == (True, clock.now + 600)


def test_idn_nontransitional_and_invalid():
    assert host_key("https://fa\xdf.test:8443/") == "xn--fa-hia.test:8443"
    assert host_key("https://\u2603.test/") == "\u2603.test"


def test_short_and_capped_refusal():
    clock = Clock()
    r = Rules({}, clock)
    with patch("requests.get", side_effect=[
        Response(401, headers={"Retry-After": "10"}),
        Response(401, headers={"Retry-After": "999999"}),
    ]):
        assert r.robots_info("https://a.test")["next_fetch_at"] == clock.now + 600
        assert r.robots_info("https://b.test")["next_fetch_at"] == clock.now + 604800


def test_legacy_aliases_and_refusal(tmp_path):
    clock = Clock(1800000000)
    state = load_state(Path(__file__).with_name("legacy_state.json"))
    r = Rules(state, clock)
    save_state(tmp_path / "state.json", state)
    r = Rules(load_state(tmp_path / "state.json"), clock)
    url = "https://xn--bcher-kva.test/private"
    assert r.backoff(url) == (True, 1800000600)
    assert r.wait_seconds(url, {"i_have_permission": "owner"}) == 600
    assert state["hosts"]["xn--bcher-kva.test"]["backoff_level"] == 1
    with patch("requests.get", side_effect=[Response(403)]) as get:
        clock.advance(599)
        assert not r.allowed("https://deny.test")[0]
        assert not r.allowed("http://deny.test")[0]
        get.assert_not_called()
        clock.advance(1)
        assert r.wait_seconds(url) == 350  # the old Crawl-delay still counts
        info = r.robots_info("http://deny.test")
        assert info["next_fetch_at"] == 1800001800
        assert info["refusal_level"] == 2


def test_after_the_update_pages_are_not_blocked_for_a_day():
    clock = Clock(1800000000)
    r = Rules(load_state(Path(__file__).with_name("legacy_state.json")), clock)
    rules = "User-agent: *\nDisallow: /private"
    with patch("requests.get", side_effect=[Response(200, rules), Response(404)]) as get:
        for _ in range(2):
            assert r.allowed("https://b\xfccher.test/public")[0]
            assert not r.allowed("https://b\xfccher.test/private")[0]
        assert get.call_count == 1  # asked once, then kept for a day
        assert r.allowed("http://b\xfccher.test/private")[0]
        assert get.call_count == 2
