import json
import re
from pathlib import Path
from urllib.parse import urlparse

import pytest
import requests

from helpers import Clock, Response, install_fake_playwright, page
from politewatch import cli
from politewatch.config import ConfigError, load_watches
from politewatch.fetch import FetchError, RobotsDisallowedError, fetch_page
from politewatch.rules import Rules
from politewatch.state import load_state


def write_watches(tmp_path, text):
    path = tmp_path / "watches.yml"
    path.write_text(text, encoding="utf-8")
    return path


def install_notify(monkeypatch):
    sent = []

    def fake(title, message, url=None, priority=4):
        sent.append({"title": title, "message": message, "url": url, "priority": priority})
        return ["fake"]

    monkeypatch.setattr(cli, "notify", fake)
    return sent


# -----------------------------------------------------------------------------
# Point 1: B4 permission on a cross-host redirect
# -----------------------------------------------------------------------------

def test_b4_cross_host_redirect_checks_robots(monkeypatch):
    """i_have_permission applies only to the watch's own host.
    A redirect to a different host must check that host's robots.txt."""
    clock = Clock()
    rules = Rules({}, clock=clock)

    def get(url, **kwargs):
        if url == "https://source.com/start":
            return Response(302, "", {"Location": "https://other.com/secret"})
        if url == "https://other.com/robots.txt":
            return Response(200, "User-agent: *\nDisallow: /secret\n")
        if url == "https://other.com/secret":
            return Response(200, "should not be reached")
        raise AssertionError(f"unexpected request to {url}")

    monkeypatch.setattr("requests.get", get)
    watch = {
        "name": "cross-test",
        "url": "https://source.com/start",
        "i_have_permission": "written consent 2026-01-01",
    }
    with pytest.raises(RobotsDisallowedError) as exc_info:
        fetch_page(watch, rules)
    assert exc_info.value.target_url == "https://other.com/secret"


def test_b4_cross_host_redirect_checks_pacing(monkeypatch):
    """A redirect to a different host is checked against that host's pacing."""
    clock = Clock()
    rules = Rules({}, clock=clock)
    # Simulate that other.com was fetched 10 seconds ago
    rules.record_success("https://other.com/prev", at=clock.now - 10)

    def get(url, **kwargs):
        if url == "https://source.com/start":
            return Response(302, "", {"Location": "https://other.com/page"})
        if url == "https://other.com/robots.txt":
            return Response(200, "User-agent: *\nAllow: /\n")
        return Response(200, "content")

    monkeypatch.setattr("requests.get", get)
    watch = {
        "name": "cross-test",
        "url": "https://source.com/start",
        "i_have_permission": "written consent 2026-01-01",
    }
    with pytest.raises(FetchError) as exc_info:
        fetch_page(watch, rules)
    assert "pacing" in str(exc_info.value).lower() or "waiting" in str(exc_info.value).lower()


# -----------------------------------------------------------------------------
# Point 2: B5 browser redirects
# -----------------------------------------------------------------------------

def test_b5_browser_resolves_redirects_with_plain_requests_before_goto(monkeypatch):
    """Before opening in browser, resolve redirects with plain requests.
    If disallowed, browser must not open the disallowed URL."""
    clock = Clock()
    rules = Rules({}, clock=clock)

    def get(url, **kwargs):
        if url == "https://example.com/start":
            return Response(302, "", {"Location": "https://example.com/private"})
        if url == "https://example.com/robots.txt":
            return Response(200, "User-agent: *\nDisallow: /private\n")
        return Response(200, "ok")

    monkeypatch.setattr("requests.get", get)

    # If Playwright launches, goto must never be called on /private
    browser_goto_calls = []

    class FakePage:
        url = "https://example.com/private"
        def route(self, pattern, handler): pass
        def goto(self, url, **kwargs):
            browser_goto_calls.append(url)
            return type("Resp", (), {"status": 200})()
        def title(self): return "Title"
        def content(self): return "<p>should not see</p>"

    class FakeBrowser:
        def new_page(self, **kwargs): return FakePage()
        def close(self): pass

    class FakePlaywright:
        chromium = type("Chromium", (), {"launch": lambda self: FakeBrowser()})()
        def __enter__(self): return self
        def __exit__(self, *args): pass

    install_fake_playwright(monkeypatch, lambda: FakePlaywright())

    watch = {"name": "browser-test", "url": "https://example.com/start", "browser": True}
    with pytest.raises(RobotsDisallowedError) as exc_info:
        fetch_page(watch, rules)

    assert exc_info.value.target_url == "https://example.com/private"
    assert browser_goto_calls == []  # goto was NEVER called!


