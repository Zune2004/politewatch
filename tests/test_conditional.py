"""Tests for conditional HTTP requests (point 1) and check-url baseline cache (point 2)."""

import json
import types

import pytest

from helpers import Response, install_fake_playwright, page
from politewatch import cli
from politewatch.fetch import FetchError, fetch_page
from politewatch.rules import Rules, USER_AGENT
from test_review3 import Lab, URL, reply


@pytest.fixture
def lab(tmp_path, clock, monkeypatch, capsys):
    return Lab(tmp_path, clock, monkeypatch, capsys)


def install_request_recorder(monkeypatch, handler):
    calls = []

    def get(url, **kwargs):
        calls.append((url, dict(kwargs.get("headers") or {})))
        if url.endswith("/robots.txt"):
            return Response(404, "")
        return handler(url, kwargs.get("headers") or {}, len(calls))

    monkeypatch.setattr("requests.get", get)
    return calls


# ------------------------------------------------------------ Point 1: conditional requests


def test_conditional_request_stores_validators_handles_304_and_detects_later_200(
    tmp_path, clock, monkeypatch, capsys
):
    responses = [
        Response(
            200,
            page("v1"),
            {"ETag": '"etag-1"', "Last-Modified": "Mon, 01 Jan 2026 00:00:00 GMT"},
        ),
        Response(304, ""),
        Response(
            200,
            page("v2"),
            {"ETag": '"etag-2"', "Last-Modified": "Tue, 02 Jan 2026 00:00:00 GMT"},
        ),
    ]
    calls = install_request_recorder(monkeypatch, lambda _u, _h, _n: responses.pop(0))
    sent = []
    monkeypatch.setattr(cli, "notify", lambda t, m, u=None, p=4: sent.append((t, m)) or ["fake"])

    watches = tmp_path / "watches.yml"
    watches.write_text(f"watches:\n  - name: A\n    url: {URL}\n    selector: '#x'\n", encoding="utf-8")
    state_path = tmp_path / "state.json"

    # 1: baseline 200
    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 0
    assert "If-None-Match" not in calls[-1][1]
    assert "If-Modified-Since" not in calls[-1][1]
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["pages"]["A"]["text"] == "v1"
    assert state["pages"]["A"]["etag"] == '"etag-1"'
    assert state["pages"]["A"]["last_modified"] == "Mon, 01 Jan 2026 00:00:00 GMT"

    # 2: 304 unchanged -> no alert, text unchanged, pacing updated
    clock.advance(301)
    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 0
    assert calls[-1][1]["If-None-Match"] == '"etag-1"'
    assert calls[-1][1]["If-Modified-Since"] == "Mon, 01 Jan 2026 00:00:00 GMT"
    out = capsys.readouterr().out
    assert "A: no change" in out
    assert sent == []
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["pages"]["A"]["text"] == "v1"
    assert state["pages"]["A"]["last_check"] == clock.now
    assert state["hosts"]["site.test"]["last_fetch"] == clock.now

    # Pacing holds right after a 304 (even for a different watch on the same site)
    clock.advance(60)
    assert cli.main(["check-url", "https://site.test/other", "--state", str(state_path)], clock=clock) == 0
    assert "waiting: this site was contacted 60 s ago" in capsys.readouterr().out
    assert len(calls) == 3  # 1 robots + 2 page fetches; no 3rd page fetch

    # 3: 200 changed -> alert sent and new validators saved
    clock.advance(301)
    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 0
    assert len(sent) == 1 and "-v1\n+v2" in sent[0][1]
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["pages"]["A"]["text"] == "v2"
    assert state["pages"]["A"]["etag"] == '"etag-2"'


def test_weak_etag_sent_unchanged_and_single_validator_supported(tmp_path, clock, monkeypatch):
    responses = [
        Response(200, page("v1"), {"ETag": 'W/"weak-9"'}),
        Response(304, ""),
        Response(200, page("v1"), {"Last-Modified": "Wed, 03 Jan 2026 00:00:00 GMT"}),
        Response(304, ""),
    ]
    calls = install_request_recorder(monkeypatch, lambda _u, _h, _n: responses.pop(0))
    monkeypatch.setattr(cli, "notify", lambda *a, **k: ["fake"])

    watches = tmp_path / "watches.yml"
    watches.write_text(f"watches:\n  - name: A\n    url: {URL}\n    selector: '#x'\n", encoding="utf-8")
    state_path = tmp_path / "state.json"

    cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock)
    clock.advance(301)
    cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock)
    assert calls[-1][1]["If-None-Match"] == 'W/"weak-9"'
    assert "If-Modified-Since" not in calls[-1][1]

    # Force a 24h full request to pick up Last-Modified only
    clock.advance(24 * 60 * 60 + 1)
    cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock)
    assert "If-None-Match" not in calls[-1][1]
    clock.advance(301)
    cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock)
    assert "If-None-Match" not in calls[-1][1]
    assert calls[-1][1]["If-Modified-Since"] == "Wed, 03 Jan 2026 00:00:00 GMT"


