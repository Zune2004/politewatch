"""Tests for the leaks found by review 2 (bug ids N1-N15 in REVIEW-2.md)."""

import io
import sys
import types
from pathlib import Path

import pytest

from helpers import Clock, Response
from politewatch import cli
from politewatch.fetch import FetchError, RobotsDisallowedError, fetch_page
from politewatch.rules import Rules, host_key


URL = "https://example.com/page"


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


def install_fake_playwright(monkeypatch, make_page):
    """A fake Playwright package, injected through sys.modules (no real package needed)."""
    state = {"launched": 0, "page_kwargs": {}}

    class FakeBrowser:
        def new_page(self, **kwargs):
            state["page_kwargs"].update(kwargs)
            return make_page()

        def close(self):
            pass

    class FakePlaywright:
        def __init__(self):
            self.chromium = types.SimpleNamespace(launch=self._launch)

        def _launch(self):
            state["launched"] += 1
            return FakeBrowser()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    api = types.ModuleType("playwright.sync_api")
    api.Error = Exception
    api.sync_playwright = lambda: FakePlaywright()
    package = types.ModuleType("playwright")
    package.sync_api = api
    monkeypatch.setitem(sys.modules, "playwright", package)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", api)
    return state


class RouteResponse:
    def __init__(self, status=200, headers=None):
        self.status = status
        self.headers = headers or {}


class FakeRequest:
    def __init__(self, url, resource_type="fetch"):
        self.url = url
        self.resource_type = resource_type


class FakeRoute:
    def __init__(self, request, response=None, error=None):
        self.request = request
        self.response = response
        self.error = error

    def fetch(self, **kwargs):
        if self.error:
            raise self.error
        if kwargs.get("url", self.request.url) != self.request.url:
            return RouteResponse()  # the redirect target itself answers 200
        return self.response or RouteResponse()

    def fulfill(self, response=None):
        self.request.fulfilled = response

    def abort(self):
        self.request.aborted = True

    def continue_(self):
        self.request.continued = True


# ---------------------------------------------------------------------------
# N1: ';' path parameters are matched exactly as sent
# ---------------------------------------------------------------------------


def test_n1_semicolon_path_parameters_are_blocked(monkeypatch):
    def get(url, **kwargs):
        return Response(200, "User-agent: *\nDisallow: /*;jsessionid\nDisallow: /shop;\n")

    monkeypatch.setattr("requests.get", get)
    engine = Rules({})
    assert engine.allowed("https://example.com/item;jsessionid=abc")[0] is False
    assert engine.allowed("https://example.com/shop;x=1")[0] is False
    assert engine.allowed("https://example.com/item")[0] is True


def test_n1_run_does_not_fetch_a_semicolon_path(tmp_path, clock, monkeypatch, capsys):
    def get(url, **kwargs):
        if url == "https://example.com/robots.txt":
            return Response(200, "User-agent: *\nDisallow: /*;jsessionid\n")
        raise AssertionError(f"unexpected request to {url}")

    monkeypatch.setattr("requests.get", get)
    sent = install_notify(monkeypatch)
    text = "watches:\n  - name: A\n    url: https://example.com/item;jsessionid=abc\n"
    watches = write_watches(tmp_path, text)
    state_path = tmp_path / "state.json"
    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 0
    out = capsys.readouterr().out
    assert "not allowed" in out
    assert sent and sent[0]["title"] == "Not allowed by robots.txt: A"


# ---------------------------------------------------------------------------
# N2: redirect targets are paced
# ---------------------------------------------------------------------------


def test_n2_redirect_target_gets_one_request_per_300s(tmp_path, clock, monkeypatch, capsys):
    times = []

    def get(url, **kwargs):
        if url.endswith("/robots.txt"):
            return Response(200, "User-agent: *\nAllow: /\n")
        if url == "https://a.test/start":
            return Response(302, "", {"Location": "https://z.test/page"})
        if url == "https://c.test/start":
            return Response(302, "", {"Location": "https://z.test/page"})
        if url == "https://z.test/page":
            times.append(clock.now)
        return Response(200, "<html><body><div id='x'>z</div></body></html>")

    monkeypatch.setattr("requests.get", get)
    install_notify(monkeypatch)
    text = (
        "watches:\n"
        "  - name: A\n    url: https://a.test/start\n    selector: '#x'\n"
        "  - name: C\n    url: https://c.test/start\n    selector: '#x'\n"
        "  - name: Z\n    url: https://z.test/page\n    selector: '#x'\n"
    )
    watches = write_watches(tmp_path, text)
    state_path = tmp_path / "state.json"
    for _ in range(31):
        cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock)
        clock.advance(30)

    assert len(times) >= 2
    out = capsys.readouterr().out
    assert "A: baseline saved" in out
    assert "waiting (site pacing" in out