def test_b5_browser_disallowed_post_goto_url_discarded(monkeypatch):
    """After goto, if page.url differs and is disallowed, discard content and raise."""
    clock = Clock()
    rules = Rules({}, clock=clock)

    def get(url, **kwargs):
        if url == "https://example.com/start":
            return Response(200, "ok")
        if url == "https://example.com/robots.txt":
            return Response(200, "User-agent: *\nDisallow: /client-side-target\n")
        return Response(200, "ok")

    monkeypatch.setattr("requests.get", get)

    class FakePage:
        # Page starts at start, but JS redirects it to client-side-target
        url = "https://example.com/client-side-target"
        def route(self, pattern, handler): pass
        def goto(self, url, **kwargs): return type("Resp", (), {"status": 200})()
        def title(self): return "Title"
        def content(self): return "<p>secret content</p>"

    class FakeBrowser:
        def new_page(self, **kwargs): return FakePage()
        def close(self): pass

    class FakePlaywright:
        chromium = type("Chromium", (), {"launch": lambda self: FakeBrowser()})()
        def __enter__(self): return self
        def __exit__(self, *args): pass

    install_fake_playwright(monkeypatch, lambda: FakePlaywright())

    watch = {"name": "browser-test", "url": "https://example.com/start", "browser": True}
    with pytest.raises(RobotsDisallowedError) as exc_info:
        fetch_page(watch, rules)

    assert exc_info.value.target_url == "https://example.com/client-side-target"


# -----------------------------------------------------------------------------
# Point 3: B6 browser sub-requests
# -----------------------------------------------------------------------------

def test_b6_browser_subrequests_aborted_and_counted(monkeypatch, capsys):
    """Sub-requests disallowed by robots.txt are aborted and counted."""
    clock = Clock()
    rules = Rules({}, clock=clock)

    def get(url, **kwargs):
        if url == "https://example.com/robots.txt":
            return Response(200, "User-agent: *\nDisallow: /api/secret\n")
        return Response(200, "ok")

    monkeypatch.setattr("requests.get", get)

    aborted = []
    fulfilled = []

    class FakeRouteResponse:
        status = 200
        headers = {}

    class FakeRequest:
        def __init__(self, url, resource_type):
            self.url = url
            self.resource_type = resource_type

    class FakeRoute:
        def __init__(self, request):
            self.request = request
        def abort(self):
            aborted.append(self.request.url)
        def continue_(self):
            raise AssertionError("N4: routes are fetched explicitly, not continued")
        def fetch(self, **kwargs):
            return FakeRouteResponse()
        def fulfill(self, response=None):
            fulfilled.append(self.request.url)

    class FakePage:
        url = "https://example.com/page"
        def __init__(self):
            self._route_handler = None
        def route(self, pattern, handler):
            self._route_handler = handler
        def goto(self, url, **kwargs):
            # Trigger sub-requests
            self._route_handler(FakeRoute(FakeRequest("https://example.com/app.js", "script")))
            self._route_handler(FakeRoute(FakeRequest("https://example.com/api/secret", "fetch")))
            self._route_handler(FakeRoute(FakeRequest("https://example.com/style.css", "stylesheet")))
            return type("Resp", (), {"status": 200})()
        def title(self): return "Title"
        def content(self): return "<p>page content</p>"
        def wait_for_load_state(self, state, timeout=None): pass

    class FakeBrowser:
        def new_page(self, **kwargs): return FakePage()
        def close(self): pass

    class FakePlaywright:
        chromium = type("Chromium", (), {"launch": lambda self: FakeBrowser()})()
        def __enter__(self): return self
        def __exit__(self, *args): pass

    install_fake_playwright(monkeypatch, lambda: FakePlaywright())

    watch = {"name": "browser-test", "url": "https://example.com/page", "browser": True}
    content, status = fetch_page(watch, rules)

    assert "https://example.com/api/secret" in aborted
    assert "https://example.com/app.js" in fulfilled
    out = capsys.readouterr().out
    assert "blocked 1 requests disallowed by robots.txt" in out


