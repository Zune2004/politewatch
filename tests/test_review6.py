"""Tests for review 6 fixes (points 3 to 6)."""

import json
from types import SimpleNamespace

import pytest

from helpers import Response
from politewatch import cli
from politewatch.fetch import FetchError, fetch_page
from politewatch.notify import TELEGRAM_MAX_BYTES, _alert_text, notify
from politewatch.rules import Rules
from test_review3 import URL, BrowserPage, Lab, reply, use_browser
from test_review4 import ChainRoute, browser_response


@pytest.fixture
def lab(tmp_path, clock, monkeypatch, capsys):
    return Lab(tmp_path, clock, monkeypatch, capsys)


# ------------------------------------------------------------ Point 3: browser subrequest back-off


@pytest.mark.parametrize("status", [403, 429, 503])
def test_browser_subrequest_block_records_backoff_and_stops_host_in_page_load(
    lab, monkeypatch, status
):
    third_party_1 = "https://cdn.other/a.js"
    third_party_2 = "https://cdn.other/b.js"
    lab.pages[URL] = reply("<body>plain</body>")

    class MultiRoutePage(BrowserPage):
        def __init__(self):
            self.routes = [
                ChainRoute(third_party_1, {
                    third_party_1: SimpleNamespace(status=status, headers={"Retry-After": "1800"}),
                }),
                ChainRoute(third_party_2, {
                    third_party_2: SimpleNamespace(status=200, headers={}),
                }),
            ]

        def goto(self, url, **kwargs):
            for r in self.routes:
                self.handler(r)
            return SimpleNamespace(status=200, headers={})

    page = MultiRoutePage()
    use_browser(monkeypatch, page)

    watches = lab.dir / "watches.yml"
    watches.write_text(f"watches:\n  - name: A\n    url: '{URL}'\n    browser: true\n", encoding="utf-8")
    state_path = lab.dir / "state.json"

    rc, _out = lab.cli("run", "--watches", watches, "--state", state_path)
    assert rc == 0  # third-party block must NOT mark the watched page as failed
    assert page.routes[0].hits == [third_party_1]
    assert page.routes[1].hits == []  # stopped before requesting 2nd resource on blocked host
    assert page.routes[1].aborted is True

    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["pages"]["A"]["text"] == "rendered"
    assert state["hosts"]["cdn.other"]["backoff_until"] == lab.clock.now + 1800
    assert state["hosts"]["cdn.other"]["backoff_level"] == 1
    assert "backoff_until" not in state["hosts"]["site.test"]


def test_browser_same_host_subrequest_block_keeps_backoff(lab, monkeypatch):
    api_1 = "https://site.test/api/1"
    api_2 = "https://site.test/api/2"
    lab.pages[URL] = reply("<body>plain</body>")

    class SameHostPage(BrowserPage):
        def __init__(self):
            self.routes = [
                ChainRoute(api_1, {api_1: SimpleNamespace(status=429, headers={"Retry-After": "900"})}),
                ChainRoute(api_2, {api_2: SimpleNamespace(status=200, headers={})}),
            ]

        def goto(self, url, **kwargs):
            for r in self.routes:
                self.handler(r)
            return SimpleNamespace(status=200, headers={})

    page = SameHostPage()
    use_browser(monkeypatch, page)

    watches = lab.dir / "watches.yml"
    watches.write_text(f"watches:\n  - name: A\n    url: '{URL}'\n    browser: true\n", encoding="utf-8")
    state_path = lab.dir / "state.json"

    assert lab.cli("run", "--watches", watches, "--state", state_path)[0] == 0
    assert page.routes[1].hits == []
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["hosts"]["site.test"]["backoff_until"] == lab.clock.now + 900


def test_browser_main_navigation_block_still_fails_and_records_once(lab, monkeypatch):
    lab.pages[URL] = reply("<body>plain</body>")

    class MainBlockPage(BrowserPage):
        def goto(self, url, **kwargs):
            r = ChainRoute(
                URL,
                {URL: SimpleNamespace(status=429, headers={"retry-after": "900"})},
                navigation=True,
            )
            self.handler(r)
            return SimpleNamespace(status=429, headers={"retry-after": "900"})

    use_browser(monkeypatch, MainBlockPage())
    watches = lab.dir / "watches.yml"
    watches.write_text(f"watches:\n  - name: A\n    url: '{URL}'\n    browser: true\n", encoding="utf-8")
    state_path = lab.dir / "state.json"

    assert lab.cli("run", "--watches", watches, "--state", state_path)[0] == 1
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["hosts"]["site.test"]["backoff_level"] == 1
    assert state["hosts"]["site.test"]["backoff_until"] == lab.clock.now + 900


