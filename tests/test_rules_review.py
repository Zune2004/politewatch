"""Tests for PW-4 review findings (B1-B3, R4-R7, P1/P2, 401/403, R5)."""
import json
import math
import time

import pytest

from helpers import Clock, Response
from politewatch import rules
from politewatch.rules import HOST_GAP_SECONDS, Rules, parse_retry_after


URL = "https://example.com/page"
HOST = "example.com"


def install_robots(monkeypatch, text="", status=200, content=None):
    calls = []

    def get(url, **kwargs):
        calls.append((url, kwargs))
        resp = Response(status, text)
        if content is not None:
            resp.content = content
        else:
            resp.content = text.encode("utf-8") if isinstance(text, str) else text
        return resp

    monkeypatch.setattr("requests.get", get)
    return calls


# --- B1: blank lines inside a group ---

def test_b1_blank_line_inside_group_does_not_end_group(monkeypatch):
    install_robots(monkeypatch, "User-agent: *\n\nDisallow: /private\n")
    allowed, reason = Rules({}).allowed("https://example.com/private/page")
    assert allowed is False
    assert "Disallow: /private" in reason


def test_b1_blank_line_between_ua_lines_before_rules_starts_new_group(monkeypatch):
    # User-agent: a\n\nUser-agent: *\nDisallow: /x  applies /x to us (politewatch is *)
    text = "User-agent: a\n\nUser-agent: *\nDisallow: /x\n"
    install_robots(monkeypatch, text)
    allowed, reason = Rules({}).allowed("https://example.com/x/page")
    assert allowed is False
    assert "Disallow: /x" in reason


# --- B2: BOM ---

def test_b2_utf8_bom_stripped(monkeypatch):
    text = "\ufeffUser-agent: *\nDisallow: /\n"
    install_robots(monkeypatch, text)
    allowed, _ = Rules({}).allowed("https://example.com/anything")
    assert allowed is False


def test_b2_misdecoded_bom_stripped(monkeypatch):
    # UTF-8 BOM decoded wrongly as ï»¿
    text = "\u00ef\u00bb\u00bfUser-agent: *\nDisallow: /\n"
    install_robots(monkeypatch, text)
    allowed, _ = Rules({}).allowed("https://example.com/anything")
    assert allowed is False


def test_b2_decodes_from_content_utf8(monkeypatch):
    # response.content has UTF-8 bytes; response.text could be wrong encoding
    content = "User-agent: *\nDisallow: /privé\n".encode("utf-8")

    def get(url, **kwargs):
        resp = Response(200, "WRONG-TEXT")
        resp.content = content
        return resp

    monkeypatch.setattr("requests.get", get)
    allowed, _ = Rules({}).allowed("https://example.com/privé/page")
    assert allowed is False


# --- B3: percent-encoding ---

def test_b3_percent_encoded_rule_blocks_non_ascii_url(monkeypatch):
    install_robots(monkeypatch, "User-agent: *\nDisallow: /caf%C3%A9\n")
    allowed, reason = Rules({}).allowed("https://example.com/café")
    assert allowed is False
    assert "Disallow: /caf%C3%A9" in reason


def test_b3_non_ascii_rule_blocks_percent_encoded_url(monkeypatch):
    install_robots(monkeypatch, "User-agent: *\nDisallow: /naïve\n")
    allowed, reason = Rules({}).allowed("https://example.com/na%C3%AFve")
    assert allowed is False
    assert "Disallow: /naïve" in reason


# --- R6: no catastrophic backtracking ---

def test_r6_wildcard_matching_is_linear_time(monkeypatch):
    pattern = "/a" + "*b" * 30 + "*"
    robots_txt = f"User-agent: *\nDisallow: {pattern}\n"
    install_robots(monkeypatch, robots_txt)
    engine = Rules({})
    path = "/a" + "b" * 2000
    start = time.perf_counter()
    allowed, _ = engine.allowed(f"https://example.com{path}")
    elapsed = time.perf_counter() - start
    assert elapsed < 0.5, f"took {elapsed:.3f}s"
    assert isinstance(allowed, bool)


# --- R7: robots.txt size ---

def test_r7_large_robots_txt_state_is_small_and_rules_apply(monkeypatch):
    # Rule near start, then 5MB of padding
    padding = "# " + ("x" * 1000) + "\n"
    body = "User-agent: *\nDisallow: /private\n" + (padding * 5000)
    assert len(body.encode("utf-8")) > 5_000_000
    install_robots(monkeypatch, body)
    state = {}
    engine = Rules(state)
    allowed, reason = engine.allowed("https://example.com/private/page")
    assert allowed is False
    assert "Disallow: /private" in reason
    # state should only store what's needed
    encoded = json.dumps(state).encode("utf-8")
    assert len(encoded) < 600_000, f"state is {len(encoded)} bytes"


# --- 401/403 on robots.txt ---

def test_401_robots_treated_as_unavailable_stay_away(monkeypatch):
    install_robots(monkeypatch, status=401)
    allowed, reason = Rules({}).allowed(URL)
    assert allowed is False
    assert "401" in reason
    assert "refuses automated access" in reason.lower() or "stay" in reason.lower() or "unavailable" in reason.lower()


def test_403_robots_treated_as_unavailable_stay_away(monkeypatch):
    install_robots(monkeypatch, status=403)
    allowed, reason = Rules({}).allowed(URL)
    assert allowed is False
    assert "403" in reason
    assert "refuses automated access" in reason


def test_404_still_means_allow_all(monkeypatch):
    install_robots(monkeypatch, status=404)
    allowed, reason = Rules({}).allowed(URL)
    assert allowed is True
    assert "404" in reason