# -----------------------------------------------------------------------------
# Point 4: P5 redirect refusal alerts once
# -----------------------------------------------------------------------------

def test_p5_redirect_refusal_alerts_once_and_keeps_pacing(tmp_path, clock, monkeypatch):
    """A redirect to a disallowed URL alerts once, names the target, and records host last fetch."""
    sent = install_notify(monkeypatch)

    def get(url, **kwargs):
        if url == "https://example.com/robots.txt":
            return Response(200, "User-agent: *\nDisallow: /disallowed\n")
        if url == "https://example.com/start":
            return Response(302, "", {"Location": "/disallowed"})
        return Response(200, "ok")

    monkeypatch.setattr("requests.get", get)

    text = "watches:\n  - name: R\n    url: https://example.com/start\n"
    watches = write_watches(tmp_path, text)
    state_path = tmp_path / "state.json"

    # Round 1: alerts
    rc = cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock)
    assert rc == 0
    assert len(sent) == 1
    assert sent[0]["title"] == "Not allowed by robots.txt: R"
    assert "https://example.com/disallowed" in sent[0]["url"] or "https://example.com/disallowed" in sent[0]["message"]

    # Host last_fetch must be recorded in state
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["hosts"]["example.com"]["last_fetch"] == clock.now

    # Round 2: 30s later -> not due yet (pacing)
    clock.advance(30)
    rc = cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock)
    assert rc == 0
    assert len(sent) == 1  # no new alert

    # Round 3: 301s later -> due, re-checks, still disallowed, does NOT alert again
    clock.advance(300)
    rc = cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock)
    assert rc == 0
    assert len(sent) == 1  # STILL only 1 alert


# -----------------------------------------------------------------------------
# Point 5: P3 dry-run keeps pacing
# -----------------------------------------------------------------------------

def test_p3_dry_run_keeps_pacing(tmp_path, clock, monkeypatch, capsys):
    """5 dry runs 30s apart on one host make at most one page request."""
    requests_made = []

    def get(url, **kwargs):
        requests_made.append(url)
        if url == "https://example.com/robots.txt":
            return Response(200, "User-agent: *\nAllow: /\n")
        return Response(200, "<html><body><div id='x'>text</div></body></html>")

    monkeypatch.setattr("requests.get", get)
    text = "watches:\n  - name: W\n    url: https://example.com/page\n    selector: '#x'\n"
    watches = write_watches(tmp_path, text)
    state_path = tmp_path / "state.json"

    for _ in range(5):
        rc = cli.main(
            ["run", "--watches", str(watches), "--state", str(state_path), "--dry-run"],
            clock=clock,
        )
        assert rc == 0
        clock.advance(30)

    # Only 1 request to /page across all 5 dry runs!
    page_requests = [u for u in requests_made if u == "https://example.com/page"]
    assert len(page_requests) == 1

    # State file must exist and have hosts data, but NO page text
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert "hosts" in state and "example.com" in state["hosts"]
    assert "pages" not in state or "W" not in state["pages"] or "text" not in state["pages"]["W"]


# -----------------------------------------------------------------------------
# Point 6: P4 check-url pacing and cache
# -----------------------------------------------------------------------------