def test_304_triggers_watch_ok_again_after_failures(tmp_path, clock, monkeypatch):
    responses = [
        Response(200, page("v1"), {"ETag": '"v1"'}),
        Response(500, "err"),
        Response(500, "err"),
        Response(500, "err"),
        Response(304, ""),
    ]
    install_request_recorder(monkeypatch, lambda _u, _h, _n: responses.pop(0))
    sent = []
    monkeypatch.setattr(cli, "notify", lambda t, m, u=None, p=4: sent.append(t) or ["fake"])

    watches = tmp_path / "watches.yml"
    watches.write_text(f"watches:\n  - name: A\n    url: {URL}\n    selector: '#x'\n", encoding="utf-8")
    state_path = tmp_path / "state.json"

    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 0
    for _ in range(3):
        clock.advance(301)
        assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 1
    assert sent == ["Watch broken: A"]

    clock.advance(301)
    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 0
    assert sent == ["Watch broken: A", "Watch OK again: A"]
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert "failures" not in state["pages"]["A"]


def test_validators_never_sent_to_another_url_after_redirect(tmp_path, clock, monkeypatch):
    target_a = "https://a.test/final-a"
    target_b = "https://b.test/final-b"
    phase = {"mode": "a"}
    sent_headers = []

    def get(url, **kwargs):
        if url.endswith("/robots.txt"):
            return Response(404, "")
        sent_headers.append((url, dict(kwargs.get("headers") or {})))
        if url == URL:
            loc = target_a if phase["mode"] == "a" else target_b
            return Response(302, "", {"Location": loc})
        if url == target_a:
            return Response(200, page("alpha"), {"ETag": '"a1"'})
        if url == target_b:
            return Response(200, page("alpha"), {"ETag": '"b1"'})
        return Response(404, "")

    monkeypatch.setattr("requests.get", get)
    monkeypatch.setattr(cli, "notify", lambda *a, **k: ["fake"])

    watches = tmp_path / "watches.yml"
    watches.write_text(f"watches:\n  - name: A\n    url: {URL}\n    selector: '#x'\n", encoding="utf-8")
    state_path = tmp_path / "state.json"

    # Round 1: redirects to target_a -> stores validator for target_a
    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 0
    sent_headers.clear()

    # Round 2: still redirects to target_a -> start gets NO validator, target_a GETS validator
    clock.advance(301)
    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 0
    assert "If-None-Match" not in dict(sent_headers)[URL]
    assert dict(sent_headers)[target_a].get("If-None-Match") == '"a1"'
    sent_headers.clear()

    # Round 3: redirect changes to target_b -> target_b MUST NOT receive target_a's validator
    phase["mode"] = "b"
    clock.advance(301)
    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 0
    assert "If-None-Match" not in dict(sent_headers)[URL]
    assert "If-None-Match" not in dict(sent_headers)[target_b]


def test_direct_url_validators_not_sent_after_new_redirect(tmp_path, clock, monkeypatch):
    target_b = "https://b.test/final-b"
    redirecting = {"on": False}
    sent_headers = []

    def get(url, **kwargs):
        if url.endswith("/robots.txt"):
            return Response(404, "")
        sent_headers.append((url, dict(kwargs.get("headers") or {})))
        if url == URL and not redirecting["on"]:
            return Response(200, page("alpha"), {"ETag": '"s1"'})
        if url == URL and redirecting["on"]:
            return Response(302, "", {"Location": target_b})
        if url == target_b:
            return Response(200, page("alpha"), {"ETag": '"b1"'})
        return Response(404, "")

    monkeypatch.setattr("requests.get", get)
    monkeypatch.setattr(cli, "notify", lambda *a, **k: ["fake"])

    watches = tmp_path / "watches.yml"
    watches.write_text(f"watches:\n  - name: A\n    url: {URL}\n    selector: '#x'\n", encoding="utf-8")
    state_path = tmp_path / "state.json"

    cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock)
    sent_headers.clear()

    redirecting["on"] = True
    clock.advance(301)
    cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock)
    assert dict(sent_headers)[URL].get("If-None-Match") == '"s1"'
    assert "If-None-Match" not in dict(sent_headers)[target_b]