def test_n2_redirect_target_times_are_at_least_300s_apart(tmp_path, clock, monkeypatch):
    times = []

    def get(url, **kwargs):
        if url.endswith("/robots.txt"):
            return Response(200, "User-agent: *\nAllow: /\n")
        if url == "https://a.test/start":
            return Response(302, "", {"Location": "https://z.test/page"})
        if url == "https://c.test/start":
            return Response(302, "", {"Location": "https://z.test/page"})
        if url == "https://z.test/page":
            times.append(clock.now)
        return Response(200, "<html><body><div id='x'>z</div></body></html>")

    monkeypatch.setattr("requests.get", get)
    install_notify(monkeypatch)
    text = (
        "watches:\n"
        "  - name: A\n    url: https://a.test/start\n    selector: '#x'\n"
        "  - name: C\n    url: https://c.test/start\n    selector: '#x'\n"
        "  - name: Z\n    url: https://z.test/page\n    selector: '#x'\n"
    )
    watches = write_watches(tmp_path, text)
    state_path = tmp_path / "state.json"
    for _ in range(31):
        cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock)
        clock.advance(30)

    assert len(times) >= 2
    for earlier, later in zip(times, times[1:]):
        assert later - earlier >= 300


# ---------------------------------------------------------------------------
# N3: i_have_permission does not travel to another host
# ---------------------------------------------------------------------------


def test_n3_permission_pace_does_not_travel(tmp_path, clock, monkeypatch):
    times = []

    def get(url, **kwargs):
        if url.endswith("/robots.txt"):
            return Response(200, "User-agent: *\nAllow: /\n")
        if url == "https://a.test/status":
            return Response(302, "", {"Location": "https://z.test/page"})
        if url == "https://z.test/page":
            times.append(clock.now)
        return Response(200, "<html><body><div id='x'>z</div></body></html>")

    monkeypatch.setattr("requests.get", get)
    install_notify(monkeypatch)
    text = (
        "watches:\n"
        "  - name: A\n    url: https://a.test/status\n    selector: '#x'\n"
        "    every: 30\n    i_have_permission: 'written OK from a.test, 2026-11'\n"
    )
    watches = write_watches(tmp_path, text)
    state_path = tmp_path / "state.json"
    for _ in range(31):
        cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock)
        clock.advance(30)

    assert len(times) >= 2  # the redirect target was still fetched, just politely
    for earlier, later in zip(times, times[1:]):
        assert later - earlier >= 300


# ---------------------------------------------------------------------------
# N4 + N9: browser redirects never bypass robots.txt
# ---------------------------------------------------------------------------


def test_n4_browser_subrequest_redirect_into_disallowed_path_is_aborted(monkeypatch):
    clock = Clock()
    rules = Rules({}, clock=clock)

    def get(url, **kwargs):
        if url == "https://example.com/robots.txt":
            return Response(200, "User-agent: *\nDisallow: /private\n")
        return Response(200, "<html><body>page</body></html>")

    monkeypatch.setattr("requests.get", get)

    allowed_route = FakeRoute(
        FakeRequest("https://example.com/ok/data", "fetch"),
        RouteResponse(302, {"location": "/private/data"}),
    )
    ok_route = FakeRoute(
        FakeRequest("https://example.com/ok/data2", "fetch"),
        RouteResponse(302, {"location": "/ok/final"}),
    )
    seen = {}

    class FakePage:
        url = "https://example.com/page"

        def route(self, pattern, handler):
            seen["handler"] = handler

        def goto(self, url, **kwargs):
            seen["handler"](allowed_route)
            seen["handler"](ok_route)
            return RouteResponse(200)

        def title(self):
            return "Example"

        def content(self):
            return "<p>page</p>"

        def wait_for_load_state(self, state, timeout=None):
            pass

    install_fake_playwright(monkeypatch, lambda: FakePage())
    content, status = fetch_page(
        {"name": "B", "url": "https://example.com/page", "browser": True}, rules
    )

    assert getattr(allowed_route.request, "aborted", False) is True
    assert getattr(allowed_route.request, "fulfilled", None) is None
    assert getattr(ok_route.request, "fulfilled", None) is not None
    assert content == "<p>page</p>"


