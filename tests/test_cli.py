import json

import pytest
import requests

from helpers import Clock, Response, page
from politewatch import cli
from politewatch.fetch import FetchError

WATCH = "watches:\n  - name: A\n    url: https://example.com/page\n    selector: '#x'\n"


def write_watches(tmp_path, text):
    path = tmp_path / "watches.yml"
    path.write_text(text, encoding="utf-8")
    return path


def run_cli(tmp_path, clock, text=WATCH, extra=()):
    watches = write_watches(tmp_path, text)
    return cli.main(
        ["run", "--watches", str(watches), "--state", str(tmp_path / "state.json"), *extra],
        clock=clock,
    )


def install_fetch(monkeypatch, first=page("old")):
    box = {"html": first}
    calls = []

    def fake(watch, rules):
        calls.append(watch["url"])
        value = box["html"]
        if isinstance(value, Exception):
            raise value
        return value, 200

    monkeypatch.setattr(cli, "fetch_page", fake)
    return box, calls


def install_notify(monkeypatch):
    sent = []

    def fake(title, message, url=None, priority=4):
        sent.append({"title": title, "message": message, "url": url, "priority": priority})
        return ["fake"]

    monkeypatch.setattr(cli, "notify", fake)
    return sent


def read_state(tmp_path):
    return json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))


def test_version(capsys):
    assert cli.main(["--version"]) == 0
    assert capsys.readouterr().out.strip() == "0.2.0"


def test_config_error_exits_2(tmp_path, clock):
    text = "watches:\n  - name: A\n    url: nope\n"
    assert run_cli(tmp_path, clock, text=text) == 2


def test_unknown_only_exits_2(tmp_path, clock):
    assert run_cli(tmp_path, clock, extra=("--only", "Missing")) == 2


def test_every_below_30_exits_2(tmp_path, clock):
    assert run_cli(tmp_path, clock, extra=("--every", "10")) == 2


def test_baseline_then_one_alert_and_no_repeats(tmp_path, clock, monkeypatch, allow_robots):
    box, _calls = install_fetch(monkeypatch)
    sent = install_notify(monkeypatch)

    assert run_cli(tmp_path, clock) == 0
    assert sent == []
    assert read_state(tmp_path)["pages"]["A"]["text"] == "old"

    clock.advance(301)
    assert run_cli(tmp_path, clock) == 0
    assert sent == []

    box["html"] = page("new")
    clock.advance(301)
    assert run_cli(tmp_path, clock) == 0
    assert [item["title"] for item in sent] == ["Changed: A"]
    assert "+new" in sent[0]["message"]

    clock.advance(301)
    assert run_cli(tmp_path, clock) == 0
    assert len(sent) == 1


def test_appears_and_gone_are_edge_triggered(tmp_path, clock, monkeypatch, allow_robots):
    box, _calls = install_fetch(monkeypatch, page("Coming soon"))
    sent = install_notify(monkeypatch)
    text = (
        "watches:\n  - name: A\n    url: https://example.com/page\n    selector: '#x'\n"
        "    alert_when_appears: 'book now'\n    alert_when_gone: 'coming soon'\n"
    )

    run_cli(tmp_path, clock, text=text)
    clock.advance(301)
    box["html"] = page("Coming soon!")
    run_cli(tmp_path, clock, text=text)
    assert sent == []

    clock.advance(301)
    box["html"] = page("Shows at 7pm")
    run_cli(tmp_path, clock, text=text)
    assert [item["title"] for item in sent] == ["Changed: A"]
    assert "No longer shows" in sent[0]["message"]

    clock.advance(301)
    box["html"] = page("Shows BOOK NOW")
    run_cli(tmp_path, clock, text=text)
    assert "Now shows" in sent[-1]["message"]


def test_ignore_makes_noise_invisible(tmp_path, clock, monkeypatch, allow_robots):
    box, _calls = install_fetch(monkeypatch, page("Price 10\n123 views"))
    sent = install_notify(monkeypatch)
    text = (
        "watches:\n  - name: A\n    url: https://example.com/page\n    selector: '#x'\n"
        "    ignore: ['\\d+ views']\n"
    )

    run_cli(tmp_path, clock, text=text)
    clock.advance(301)
    box["html"] = page("Price 10\n999 views")
    run_cli(tmp_path, clock, text=text)
    assert sent == []

    clock.advance(301)
    box["html"] = page("Price 12\n999 views")
    run_cli(tmp_path, clock, text=text)
    assert [item["title"] for item in sent] == ["Changed: A"]