@pytest.mark.parametrize(
    "edited_yaml",
    [
        f"watches:\n  - name: A\n    url: {URL}/other\n    selector: '#x'\n",
        f"watches:\n  - name: A\n    url: {URL}\n    selector: '#y'\n",
        f"watches:\n  - name: A\n    url: {URL}\n    selector: '#x'\n    ignore: ['noise']\n",
        f"watches:\n  - name: A\n    url: {URL}\n    selector: '#x'\n    alert_when_appears: 'stock'\n",
        f"watches:\n  - name: A\n    url: {URL}\n    selector: '#x'\n    alert_when_gone: 'sold'\n",
        f"watches:\n  - name: A\n    url: {URL}\n    selector: '#x'\n    new_links: 'job'\n",
    ],
    ids=["url", "selector", "ignore", "alert_when_appears", "alert_when_gone", "new_links"],
)
def test_editing_text_deciding_setting_forces_full_request(tmp_path, clock, monkeypatch, edited_yaml):
    calls = install_request_recorder(
        monkeypatch,
        lambda _u, _h, _n: Response(
            200,
            "<html><body><div id='x'>v1 <a href='/job'>job</a></div><div id='y'>v1</div></body></html>",
            {"ETag": '"v1"'},
        ),
    )
    monkeypatch.setattr(cli, "notify", lambda *a, **k: ["fake"])

    watches = tmp_path / "watches.yml"
    watches.write_text(f"watches:\n  - name: A\n    url: {URL}\n    selector: '#x'\n", encoding="utf-8")
    state_path = tmp_path / "state.json"

    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 0
    calls.clear()

    watches.write_text(edited_yaml, encoding="utf-8")
    clock.advance(301)
    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 0
    assert "If-None-Match" not in calls[-1][1]


def test_editing_every_or_priority_keeps_conditional_requests(tmp_path, clock, monkeypatch):
    responses = [
        Response(200, page("v1"), {"ETag": '"v1"'}),
        Response(304, ""),
    ]
    calls = install_request_recorder(monkeypatch, lambda _u, _h, _n: responses.pop(0))
    monkeypatch.setattr(cli, "notify", lambda *a, **k: ["fake"])

    watches = tmp_path / "watches.yml"
    watches.write_text(f"watches:\n  - name: A\n    url: {URL}\n    selector: '#x'\n", encoding="utf-8")
    state_path = tmp_path / "state.json"

    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 0
    watches.write_text(
        f"watches:\n  - name: A\n    url: {URL}\n    selector: '#x'\n    every: 600\n    priority: 5\n",
        encoding="utf-8",
    )
    clock.advance(601)
    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 0
    assert calls[-1][1]["If-None-Match"] == '"v1"'


def test_failed_alert_does_not_store_new_validators(tmp_path, clock, monkeypatch):
    responses = [
        Response(200, page("old"), {"ETag": '"v1"'}),
        Response(200, page("new"), {"ETag": '"v2"'}),
        Response(200, page("new"), {"ETag": '"v2"'}),
    ]
    sent_etags = []

    def handle(_u, headers, _n):
        sent_etags.append(headers.get("If-None-Match"))
        return responses.pop(0)

    install_request_recorder(monkeypatch, handle)
    fail_notify = {"down": False}
    sent = []

    def fake_notify(title, message, url=None, priority=4):
        if fail_notify["down"]:
            raise RuntimeError("down")
        sent.append(title)
        return ["fake"]

    monkeypatch.setattr(cli, "notify", fake_notify)

    watches = tmp_path / "watches.yml"
    watches.write_text(f"watches:\n  - name: A\n    url: {URL}\n    selector: '#x'\n", encoding="utf-8")
    state_path = tmp_path / "state.json"

    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 0

    # Round 2: page changed -> alert fails -> old text AND old validator "v1" must remain
    fail_notify["down"] = True
    clock.advance(301)
    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 1
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["pages"]["A"]["text"] == "old"
    assert state["pages"]["A"]["etag"] == '"v1"'

    # Round 3: must send "v1" (not "v2"), see change again, send alert, and now store "v2"
    fail_notify["down"] = False
    clock.advance(301)
    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 0
    assert sent_etags == [None, '"v1"', '"v1"']
    assert sent == ["Changed: A"]
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["pages"]["A"]["text"] == "new"
    assert state["pages"]["A"]["etag"] == '"v2"'