# ---------------------------------------------------------------------------
# N5: service workers are blocked
# ---------------------------------------------------------------------------


def test_n5_browser_context_blocks_service_workers(monkeypatch):
    clock = Clock()
    rules = Rules({}, clock=clock)

    def get(url, **kwargs):
        if url == "https://example.com/robots.txt":
            return Response(200, "User-agent: *\nAllow: /\n")
        return Response(200, "<html><body>page</body></html>")

    monkeypatch.setattr("requests.get", get)

    class FakePage:
        url = "https://example.com/page"

        def route(self, pattern, handler):
            pass

        def goto(self, url, **kwargs):
            return RouteResponse(200)

        def title(self):
            return "Example"

        def content(self):
            return "<p>page</p>"

        def wait_for_load_state(self, state, timeout=None):
            pass

    state = install_fake_playwright(monkeypatch, lambda: FakePage())
    fetch_page({"name": "B", "url": "https://example.com/page", "browser": True}, rules)
    assert state["page_kwargs"].get("service_workers") == "block"


# ---------------------------------------------------------------------------
# N6: the browser pre-check obeys block statuses
# ---------------------------------------------------------------------------


def test_n6_browser_precheck_429_stops_before_chromium(monkeypatch):
    clock = Clock()
    rules = Rules({}, clock=clock)

    def get(url, **kwargs):
        if url == "https://example.com/robots.txt":
            return Response(200, "User-agent: *\nAllow: /\n")
        return Response(429, "slow down", {"Retry-After": "3600"})

    monkeypatch.setattr("requests.get", get)
    state = install_fake_playwright(monkeypatch, lambda: (_ for _ in ()).throw(AssertionError("page opened")))
    with pytest.raises(FetchError) as caught:
        fetch_page({"name": "B", "url": "https://example.com/page", "browser": True}, rules)
    assert caught.value.status == 429
    assert caught.value.retry_after == 3600
    assert state["launched"] == 0


# ---------------------------------------------------------------------------
# N7: a challenge page in plain mode backs off
# ---------------------------------------------------------------------------


def test_n7_plain_challenge_page_raises_challenge_error(monkeypatch):
    def get(url, **kwargs):
        if url == "https://example.com/robots.txt":
            return Response(200, "User-agent: *\nAllow: /\n")
        return Response(200, "<html><head><title>Just a moment...</title></head><body></body></html>")

    monkeypatch.setattr("requests.get", get)
    with pytest.raises(FetchError) as caught:
        fetch_page({"name": "A", "url": "https://example.com/page"}, Rules({}))
    assert caught.value.challenge is True
    assert "just a moment" in str(caught.value).lower()


def test_n7_plain_challenge_page_saves_no_baseline(tmp_path, clock, monkeypatch, capsys):
    def get(url, **kwargs):
        if url == "https://example.com/robots.txt":
            return Response(200, "User-agent: *\nAllow: /\n")
        return Response(200, "<html><head><title>Just a moment...</title></head><body></body></html>")

    monkeypatch.setattr("requests.get", get)
    install_notify(monkeypatch)
    text = "watches:\n  - name: A\n    url: https://example.com/page\n"
    watches = write_watches(tmp_path, text)
    state_path = tmp_path / "state.json"
    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 1
    out = capsys.readouterr().out
    assert "baseline saved" not in out
    import json

    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert "text" not in state["pages"]["A"]
    assert state["hosts"]["example.com"]["backoff_until"] == clock.now + 600


# ---------------------------------------------------------------------------
# N8: Windows output encoding
# ---------------------------------------------------------------------------


def test_n8_cp1252_stdout_does_not_crash(monkeypatch):
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="cp1252", errors="strict")
    monkeypatch.setattr(sys, "stdout", stream)
    monkeypatch.setattr(sys, "stderr", stream)

    assert cli.main(["--version"]) == 0
    print("▼ →")
    stream.flush()

    assert raw.getvalue().decode("utf-8").replace("\r\n", "\n").strip() == "0.2.0\n▼ →"