# --- P1 / P2: Retry-After ---

def test_p1_retry_after_86400_honoured(monkeypatch):
    clock = Clock()
    engine = Rules({}, clock=clock)
    pause = engine.record_block(URL, retry_after=86400)
    assert pause == 86400
    assert engine.state["hosts"][HOST]["backoff_until"] == clock.now + 86400


def test_p2_retry_after_nan_ignored(monkeypatch):
    clock = Clock()
    engine = Rules({}, clock=clock)
    pause = engine.record_block(URL, retry_after=float("nan"))
    assert pause == 600  # falls back to own schedule
    bu = engine.state["hosts"][HOST]["backoff_until"]
    assert bu == clock.now + 600
    assert bu == bu  # not NaN


def test_p2_retry_after_inf_ignored(monkeypatch):
    clock = Clock()
    engine = Rules({}, clock=clock)
    pause = engine.record_block(URL, retry_after=float("inf"))
    assert pause == 600
    bu = engine.state["hosts"][HOST]["backoff_until"]
    assert math.isfinite(bu)


def test_p2_retry_after_neg_inf_ignored(monkeypatch):
    clock = Clock()
    engine = Rules({}, clock=clock)
    pause = engine.record_block(URL, retry_after=float("-inf"))
    assert pause == 600
    bu = engine.state["hosts"][HOST]["backoff_until"]
    assert math.isfinite(bu)


def test_p2_retry_after_negative_ignored(monkeypatch):
    clock = Clock()
    engine = Rules({}, clock=clock)
    pause = engine.record_block(URL, retry_after=-5)
    assert pause == 600
    bu = engine.state["hosts"][HOST]["backoff_until"]
    assert math.isfinite(bu)


def test_p2_parse_retry_after_nan_inf_negative():
    assert parse_retry_after("nan") is None
    assert parse_retry_after("inf") is None
    assert parse_retry_after("-inf") is None
    assert parse_retry_after("-5") is None


def test_p2_parse_retry_after_http_date():
    import email.utils

    date_str = "Wed, 21 Oct 2026 07:28:00 GMT"
    target_dt = email.utils.parsedate_to_datetime(date_str)
    clock_time = target_dt.timestamp() - 1680
    assert parse_retry_after(date_str, clock=lambda: clock_time) == 1680.0


def test_p1_backoff_until_always_finite(monkeypatch):
    clock = Clock()
    engine = Rules({}, clock=clock)
    for bad in [float("nan"), float("inf"), float("-inf"), -100, 10**20]:
        engine.record_block(URL, retry_after=bad)
        bu = engine.state["hosts"][HOST]["backoff_until"]
        assert math.isfinite(bu), f"not finite for {bad}: {bu}"


def test_p1_retry_after_capped_at_7_days(monkeypatch):
    clock = Clock()
    engine = Rules({}, clock=clock)
    pause = engine.record_block(URL, retry_after=10 * 24 * 3600)
    assert pause == 7 * 24 * 3600


# --- R4: permission watch must not starve normal watches ---

def test_r4_permission_watch_does_not_starve_normal_watch(monkeypatch):
    install_robots(monkeypatch, "User-agent: *\nAllow: /\n")
    clock = Clock()
    engine = Rules({}, clock=clock)
    perm_watch = {"name": "perm", "i_have_permission": "yes"}
    normal_watch = {"name": "normal"}

    # simulate 30 minutes: permission watch fetches every 30s, normal tries when due
    normal_fetches = []
    for t in range(0, 30 * 60, 30):
        clock.set(1_700_000_000.0 + t)
        # permission watch does its thing
        due_p, _ = engine.due(URL, perm_watch)
        if due_p:
            engine.record_attempt(URL, watch=perm_watch)
            engine.record_success(URL, watch=perm_watch)
        # normal watch tries
        due_n, _ = engine.due(URL, normal_watch)
        if due_n:
            normal_fetches.append(t)
            engine.record_attempt(URL, watch=normal_watch)
            engine.record_success(URL, watch=normal_watch)

    assert len(normal_fetches) >= 5, f"only {len(normal_fetches)} normal fetches: {normal_fetches}"
    for i in range(1, len(normal_fetches)):
        gap = normal_fetches[i] - normal_fetches[i - 1]
        assert gap >= 300, f"normal fetches too close: {normal_fetches[i-1]} -> {normal_fetches[i]}"


# --- R5: timing interface ---

def test_r5_record_attempt_accepts_watch_and_at(monkeypatch):
    clock = Clock()
    engine = Rules({}, clock=clock)
    engine.record_attempt(URL, watch={"name": "w"}, at=12345.0)
    assert engine.state["hosts"][HOST]["last_fetch"] == 12345.0


def test_r5_record_success_accepts_watch_and_at(monkeypatch):
    clock = Clock()
    engine = Rules({}, clock=clock)
    engine.record_success(URL, watch={"name": "w"}, at=12345.0)
    assert engine.state["hosts"][HOST]["last_fetch"] == 12345.0


def test_r5_record_block_accepts_watch_and_at(monkeypatch):
    clock = Clock()
    engine = Rules({}, clock=clock)
    pause = engine.record_block(URL, retry_after=None, watch={"name": "w"}, at=12345.0)
    assert engine.state["hosts"][HOST]["last_fetch"] == 12345.0
    assert engine.state["hosts"][HOST]["backoff_until"] == 12345.0 + pause


def test_r5_at_overrides_clock(monkeypatch):
    clock = Clock()
    engine = Rules({}, clock=clock)
    # advance clock far away
    clock.advance(99999)
    engine.record_attempt(URL, at=100.0)
    assert engine.state["hosts"][HOST]["last_fetch"] == 100.0