def test_shared_watches_use_304_together_and_full_request_when_one_is_new_or_edited(
    tmp_path, clock, monkeypatch
):
    page_calls = []

    def handle(_u, headers, _n):
        page_calls.append(dict(headers))
        if headers.get("If-None-Match") == '"v1"':
            return Response(304, "")
        return Response(200, "<html><body><div id='a'>A1</div><div id='b'>B1</div></body></html>", {"ETag": '"v1"'})

    install_request_recorder(monkeypatch, handle)
    monkeypatch.setattr(cli, "notify", lambda *a, **k: ["fake"])

    watches = tmp_path / "watches.yml"
    state_path = tmp_path / "state.json"

    # Round 1: two watches on same URL -> 1 full request
    watches.write_text(
        f"watches:\n  - name: A\n    url: {URL}\n    selector: '#a'\n  - name: B\n    url: {URL}\n    selector: '#b'\n",
        encoding="utf-8",
    )
    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 0
    assert len(page_calls) == 1
    assert "If-None-Match" not in page_calls[-1]

    # Round 2: both existing with same "v1" -> 1 conditional request -> 304 -> both healthy
    clock.advance(301)
    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 0
    assert len(page_calls) == 2
    assert page_calls[-1]["If-None-Match"] == '"v1"'

    # Round 3: add watch C (new) -> 1 FULL request (no If-None-Match)
    watches.write_text(
        f"watches:\n  - name: A\n    url: {URL}\n    selector: '#a'\n  - name: B\n    url: {URL}\n    selector: '#b'\n  - name: C\n    url: {URL}\n",
        encoding="utf-8",
    )
    clock.advance(301)
    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 0
    assert len(page_calls) == 3
    assert "If-None-Match" not in page_calls[-1]
    assert json.loads(state_path.read_text(encoding="utf-8"))["pages"]["C"]["text"] == "A1\nB1"

    # Round 4: edit watch B -> 1 FULL request (no If-None-Match)
    watches.write_text(
        f"watches:\n  - name: A\n    url: {URL}\n    selector: '#a'\n  - name: B\n    url: {URL}\n    selector: '#a'\n  - name: C\n    url: {URL}\n",
        encoding="utf-8",
    )
    clock.advance(301)
    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 0
    assert len(page_calls) == 4
    assert "If-None-Match" not in page_calls[-1]
    assert json.loads(state_path.read_text(encoding="utf-8"))["pages"]["B"]["text"] == "A1"


def test_shared_watches_with_divergent_validators_do_full_request(tmp_path, clock, monkeypatch):
    page_calls = []
    body_ver = {"text": "v1", "etag": '"v1"'}
    fail_for_a = {"on": False}
    sent = []

    def handle(_u, headers, _n):
        page_calls.append(dict(headers))
        if headers.get("If-None-Match") == body_ver["etag"]:
            return Response(304, "")
        return Response(
            200,
            f"<html><body><div id='a'>{body_ver['text']}</div><div id='b'>same</div></body></html>",
            {"ETag": body_ver["etag"]},
        )

    def fake_notify(title, message, url=None, priority=4):
        if fail_for_a["on"] and "A" in title:
            raise RuntimeError("down")
        sent.append(title)
        return ["fake"]

    install_request_recorder(monkeypatch, handle)
    monkeypatch.setattr(cli, "notify", fake_notify)

    watches = tmp_path / "watches.yml"
    watches.write_text(
        f"watches:\n  - name: A\n    url: {URL}\n    selector: '#a'\n  - name: B\n    url: {URL}\n    selector: '#b'\n",
        encoding="utf-8",
    )
    state_path = tmp_path / "state.json"

    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 0

    # Page changes to v2: A's alert fails (keeps v1), B has no change (stores v2)
    body_ver["text"], body_ver["etag"] = "v2", '"v2"'
    fail_for_a["on"] = True
    clock.advance(301)
    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 1

    # Next round: A has v1, B has v2 -> must do a FULL request so A retries its alert
    fail_for_a["on"] = False
    clock.advance(301)
    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 0
    assert "If-None-Match" not in page_calls[-1]
    assert sent == ["Changed: A"]


