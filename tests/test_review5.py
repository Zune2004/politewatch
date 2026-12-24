"""First-use regressions. Line numbers refer to the candidate README."""

import pytest

from test_review3 import Lab, URL, reply


@pytest.fixture
def lab(tmp_path, clock, monkeypatch, capsys):
    return Lab(tmp_path, clock, monkeypatch, capsys)


def test_selected_anchor_is_a_link(lab):
    """179: each matching new link carries its exact URL, including selected anchors."""
    config = "    selector: a.job\n    new_links: 'job'\n"
    lab.pages[URL] = reply('<a class="job" href="/1">Job</a>')
    assert lab.run(config)[0] == 0
    lab.pages[URL] = reply('<a class="job" href="/2">Job</a>')
    assert lab.run(config)[0] == 0
    assert [alert["url"] for alert in lab.sent] == ["https://site.test/2"]


def test_ignore_once_per_snapshot(lab):
    """178: removing the first word from two identical pages must leave equal text."""
    lab.pages[URL] = reply("Monday Store open")
    for _ in range(2):
        assert lab.run("    ignore: ['^\\w+ ']\n")[0] == 0
    assert lab.sent == []


def test_empty_link_regex_ignores_text(lab):
    """179: an empty Python regex matches every link, text changes are ignored."""
    for word in ("Yesterday", "Today"):
        lab.pages[URL] = reply(f'{word}<a href="/job">Job</a>')
        assert lab.run("    new_links: ''\n")[0] == 0
    assert lab.sent == []


def test_oversized_repeat_is_config_error(lab):
    """184, 285: invalid repeat counts should give a named config error and exit 2."""
    rc, output = lab.run("    alert_when_gone: 'x{5000000000}'\n")
    assert rc == 2
    assert "alert_when_gone" in output and "watch 'A'" in output
    assert lab.hits == []


def test_empty_only_cannot_run_every_watch(lab):
    """286: --only with an empty shell variable names no valid watch."""
    lab.pages[URL] = reply("Ready")
    rc, _ = lab.run(args=("--only", ""))
    assert (rc, lab.hits) == (2, [])


def test_null_page_entry_recovers(lab):
    """311: quarantine corrupt state and save a fresh baseline."""
    state = lab.dir / "state.json"
    damaged = '{"pages":{"A":null}}'
    state.write_text(damaged, encoding="utf-8")
    lab.pages[URL] = reply("Ready")
    assert lab.run()[0] == 0
    assert lab.state()["pages"]["A"]["text"] == "Ready"
    assert [p.read_text(encoding="utf-8") for p in lab.dir.glob("state.json.corrupt-*")] == [damaged]
    assert lab.sent == []


def test_redirect_robots_outage_is_failure(lab):
    """285: an unreadable redirect destination's rules are a failure, not a refusal."""
    lab.pages[URL] = reply(status=302, Location="https://other.test/jobs")
    lab.pages["https://other.test/robots.txt"] = reply(status=503)
    rc, _ = lab.run()
    assert (rc, lab.sent) == (1, [])


def test_dry_run_does_not_claim_delivery(lab):
    """164: a preview must not report a successful delivery."""
    lab.pages[URL] = reply("Closed")
    assert lab.run()[0] == 0
    lab.pages[URL] = reply("Open")
    rc, output = lab.run(args=("--dry-run",))
    assert rc == 0
    assert lab.sent == []
    assert "[dry-run] would send: Changed: A\n    -Closed\n    +Open" in output
    assert "A: changed - alert sent" not in output.splitlines()