# ---------------------------------------------------------------------------
# N10: one host key per site
# ---------------------------------------------------------------------------


def test_n10_host_key_variants_share_one_pacing_key():
    assert host_key("https://Example.com:443/a") == "example.com"
    assert host_key("https://example.com./b") == "example.com"
    assert host_key("https://user@example.com/c") == "example.com"
    assert host_key("http://example.com:80/d") == "example.com"
    assert host_key("http://example.com:8080/d") == "example.com:8080"


def test_n10_host_key_variants_share_pacing(clock):
    engine = Rules({}, clock=clock)
    engine.record_success("https://example.com/a")
    assert engine.due("https://Example.com:443/b")[0] is False
    assert engine.due("https://example.com./c")[0] is False
    assert engine.due("https://user@example.com/d")[0] is False


# ---------------------------------------------------------------------------
# N11: robots.txt refusals back off
# ---------------------------------------------------------------------------


def test_n11_robots_403_backs_off_and_doubles(monkeypatch, clock):
    calls = []

    def get(url, **kwargs):
        calls.append(url)
        return Response(403, "")

    monkeypatch.setattr("requests.get", get)
    engine = Rules({}, clock=clock)
    engine.allowed(URL)
    assert len(calls) == 1
    entry = engine.state["hosts"]["example.com"]["robots"]
    assert entry["next_fetch_at"] == clock.now + 600

    clock.advance(599)
    engine.allowed(URL)
    assert len(calls) == 1  # still backing off

    clock.advance(2)
    engine.allowed(URL)
    assert len(calls) == 2
    entry = engine.state["hosts"]["example.com"]["robots"]
    assert entry["next_fetch_at"] == clock.now + 1200


def test_n11_robots_403_caps_at_24_hours(monkeypatch, clock):
    def get(url, **kwargs):
        return Response(403, "")

    monkeypatch.setattr("requests.get", get)
    engine = Rules({}, clock=clock)
    for index in range(12):
        engine.allowed(URL)
        if index < 11:
            clock.advance(24 * 60 * 60)
    entry = engine.state["hosts"]["example.com"]["robots"]
    assert entry["next_fetch_at"] - clock.now == 24 * 60 * 60


def test_n11_robots_429_honours_retry_after(monkeypatch, clock):
    calls = []

    def get(url, **kwargs):
        calls.append(url)
        if len(calls) == 1:
            return Response(429, "", {"Retry-After": "3600"})
        return Response(200, "User-agent: *\nAllow: /\n")

    monkeypatch.setattr("requests.get", get)
    engine = Rules({}, clock=clock)
    assert engine.allowed(URL)[0] is False
    assert engine.state["hosts"]["example.com"]["robots"]["next_fetch_at"] == clock.now + 3600

    clock.advance(600)
    assert engine.allowed(URL)[0] is False
    assert len(calls) == 1

    clock.advance(3001)
    assert engine.allowed(URL)[0] is True
    assert len(calls) == 2


def test_n11_run_log_says_robots_refuses(tmp_path, clock, monkeypatch, capsys):
    calls = []

    def get(url, **kwargs):
        calls.append(url)
        return Response(403, "")

    monkeypatch.setattr("requests.get", get)
    install_notify(monkeypatch)
    text = "watches:\n  - name: A\n    url: https://example.com/page\n"
    watches = write_watches(tmp_path, text)
    state_path = tmp_path / "state.json"
    cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock)
    out = capsys.readouterr().out
    assert "robots.txt refuses automated access (HTTP 403)" in out
    assert "unavailable" not in out
    clock.advance(301)
    cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock)
    assert len(calls) == 1  # a 403 robots.txt is not re-requested after 5 minutes


# ---------------------------------------------------------------------------
# N12: a blocked navigation is reported as a robots refusal, not a weird error
# ---------------------------------------------------------------------------