def test_unsolicited_304_or_304_without_snapshot_is_an_error(tmp_path, clock, monkeypatch):
    install_request_recorder(monkeypatch, lambda _u, _h, _n: Response(304, ""))
    monkeypatch.setattr(cli, "notify", lambda *a, **k: ["fake"])

    # Direct fetch_page without conditional headers -> FetchError
    with pytest.raises(FetchError):
        fetch_page({"name": "A", "url": URL}, Rules({}, clock=clock))

    # CLI run for new watch (no snapshot) getting 304 -> fails (exit 1) and saves no baseline
    watches = tmp_path / "watches.yml"
    watches.write_text(f"watches:\n  - name: A\n    url: {URL}\n", encoding="utf-8")
    state_path = tmp_path / "state.json"
    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 1
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert "text" not in state["pages"]["A"]


def test_304_without_snapshot_even_if_fetch_page_returns_304_is_an_error(tmp_path, clock, monkeypatch):
    monkeypatch.setattr("requests.get", lambda *a, **k: Response(404, ""))
    monkeypatch.setattr(cli, "fetch_page", lambda w, r: ("", 304))
    monkeypatch.setattr(cli, "notify", lambda *a, **k: ["fake"])

    watches = tmp_path / "watches.yml"
    watches.write_text(f"watches:\n  - name: A\n    url: {URL}\n", encoding="utf-8")
    state_path = tmp_path / "state.json"
    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 1
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert "text" not in state["pages"]["A"]


def test_server_answering_304_forever_triggers_full_request_every_24_hours(tmp_path, clock, monkeypatch):
    sent_inm = []

    def handle(_u, headers, _n):
        sent_inm.append(headers.get("If-None-Match"))
        if headers.get("If-None-Match"):
            return Response(304, "")
        return Response(200, page("v1"), {"ETag": '"v1"'})

    install_request_recorder(monkeypatch, handle)
    monkeypatch.setattr(cli, "notify", lambda *a, **k: ["fake"])

    watches = tmp_path / "watches.yml"
    watches.write_text(f"watches:\n  - name: A\n    url: {URL}\n    selector: '#x'\n", encoding="utf-8")
    state_path = tmp_path / "state.json"

    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 0
    # 23h55m later: still sends validator and accepts 304
    clock.advance(23 * 60 * 60 + 55 * 60)
    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 0
    assert sent_inm == [None, '"v1"']

    # 10m later (>24h since first 200): must do a full request without validator
    clock.advance(10 * 60)
    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 0
    assert sent_inm == [None, '"v1"', None]

    # Next check (+301s): uses validator again
    clock.advance(301)
    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 0
    assert sent_inm == [None, '"v1"', None, '"v1"']


def test_dry_run_does_not_store_validators_and_old_state_works(tmp_path, clock, monkeypatch):
    install_request_recorder(monkeypatch, lambda _u, _h, _n: Response(200, page("v1"), {"ETag": '"v1"'}))
    monkeypatch.setattr(cli, "notify", lambda *a, **k: ["fake"])

    watches = tmp_path / "watches.yml"
    watches.write_text(f"watches:\n  - name: A\n    url: {URL}\n    selector: '#x'\n", encoding="utf-8")
    state_path = tmp_path / "state.json"

    # --dry-run on new watch stores no validators
    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path), "--dry-run"], clock=clock) == 0
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert not state.get("pages")

    # Old state file without validator fields works cleanly
    state_path.write_text(
        json.dumps({"pages": {"A": {"text": "v1", "links": [], "last_check": clock.now - 400}}}),
        encoding="utf-8",
    )
    clock.advance(301)
    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path), "--dry-run"], clock=clock) == 0
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert "etag" not in state["pages"]["A"]

    clock.advance(301)
    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 0
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["pages"]["A"]["etag"] == '"v1"'