# ------------------------------------------------------------ Point 4: Telegram alert byte limit


def test_alert_text_cuts_message_then_title_then_drops_url():
    # 1. Long title, long message, normal URL -> message cut, title cut, URL preserved
    text = _alert_text("T" * 4500, "M" * 2000, "https://site.test/page", max_bytes=TELEGRAM_MAX_BYTES)
    assert len(text.encode("utf-8")) <= TELEGRAM_MAX_BYTES
    assert "message cut" in text
    assert text.endswith("https://site.test/page")

    # 2. Very long URL that cannot fit -> URL dropped and says so, title & message kept
    long_url = "https://site.test/" + "u" * 5000
    text = _alert_text("Changed: A", "price dropped", long_url, max_bytes=TELEGRAM_MAX_BYTES)
    assert len(text.encode("utf-8")) <= TELEGRAM_MAX_BYTES
    assert "Changed: A" in text
    assert "price dropped" in text
    assert "dropped" in text.lower()
    assert long_url not in text

    # 3. Huge title AND huge URL AND huge message -> all three trimmed safely, fits max_bytes
    text = _alert_text("価格" * 2000, "内容" * 2000, long_url, max_bytes=TELEGRAM_MAX_BYTES)
    assert len(text.encode("utf-8")) <= TELEGRAM_MAX_BYTES
    assert "dropped" in text.lower()
    assert "message cut" in text

    # 4. Tiny max_bytes still strictly fits
    tiny = _alert_text("価格" * 50, "内容" * 50, "https://site.test/abc", max_bytes=60)
    assert len(tiny.encode("utf-8")) <= 60


def test_telegram_notify_fits_with_long_title_and_url(monkeypatch):
    posts = []
    monkeypatch.setattr("requests.post", lambda url, json=None, **kw: posts.append(json) or Response(200))
    monkeypatch.delenv("NTFY_TOPIC", raising=False)
    monkeypatch.delenv("WEBHOOK_URL", raising=False)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "bot")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "chat")

    notify("Changed: " + "X" * 5000, "body", "https://site.test/" + "y" * 5000)
    assert len(posts[0]["text"].encode("utf-8")) <= TELEGRAM_MAX_BYTES


# ------------------------------------------------------------ Point 5: check-url saves robots.txt when paced


def test_check_url_saves_robots_cache_when_stopped_by_pacing(tmp_path, clock, monkeypatch, capsys):
    robots_calls = []

    def get(url, **kwargs):
        if url.endswith("/robots.txt"):
            robots_calls.append(url)
            return Response(200, "User-agent: *\nAllow: /\n")
        return Response(200, "<body>ok</body>")

    monkeypatch.setattr("requests.get", get)
    state_path = tmp_path / "state.json"

    # Simulate site already contacted (e.g. via permission watch), so robots.txt is not cached yet
    # while site pacing is active.
    state_path.write_text(
        json.dumps({"hosts": {"site.test": {"last_fetch": clock.now - 10}}}),
        encoding="utf-8",
    )

    # First check-url stops for pacing, but must save the robots.txt it just fetched
    assert cli.main(["check-url", URL, "--state", str(state_path)], clock=clock) == 0
    assert "waiting" in capsys.readouterr().out
    assert len(robots_calls) == 1

    # Second check-url shortly after reuses the saved 24h robots cache
    clock.advance(5)
    assert cli.main(["check-url", URL, "--state", str(state_path)], clock=clock) == 0
    assert len(robots_calls) == 1


# ------------------------------------------------------------ Point 6: dry-run baseline message


def test_dry_run_says_baseline_not_saved(lab):
    lab.pages[URL] = reply("<body>Hello</body>")
    rc, out = lab.run(args=("--dry-run",))
    assert rc == 0
    assert "A: baseline not saved (dry run)" in out
    assert "baseline saved" not in out
    assert not lab.state().get("pages")