def test_n12_blocked_navigation_reports_the_blocked_url(monkeypatch):
    clock = Clock()
    rules = Rules({}, clock=clock)

    def get(url, **kwargs):
        if url == "https://example.com/robots.txt":
            return Response(200, "User-agent: *\nDisallow: /private\n")
        return Response(200, "<html><body>page</body></html>")

    monkeypatch.setattr("requests.get", get)
    doc = FakeRoute(FakeRequest("https://example.com/private/page", "document"))

    class FakePage:
        url = "https://example.com/page"

        def route(self, pattern, handler):
            self._handler = handler

        def goto(self, url, **kwargs):
            self._handler(doc)
            self.url = "chrome-error://chromewebdata/"
            return None

        def title(self):
            return ""

        def content(self):
            return ""

        def wait_for_load_state(self, state, timeout=None):
            pass

    install_fake_playwright(monkeypatch, lambda: FakePage())
    with pytest.raises(RobotsDisallowedError) as caught:
        fetch_page({"name": "B", "url": "https://example.com/page", "browser": True}, rules)
    assert caught.value.target_url == "https://example.com/private/page"
    assert (
        "navigation to a page robots.txt disallows was blocked: "
        "https://example.com/private/page" in str(caught.value)
    )


# ---------------------------------------------------------------------------
# N13: round timing uses the round's start
# ---------------------------------------------------------------------------


def test_n13_slow_watch_does_not_push_the_next_watch_a_round(tmp_path, clock, monkeypatch):
    fetched = []

    def fake_fetch(watch, rules):
        fetched.append((watch["name"], clock.now))
        clock.advance(3)
        return "<html><body><div id='x'>text</div></body></html>", 200

    monkeypatch.setattr(cli, "fetch_page", fake_fetch)
    monkeypatch.setattr("requests.get", lambda url, **kwargs: Response(404, ""))
    text = (
        "watches:\n"
        "  - name: A\n    url: https://a.test/a\n    selector: '#x'\n    every: 300\n"
        "  - name: B\n    url: https://b.test/b\n    selector: '#x'\n    every: 300\n"
    )
    watches = write_watches(tmp_path, text)
    state_path = tmp_path / "state.json"
    clock.set(1_000.0)
    cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock)
    clock.set(1_300.0)
    cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock)

    assert [name for name, _time in fetched] == ["A", "B", "A", "B"]
    round_two_b = [time for name, time in fetched if name == "B"][1]
    assert 1_300.0 <= round_two_b < 1_310.0


# ---------------------------------------------------------------------------
# N15: robustness
# ---------------------------------------------------------------------------


def test_n15_wrong_type_in_host_state_resets_with_one_warning(tmp_path, clock, monkeypatch, capsys):
    def get(url, **kwargs):
        if url.endswith("/robots.txt"):
            return Response(404, "")
        return Response(200, "<html><body><div id='x'>text</div></body></html>")

    monkeypatch.setattr("requests.get", get)
    install_notify(monkeypatch)
    text = "watches:\n  - name: A\n    url: https://example.com/page\n    selector: '#x'\n"
    watches = write_watches(tmp_path, text)
    state_path = tmp_path / "state.json"
    state_path.write_text(
        '{"hosts": {"example.com": {"last_fetch": "soon"}}, "pages": {}}', encoding="utf-8"
    )
    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 0
    clock.advance(301)
    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 0
    out = capsys.readouterr()
    assert "resetting host entry" in (out.out + out.err)


def test_n15_wrong_type_in_page_state_resets_with_one_warning(tmp_path, clock, monkeypatch, capsys):
    monkeypatch.setattr("requests.get", lambda url, **kwargs: Response(404, ""))
    monkeypatch.setattr(
        cli, "fetch_page", lambda watch, rules: ("<html><body><div id='x'>t</div></body></html>", 200)
    )
    install_notify(monkeypatch)
    text = "watches:\n  - name: A\n    url: https://example.com/page\n    selector: '#x'\n"
    watches = write_watches(tmp_path, text)
    state_path = tmp_path / "state.json"
    state_path.write_text('{"pages": {"A": {"last_check": "soon"}}}', encoding="utf-8")
    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 0
    out = capsys.readouterr()
    assert "resetting page entry" in (out.out + out.err)


def test_n15_check_url_rejects_non_http_url(tmp_path, capsys):
    assert cli.main(["check-url", "ftp://example.com/file", "--state", str(tmp_path / "s.json")]) == 2
    err = capsys.readouterr().err
    assert "http://" in err
    assert "ftp://example.com/file" in err