def test_browser_mode_sends_no_validators(tmp_path, clock, monkeypatch):
    precheck_headers = []
    route_calls = []

    def get(url, **kwargs):
        if url.endswith("/robots.txt"):
            return Response(404, "")
        precheck_headers.append(dict(kwargs.get("headers") or {}))
        return Response(200, "<body>plain</body>", {"ETag": '"b1"', "Last-Modified": "Mon, 01 Jan 2026 00:00:00 GMT"})

    monkeypatch.setattr("requests.get", get)
    monkeypatch.setattr(cli, "notify", lambda *a, **k: ["fake"])

    class FakePage:
        url = URL

        def route(self, _pattern, handler):
            self._handler = handler

        def goto(self, _url, **kwargs):
            route = types.SimpleNamespace(
                request=types.SimpleNamespace(
                    url=URL, resource_type="document", is_navigation_request=lambda: True
                ),
                fetch=lambda **kw: route_calls.append(kw) or types.SimpleNamespace(status=200, headers={}),
                fulfill=lambda **kw: None,
                abort=lambda: None,
            )
            self._handler(route)
            return types.SimpleNamespace(status=200, headers={})

        def title(self):
            return "Ok"

        def content(self):
            return "<body><div id='x'>browser</div></body>"

        def wait_for_selector(self, *a, **k):
            pass

    class Playwright:
        class chromium:
            @staticmethod
            def launch():
                return types.SimpleNamespace(new_page=lambda **k: FakePage(), close=lambda: None)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

    install_fake_playwright(monkeypatch, Playwright)

    watches = tmp_path / "watches.yml"
    watches.write_text(
        f"watches:\n  - name: A\n    url: {URL}\n    selector: '#x'\n    browser: true\n",
        encoding="utf-8",
    )
    state_path = tmp_path / "state.json"

    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 0
    clock.advance(301)
    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 0
    assert all("If-None-Match" not in h and "If-Modified-Since" not in h for h in precheck_headers)
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert "etag" not in state["pages"]["A"]


# ------------------------------------------------------------ Point 2: check-url baseline cache


def test_new_watch_takes_baseline_from_check_url_cache_without_waiting(tmp_path, clock, monkeypatch, capsys):
    responses = [
        Response(200, page("cached-v1"), {"ETag": '"c1"', "Last-Modified": "Mon, 01 Jan 2026 00:00:00 GMT"}),
        Response(304, ""),
    ]
    calls = install_request_recorder(monkeypatch, lambda _u, _h, _n: responses.pop(0))
    monkeypatch.setattr(cli, "notify", lambda *a, **k: ["fake"])

    state_path = tmp_path / "state.json"
    watches = tmp_path / "watches.yml"
    watches.write_text(f"watches:\n  - name: A\n    url: {URL}\n    selector: '#x'\n", encoding="utf-8")

    # 1. check-url caches the page
    assert cli.main(["check-url", URL, "--state", str(state_path)], clock=clock) == 0
    assert len(calls) == 2  # robots + page
    capsys.readouterr()

    # 2. Immediate `run` (5s later, well inside 300s pacing!) takes baseline from cache with NO new request
    clock.advance(5)
    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 0
    out = capsys.readouterr().out
    assert "waiting" not in out
    assert "A: baseline saved" in out
    assert len(calls) == 2  # NO new request made!

    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["pages"]["A"]["text"] == "cached-v1"
    assert state["pages"]["A"]["etag"] == '"c1"'

    # 3. After pacing (300s), next run sends the cached validator and handles 304
    clock.advance(300)
    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 0
    assert len(calls) == 3
    assert calls[-1][1]["If-None-Match"] == '"c1"'


def test_new_watch_from_check_url_cache_preserves_final_url_for_links_and_validators(
    tmp_path, clock, monkeypatch
):
    final = "https://site.test/blog/"
    sent_headers = []

    def get(url, **kwargs):
        if url.endswith("/robots.txt"):
            return Response(404, "")
        sent_headers.append((url, dict(kwargs.get("headers") or {})))
        if url == URL:
            return Response(302, "", {"Location": final})
        if url == final:
            if dict(kwargs.get("headers") or {}).get("If-None-Match") == '"blog-1"':
                return Response(304, "")
            return Response(200, "<body><a href='post-1'>post 1</a></body>", {"ETag": '"blog-1"'})
        return Response(404, "")

    monkeypatch.setattr("requests.get", get)
    monkeypatch.setattr(cli, "notify", lambda *a, **k: ["fake"])

    state_path = tmp_path / "state.json"
    watches = tmp_path / "watches.yml"
    watches.write_text(f"watches:\n  - name: Jobs\n    url: {URL}\n    new_links: 'post'\n", encoding="utf-8")

    assert cli.main(["check-url", URL, "--state", str(state_path)], clock=clock) == 0
    sent_headers.clear()

    clock.advance(5)
    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 0
    assert sent_headers == []  # no new request
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["pages"]["Jobs"]["links"] == ["https://site.test/blog/post-1"]
    assert state["pages"]["Jobs"]["validator_url"] == final

    clock.advance(300)
    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 0
    assert "If-None-Match" not in dict(sent_headers)[URL]
    assert dict(sent_headers)[final].get("If-None-Match") == '"blog-1"'