def test_new_links_alert_only_for_unseen_links_with_their_url(tmp_path, clock, monkeypatch, allow_robots):
    box, _calls = install_fetch(monkeypatch, page('<a href="/job/1">Job one</a>'))
    sent = install_notify(monkeypatch)
    text = (
        "watches:\n  - name: Jobs\n    url: https://example.com/jobs\n    selector: '#x'\n"
        "    new_links: job\n"
    )

    run_cli(tmp_path, clock, text=text)
    assert sent == []
    assert read_state(tmp_path)["pages"]["Jobs"]["links"] == ["https://example.com/job/1"]

    clock.advance(301)
    box["html"] = page('<a href="/job/1">Job one</a><a href="/job/2">Job two</a>')
    run_cli(tmp_path, clock, text=text)
    assert len(sent) == 1
    assert "https://example.com/job/2" in sent[0]["message"]
    assert "https://example.com/job/1" not in sent[0]["message"]
    assert sent[0]["url"] == "https://example.com/job/2"

    clock.advance(301)
    run_cli(tmp_path, clock, text=text)
    assert len(sent) == 1


def test_new_links_mode_ignores_plain_text_changes(tmp_path, clock, monkeypatch, allow_robots):
    box, _calls = install_fetch(monkeypatch, page('<a href="/job/1">Job one</a>'))
    sent = install_notify(monkeypatch)
    text = (
        "watches:\n  - name: Jobs\n    url: https://example.com/jobs\n    selector: '#x'\n"
        "    new_links: job\n"
    )
    run_cli(tmp_path, clock, text=text)
    clock.advance(301)
    box["html"] = page('<p>Updated wording</p><a href="/job/1">Job one</a>')
    run_cli(tmp_path, clock, text=text)
    assert sent == []


def test_failure_alert_after_three_and_recovery(tmp_path, clock, monkeypatch, allow_robots):
    box, _calls = install_fetch(monkeypatch, FetchError(500, "boom"))
    sent = install_notify(monkeypatch)

    for _ in range(3):
        assert run_cli(tmp_path, clock) == 1
        clock.advance(301)
    assert [item["title"] for item in sent] == ["Watch broken: A"]
    assert "boom" in sent[0]["message"]

    assert run_cli(tmp_path, clock) == 1
    assert len(sent) == 1

    box["html"] = page("old")
    clock.advance(301)
    assert run_cli(tmp_path, clock) == 0
    assert sent[-1]["title"] == "Watch OK again: A"
    assert "failures" not in read_state(tmp_path)["pages"]["A"]


def test_robots_refusal_alerts_once_and_never_fetches(tmp_path, clock, monkeypatch):
    def get(url, **kwargs):
        return Response(200, "User-agent: *\nDisallow: /\n")

    monkeypatch.setattr("requests.get", get)

    def explode(watch, rules):
        raise AssertionError("a disallowed page must not be fetched")

    monkeypatch.setattr(cli, "fetch_page", explode)
    sent = install_notify(monkeypatch)

    assert run_cli(tmp_path, clock) == 0
    assert [item["title"] for item in sent] == ["Not allowed by robots.txt: A"]
    clock.advance(301)
    assert run_cli(tmp_path, clock) == 0
    assert len(sent) == 1


def test_dry_run_prints_alerts_and_saves_nothing(tmp_path, clock, monkeypatch, allow_robots, capsys):
    install_fetch(monkeypatch, page("old"))
    sent = install_notify(monkeypatch)
    assert run_cli(tmp_path, clock, extra=("--dry-run",)) == 0
    assert sent == []
    # Point 5 (P3): dry-run saves host contact data for pacing, but no page text or alert state
    state = read_state(tmp_path)
    assert "hosts" in state
    assert "pages" not in state or not state["pages"]
    assert "baseline not saved (dry run)" in capsys.readouterr().out


