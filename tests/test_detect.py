import pytest

from helpers import page
from politewatch.detect import (
    DetectError,
    apply_ignores,
    diff_summary,
    evaluate,
    extract_links,
    extract_text,
    format_new_links,
    new_links,
)


def test_extract_text_uses_the_selector_and_drops_scripts():
    assert extract_text(page("Coming soon"), "#x") == "Coming soon"
    assert "x=1" not in extract_text(page("a"), None)


def test_extract_text_raises_when_the_selector_misses():
    with pytest.raises(DetectError, match="matched nothing"):
        extract_text(page("a"), ".missing")


def test_apply_ignores_strips_noise():
    assert apply_ignores("Price 10\n123 views", [r"\d+ views"]) == "Price 10"


def test_diff_summary_shows_added_and_removed_lines():
    summary = diff_summary("A\nB", "A\nC")
    assert "-B" in summary
    assert "+C" in summary


def test_evaluate_plain_change_and_first_run():
    watch = {"name": "x", "url": "u"}
    assert evaluate(watch, None, "new") is None
    assert evaluate(watch, "same", "same") is None
    assert "+B" in evaluate(watch, "A", "B")


def test_evaluate_appears_is_edge_triggered():
    watch = {"alert_when_appears": "book now"}
    assert evaluate(watch, "Coming soon", "Coming soon!") is None
    assert "Now shows" in evaluate(watch, "Shows", "Shows BOOK NOW")
    assert evaluate(watch, "Book now 6pm", "Book now 7pm") is None


def test_evaluate_gone_is_edge_triggered():
    watch = {"alert_when_gone": "coming soon"}
    assert "No longer shows" in evaluate(watch, "Coming soon", "Shows at 7pm")
    assert evaluate(watch, "gone", "gone again") is None


def test_extract_links_returns_absolute_urls():
    html = '<div id="x"><a href="/job/1">Job one</a></div>'
    assert extract_links(html, "#x", "job", "https://example.com/") == [
        ("Job one", "https://example.com/job/1")
    ]


def test_extract_links_respects_the_selector():
    html = (
        '<nav><a href="/nav">Job nav</a></nav>'
        '<div id="x"><a href="/job/1">Job one</a></div>'
    )
    links = extract_links(html, "#x", "job", "https://example.com/")
    assert [url for _text, url in links] == ["https://example.com/job/1"]


def test_extract_links_can_match_the_url_too():
    html = '<div id="x"><a href="/careers/42">Apply</a></div>'
    assert extract_links(html, "#x", r"careers/\d+", "https://example.com/") == [
        ("Apply", "https://example.com/careers/42")
    ]


def test_extract_links_drops_duplicates_and_empty_hrefs():
    html = (
        '<div id="x"><a href="/job/1">One</a><a href="/job/1">Again</a>'
        '<a>No href</a><a href="#top">Top</a></div>'
    )
    assert extract_links(html, "#x", "job", "https://example.com/") == [
        ("One", "https://example.com/job/1")
    ]


def test_new_links_reads_the_watch_regex():
    watch = {"url": "https://example.com/", "new_links": "job", "selector": "#x"}
    html = '<div id="x"><a href="/job/9">Job nine</a></div>'
    assert new_links(watch, html) == [("Job nine", "https://example.com/job/9")]


def test_format_new_links_names_every_url():
    message = format_new_links([("One", "https://e/1"), ("Two", "https://e/2")])
    assert message.startswith("2 new links:")
    assert "One → https://e/1" in message
    assert "Two → https://e/2" in message
    assert format_new_links([]) is None