def test_n15_disallowed_check_url_saves_the_robots_cache(tmp_path, clock, monkeypatch, capsys):
    calls = []

    def get(url, **kwargs):
        calls.append(url)
        return Response(200, "User-agent: *\nDisallow: /private\n")

    monkeypatch.setattr("requests.get", get)
    state_path = tmp_path / "state.json"
    for _ in range(2):
        rc = cli.main(["check-url", "https://example.com/private", "--state", str(state_path)], clock=clock)
        assert rc == 0
        clock.advance(5)
    assert calls == ["https://example.com/robots.txt"]


# ---------------------------------------------------------------------------
# N2/N3/N14: run says when to come back
# ---------------------------------------------------------------------------


def test_n14_run_says_when_to_come_back_for_site_pacing(tmp_path, clock, monkeypatch, capsys):
    monkeypatch.setattr("requests.get", lambda url, **kwargs: Response(404, ""))
    monkeypatch.setattr(
        cli, "fetch_page", lambda watch, rules: ("<html><body><div id='x'>t</div></body></html>", 200)
    )
    install_notify(monkeypatch)
    text = (
        "watches:\n"
        "  - name: A\n    url: https://example.com/a\n    selector: '#x'\n"
        "  - name: B\n    url: https://example.com/b\n    selector: '#x'\n"
    )
    watches = write_watches(tmp_path, text)
    state_path = tmp_path / "state.json"
    cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock)
    out = capsys.readouterr().out
    assert "waiting (site pacing, try again in 300 s)" in out


def test_n14_run_says_when_to_come_back_for_backoff(tmp_path, clock, monkeypatch, capsys):
    monkeypatch.setattr("requests.get", lambda url, **kwargs: Response(404, ""))
    monkeypatch.setattr(
        cli,
        "fetch_page",
        lambda watch, rules: (_ for _ in ()).throw(FetchError(503, "HTTP 503", retry_after=1200)),
    )
    install_notify(monkeypatch)
    text = "watches:\n  - name: A\n    url: https://example.com/page\n    selector: '#x'\n"
    watches = write_watches(tmp_path, text)
    state_path = tmp_path / "state.json"
    cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock)
    clock.advance(301)
    cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock)
    out = capsys.readouterr().out
    assert "waiting (back-off, try again in 899 s)" in out


# ---------------------------------------------------------------------------
# Point 15: help text tells the truth
# ---------------------------------------------------------------------------


def test_help_text_says_what_is_saved(capsys):
    with pytest.raises(SystemExit):
        cli.main(["check-url", "--help"])
    out = capsys.readouterr().out
    assert "show one URL (saves only pacing and a 10-minute page cache)" in out

    with pytest.raises(SystemExit):
        cli.main(["run", "--help"])
    out = capsys.readouterr().out
    assert "keep no page text (pacing is saved)" in " ".join(out.split())


# ---------------------------------------------------------------------------
# Point 16: tests run without Playwright installed
# ---------------------------------------------------------------------------


def test_browser_fetch_runs_with_fake_modules_and_no_real_playwright(monkeypatch):
    monkeypatch.setitem(sys.modules, "playwright", None)  # make a real import fail
    monkeypatch.delitem(sys.modules, "playwright.sync_api", raising=False)

    def get(url, **kwargs):
        if url == "https://example.com/robots.txt":
            return Response(200, "User-agent: *\nAllow: /\n")
        return Response(200, "<html><body>page</body></html>")

    monkeypatch.setattr("requests.get", get)

    class FakePage:
        url = "https://example.com/page"

        def route(self, pattern, handler):
            pass

        def goto(self, url, **kwargs):
            return RouteResponse(200)

        def title(self):
            return "Example"

        def content(self):
            return "<p>page</p>"

        def wait_for_load_state(self, state, timeout=None):
            pass

    install_fake_playwright(monkeypatch, lambda: FakePage())
    content, _status = fetch_page(
        {"name": "B", "url": "https://example.com/page", "browser": True}, Rules({})
    )
    assert content == "<p>page</p>"


def test_no_test_file_imports_playwright_directly():
    import re

    pattern = re.compile(r"^\s*(import\s+playwright|from\s+playwright)", re.MULTILINE)
    offenders = [
        path.name
        for path in (Path(__file__).parent).glob("test_*.py")
        if pattern.search(path.read_text(encoding="utf-8"))
    ]
    assert offenders == []