def test_p4_check_url_pacing_and_cache(tmp_path, clock, monkeypatch, capsys):
    """3 check-url calls in a row with different selectors make exactly one page request."""
    requests_made = []

    def get(url, **kwargs):
        requests_made.append(url)
        if url == "https://example.com/robots.txt":
            return Response(200, "User-agent: *\nAllow: /\n")
        return Response(200, "<html><body><h1 id='h'>Heading</h1><p id='p'>Para</p></body></html>")

    monkeypatch.setattr("requests.get", get)
    state_path = tmp_path / "state.json"

    # Call 1: selector h
    rc1 = cli.main(["check-url", "https://example.com/page", "--selector", "#h", "--state", str(state_path)], clock=clock)
    assert rc1 == 0
    assert "Heading" in capsys.readouterr().out

    # Call 2: selector p (within 10 minutes)
    clock.advance(5)
    rc2 = cli.main(["check-url", "https://example.com/page", "--selector", "#p", "--state", str(state_path)], clock=clock)
    assert rc2 == 0
    out2 = capsys.readouterr().out
    assert "Para" in out2
    assert "(cached copy from 5 s ago, no new request)" in out2

    # Call 3: no selector (within 10 minutes)
    clock.advance(10)
    rc3 = cli.main(["check-url", "https://example.com/page", "--state", str(state_path)], clock=clock)
    assert rc3 == 0
    out3 = capsys.readouterr().out
    assert "(cached copy from 15 s ago, no new request)" in out3

    page_requests = [u for u in requests_made if u == "https://example.com/page"]
    assert len(page_requests) == 1


def test_p4_check_url_waiting_when_not_due(tmp_path, clock, monkeypatch, capsys):
    """If host is not due and there is no cached copy, print waiting and exit 0."""
    monkeypatch.setattr("requests.get", lambda url, **kwargs: Response(200, "User-agent: *\nAllow: /\n"))
    state_path = tmp_path / "state.json"

    # Seed state: host was contacted 30 seconds ago
    state = {"hosts": {"example.com": {"last_fetch": clock.now - 30}}}
    state_path.write_text(json.dumps(state), encoding="utf-8")

    rc = cli.main(["check-url", "https://example.com/uncached", "--state", str(state_path)], clock=clock)
    assert rc == 0
    out = capsys.readouterr().out
    assert "waiting: this site was contacted 30 s ago; try again in 270 s" in out


# -----------------------------------------------------------------------------
# Point 7: R2 bad regex or selector
# -----------------------------------------------------------------------------

def test_r2_bad_ignore_regex_rejected(tmp_path):
    text = "watches:\n  - name: W\n    url: https://example.com/\n    ignore: ['[']\n"
    with pytest.raises(ConfigError) as exc_info:
        load_watches(write_watches(tmp_path, text))
    assert "ignore" in str(exc_info.value)
    assert "W" in str(exc_info.value)


def test_r2_bad_selector_rejected(tmp_path):
    text = "watches:\n  - name: W\n    url: https://example.com/\n    selector: 'div:'\n"
    with pytest.raises(ConfigError) as exc_info:
        load_watches(write_watches(tmp_path, text))
    assert "selector" in str(exc_info.value)
    assert "W" in str(exc_info.value)


def test_r2_unexpected_exception_caught_in_run_round(tmp_path, clock, monkeypatch):
    """Unexpected exception in checking one watch counts as failure, others are checked, state saved."""
    text = (
        "watches:\n"
        "  - name: Bad\n    url: https://example.com/bad\n"
        "  - name: Good\n    url: https://example.com/good\n"
    )
    watches = write_watches(tmp_path, text)
    state_path = tmp_path / "state.json"

    def fake_fetch(watch, rules):
        if watch["name"] == "Bad":
            raise RuntimeError("unexpected explosion")
        return "<html><body>ok</body></html>", 200

    monkeypatch.setattr(cli, "fetch_page", fake_fetch)
    monkeypatch.setattr("requests.get", lambda url, **kwargs: Response(200, "User-agent: *\nAllow: /\n"))

    rc = cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock)
    assert rc == 1  # Failed watch makes run exit 1

    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["pages"]["Bad"]["failures"] == 1
    assert "unexpected explosion" in state["pages"]["Bad"]["last_error"]
    assert "Good" in state["pages"]  # Good watch was still checked!


# -----------------------------------------------------------------------------
# Point 8: R3 corrupt state
# -----------------------------------------------------------------------------