def test_dry_run_prints_the_change(tmp_path, clock, monkeypatch, allow_robots, capsys):
    box, _calls = install_fetch(monkeypatch, page("old"))
    watches = write_watches(tmp_path, WATCH)
    cli.main(["run", "--watches", str(watches), "--state", str(tmp_path / "s.json")], clock=clock)
    box["html"] = page("new")
    clock.advance(301)
    sent = install_notify(monkeypatch)
    code = cli.main(
        ["run", "--watches", str(watches), "--state", str(tmp_path / "s.json"), "--dry-run"],
        clock=clock,
    )
    assert code == 0 and sent == []
    out = capsys.readouterr().out
    assert "[dry-run] would send: Changed: A" in out
    assert "+new" in out


def test_check_url_does_not_fetch_a_disallowed_page(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("requests.get", lambda url, **kwargs: Response(200, "User-agent: *\nDisallow: /\n"))
    monkeypatch.setattr(
        cli, "fetch_page", lambda watch, rules: (_ for _ in ()).throw(AssertionError("fetched"))
    )
    assert cli.main(["check-url", "https://example.com/private", "--state", str(tmp_path / "state.json")]) == 0
    out = capsys.readouterr().out
    assert "robots.txt: disallowed" in out
    assert "not fetching" in out


def test_check_url_reports_status_crawl_delay_and_text(tmp_path, monkeypatch, capsys, allow_robots):
    monkeypatch.setattr(cli, "fetch_page", lambda watch, rules: ("<html><body><p>Hello page</p></body></html>", 200))
    assert cli.main(["check-url", "https://example.com/page", "--state", str(tmp_path / "state.json")]) == 0
    out = capsys.readouterr().out
    assert "crawl-delay: none" in out
    assert "HTTP status: 200" in out
    assert "Hello page" in out


def test_host_gap_skips_the_second_watch_on_the_same_host(tmp_path, clock, monkeypatch, allow_robots, capsys):
    _box, calls = install_fetch(monkeypatch, page("old"))
    install_notify(monkeypatch)
    text = (
        "watches:\n"
        "  - name: A\n    url: https://example.com/a\n    selector: '#x'\n"
        "  - name: B\n    url: https://example.com/b\n    selector: '#x'\n"
    )
    assert run_cli(tmp_path, clock, text=text) == 0
    assert calls == ["https://example.com/a"]
    # Point 14 (review 2) changed this line to say how long to wait.
    assert "waiting (site pacing, try again in 300 s)" in capsys.readouterr().out


def test_503_with_retry_after_pauses_the_host(tmp_path, clock, monkeypatch, allow_robots, capsys):
    _box, calls = install_fetch(monkeypatch, FetchError(503, "HTTP 503", retry_after=1200))
    install_notify(monkeypatch)
    assert run_cli(tmp_path, clock) == 1
    host = read_state(tmp_path)["hosts"]["example.com"]
    assert host["backoff_until"] == clock.now + 1200
    clock.advance(301)
    assert run_cli(tmp_path, clock) == 0
    assert calls == ["https://example.com/page"]
    assert "waiting (back-off" in capsys.readouterr().out


def test_challenge_page_pauses_the_host(tmp_path, clock, monkeypatch, allow_robots):
    install_fetch(monkeypatch, FetchError(200, "challenge page", challenge=True))
    install_notify(monkeypatch)
    assert run_cli(tmp_path, clock) == 1
    host = read_state(tmp_path)["hosts"]["example.com"]
    assert host["backoff_until"] == clock.now + 600


@pytest.mark.parametrize("status", [403, 429, 503])
def test_block_statuses_pause_the_host(tmp_path, clock, monkeypatch, allow_robots, status):
    install_fetch(monkeypatch, FetchError(status, f"HTTP {status}"))
    install_notify(monkeypatch)
    assert run_cli(tmp_path, clock) == 1
    host = read_state(tmp_path)["hosts"]["example.com"]
    assert host["backoff_until"] == clock.now + 600


def test_failed_alert_keeps_the_old_text_and_is_retried(tmp_path, clock, monkeypatch, allow_robots):
    box, _calls = install_fetch(monkeypatch, page("old"))
    monkeypatch.setattr(cli, "notify", lambda *args, **kwargs: ["fake"])
    run_cli(tmp_path, clock)
    box["html"] = page("new")
    clock.advance(301)
    monkeypatch.setattr(cli, "notify", lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("down")))
    assert run_cli(tmp_path, clock) == 1
    assert read_state(tmp_path)["pages"]["A"]["text"] == "old"

    sent = install_notify(monkeypatch)
    clock.advance(301)
    assert run_cli(tmp_path, clock) == 0
    assert [item["title"] for item in sent] == ["Changed: A"]
    assert read_state(tmp_path)["pages"]["A"]["text"] == "new"