def test_existing_watch_never_reads_check_url_cache(tmp_path, clock, monkeypatch, capsys):
    calls = install_request_recorder(monkeypatch, lambda _u, _h, _n: Response(200, page("live")))
    monkeypatch.setattr(cli, "notify", lambda *a, **k: ["fake"])

    state_path = tmp_path / "state.json"
    watches = tmp_path / "watches.yml"
    watches.write_text(f"watches:\n  - name: A\n    url: {URL}\n    selector: '#x'\n", encoding="utf-8")

    # Establish baseline first
    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 0

    # Later check-url caches the page
    clock.advance(305)
    assert cli.main(["check-url", URL, "--state", str(state_path)], clock=clock) == 0
    capsys.readouterr()

    # Immediate run (even if watch is edited!): existing watch MUST NOT read cache -> prints waiting
    watches.write_text(f"watches:\n  - name: A\n    url: {URL}\n", encoding="utf-8")
    clock.advance(5)
    hits_before = len(calls)
    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 0
    out = capsys.readouterr().out
    assert "waiting" in out
    assert len(calls) == hits_before


def test_check_url_cache_respects_browser_flag_status_200_and_expiry(tmp_path, clock, monkeypatch, capsys):
    calls = install_request_recorder(monkeypatch, lambda _u, _h, _n: Response(200, page("plain")))
    monkeypatch.setattr(cli, "notify", lambda *a, **k: ["fake"])

    state_path = tmp_path / "state.json"
    watches = tmp_path / "watches.yml"

    # Plain check-url does not satisfy browser: true watch
    assert cli.main(["check-url", URL, "--state", str(state_path)], clock=clock) == 0
    watches.write_text(
        f"watches:\n  - name: B\n    url: {URL}\n    selector: '#x'\n    browser: true\n",
        encoding="utf-8",
    )
    clock.advance(5)
    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 0
    assert "waiting" in capsys.readouterr().out

    # Expired cache (>= 600s) is not used by a new plain watch either
    watches.write_text(f"watches:\n  - name: P\n    url: {URL}\n    selector: '#x'\n", encoding="utf-8")
    clock.advance(cli.CHECK_CACHE_SECONDS)
    hits_before = len(calls)
    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 0
    assert len(calls) == hits_before + 1  # fetched fresh instead of using expired cache


def test_new_browser_watch_takes_baseline_from_browser_check_url_cache(
    tmp_path, clock, monkeypatch, capsys
):
    install_request_recorder(monkeypatch, lambda _u, _h, _n: Response(200, "<body>plain</body>"))
    monkeypatch.setattr(cli, "notify", lambda *a, **k: ["fake"])
    launches = []

    class FakePage:
        url = URL

        def route(self, _p, _h):
            pass

        def goto(self, _u, **kw):
            return types.SimpleNamespace(status=200, headers={})

        def title(self):
            return "Ok"

        def content(self):
            return "<body><div id='x'>rendered-cache</div></body>"

        def wait_for_selector(self, *a, **k):
            pass

    class Playwright:
        class chromium:
            @staticmethod
            def launch():
                launches.append(1)
                return types.SimpleNamespace(new_page=lambda **k: FakePage(), close=lambda: None)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

    install_fake_playwright(monkeypatch, Playwright)

    state_path = tmp_path / "state.json"
    watches = tmp_path / "watches.yml"
    watches.write_text(
        f"watches:\n  - name: B\n    url: {URL}\n    selector: '#x'\n    browser: true\n",
        encoding="utf-8",
    )

    assert cli.main(["check-url", URL, "--browser", "--state", str(state_path)], clock=clock) == 0
    assert len(launches) == 1
    capsys.readouterr()

    clock.advance(5)
    assert cli.main(["run", "--watches", str(watches), "--state", str(state_path)], clock=clock) == 0
    out = capsys.readouterr().out
    assert "B: baseline saved" in out
    assert "waiting" not in out
    assert len(launches) == 1  # no new browser launch or request
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["pages"]["B"]["text"] == "rendered-cache"