def test_r3_corrupt_state_renamed_and_starts_empty(tmp_path, capsys):
    state_path = tmp_path / "state.json"
    state_path.write_text('{"pages": { unclosed', encoding="utf-8")

    loaded = load_state(state_path)
    assert loaded == {}

    # Corrupt file must have been moved to state.json.corrupt-<YYYYMMDDHHMMSS>
    corrupt_files = list(tmp_path.glob("state.json.corrupt-*"))
    assert len(corrupt_files) == 1
    assert corrupt_files[0].read_text(encoding="utf-8") == '{"pages": { unclosed'

    out_or_err = capsys.readouterr()
    assert "corrupt" in (out_or_err.err + out_or_err.out).lower()


def test_r3_non_object_state_renamed_and_starts_empty(tmp_path):
    state_path = tmp_path / "state.json"
    state_path.write_text('[1, 2, 3]', encoding="utf-8")

    loaded = load_state(state_path)
    assert loaded == {}
    corrupt_files = list(tmp_path.glob("state.json.corrupt-*"))
    assert len(corrupt_files) == 1


# -----------------------------------------------------------------------------
# Point 9: R5 timing
# -----------------------------------------------------------------------------

def test_r5_timing_slow_fetch_does_not_skip_round(tmp_path, clock, monkeypatch):
    """With --every 300 simulated and a 5s fetch, a watch with every: 300 is fetched every round."""
    fetch_times = []

    def fake_fetch(watch, rules):
        fetch_times.append(clock.now)
        clock.advance(5)  # 5 second fetch!
        return "<html><body><div id='x'>text</div></body></html>", 200

    monkeypatch.setattr(cli, "fetch_page", fake_fetch)
    monkeypatch.setattr("requests.get", lambda url, **kwargs: Response(200, "User-agent: *\nAllow: /\n"))

    text = "watches:\n  - name: W\n    url: https://example.com/page\n    every: 300\n"
    watches = write_watches(tmp_path, text)
    state_path = tmp_path / "state.json"

    # Round 1 at t=0
    clock.set(1_000.0)
    cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock)

    # Next round scheduled from round start: 1000 + 300 = 1300
    clock.set(1_300.0)
    cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock)

    assert fetch_times == [1_000.0, 1_300.0]  # Fetched in BOTH rounds!


def test_r5_timing_one_second_jitter_slack(tmp_path, clock, monkeypatch):
    """1 second of slack is allowed when comparing a watch's every (timer jitter)."""
    fetched = []

    def fake_fetch(watch, rules):
        fetched.append(clock.now)
        return "<html><body><div id='x'>text</div></body></html>", 200

    monkeypatch.setattr(cli, "fetch_page", fake_fetch)
    monkeypatch.setattr("requests.get", lambda url, **kwargs: Response(200, "User-agent: *\nAllow: /\n"))

    text = "watches:\n  - name: W\n    url: https://example.com/page\n    every: 600\n"
    watches = write_watches(tmp_path, text)
    state_path = tmp_path / "state.json"

    clock.set(1_000.0)
    cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock)

    # Round arrives 0.5s early due to jitter: t = 1599.5 (host gap 300s passed, watch 600s within 1s slack)
    clock.set(1_599.5)
    cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock)

    assert len(fetched) == 2


# -----------------------------------------------------------------------------
# Point 10: R1 exit code
# -----------------------------------------------------------------------------

def test_r1_exit_code_1_and_state_saved_on_failure(tmp_path, clock, monkeypatch):
    """politewatch run exits 1 when a watch failed, but saves the state first."""
    def get(url, **kwargs):
        if url == "https://example.com/robots.txt":
            return Response(200, "User-agent: *\nAllow: /\n")
        return Response(500, "server error")

    monkeypatch.setattr("requests.get", get)
    text = "watches:\n  - name: W\n    url: https://example.com/broken\n"
    watches = write_watches(tmp_path, text)
    state_path = tmp_path / "state.json"

    rc = cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock)
    assert rc == 1
    assert state_path.exists()
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["pages"]["W"]["failures"] == 1
    assert "500" in state["pages"]["W"]["last_error"]