def test_permission_watch_skips_robots_entirely(tmp_path, clock, monkeypatch, allow_robots):
    def no_robots(url, **kwargs):
        raise AssertionError("robots.txt must not be fetched for a permission watch")

    monkeypatch.setattr("requests.get", no_robots)
    _box, calls = install_fetch(monkeypatch, page("old"))
    text = (
        "watches:\n  - name: P\n    url: https://example.com/p\n    selector: '#x'\n"
        "    i_have_permission: 'written OK from example.com, 2026-11'\n"
    )
    assert run_cli(tmp_path, clock, text=text) == 0
    assert calls == ["https://example.com/p"]


def test_test_notify_command(monkeypatch, capsys):
    monkeypatch.setattr(cli, "notify", lambda *args, **kwargs: ["ntfy"])
    assert cli.main(["test-notify"]) == 0
    assert "Test sent via ntfy" in capsys.readouterr().out


def test_removed_watch_is_forgotten(tmp_path, clock, monkeypatch, allow_robots):
    install_fetch(monkeypatch, page("old"))
    install_notify(monkeypatch)
    text = WATCH + "  - name: B\n    url: https://other.example/b\n    selector: '#x'\n"
    monkeypatch.setattr(cli, "fetch_page", lambda watch, rules: (page("old"), 200))
    run_cli(tmp_path, clock, text=WATCH)
    run_cli(tmp_path, clock, text=text)
    assert set(read_state(tmp_path)["pages"]) == {"A", "B"}
    run_cli(tmp_path, clock, text=WATCH)
    assert set(read_state(tmp_path)["pages"]) == {"A"}


def test_robots_unavailable_counts_as_failure_and_never_sends_refusal_alert(tmp_path, clock, monkeypatch, capsys):
    def get_robots(url, **kwargs):
        raise requests.ConnectionError("dns failure")

    monkeypatch.setattr("requests.get", get_robots)
    sent = install_notify(monkeypatch)

    # Round 1
    assert run_cli(tmp_path, clock) == 1
    assert sent == []
    assert "waiting (robots.txt unavailable: dns failure)" in capsys.readouterr().out

    # Round 2
    clock.advance(301)
    assert run_cli(tmp_path, clock) == 1
    assert sent == []

    # Round 3: 3rd failure triggers "Watch broken: A"
    clock.advance(301)
    assert run_cli(tmp_path, clock) == 1
    assert len(sent) == 1
    assert sent[0]["title"] == "Watch broken: A"
    assert "robots.txt unavailable: dns failure" in sent[0]["message"]


def test_two_watches_on_one_site_alternate(tmp_path, clock, monkeypatch, allow_robots):
    box, calls = install_fetch(monkeypatch, page("content"))
    install_notify(monkeypatch)
    text = (
        "watches:\n"
        "  - name: A\n    url: https://example.com/a\n    selector: '#x'\n"
        "  - name: B\n    url: https://example.com/b\n    selector: '#x'\n"
    )
    for _ in range(40):
        run_cli(tmp_path, clock, text=text)
        clock.advance(30)

    assert "https://example.com/a" in calls
    assert "https://example.com/b" in calls
    assert len(calls) >= 4
    for i in range(len(calls) - 1):
        assert calls[i] != calls[i + 1]


def test_redirect_to_disallowed_url_triggers_refusal_alert(tmp_path, clock, monkeypatch):
    def get(url, **kwargs):
        if "robots.txt" in url:
            return Response(200, "User-agent: *\nDisallow: /disallowed\n")
        if url == "https://example.com/page":
            return Response(302, "", {"Location": "/disallowed"})
        return Response(200, "<p>secret</p>")

    monkeypatch.setattr("requests.get", get)
    sent = install_notify(monkeypatch)

    assert run_cli(tmp_path, clock) == 0
    assert len(sent) == 1
    assert sent[0]["title"] == "Not allowed by robots.txt: A"
    assert "Disallow: /disallowed" in sent[0]["message"]
    assert sent[0]["url"] == "https://example.com/disallowed"



