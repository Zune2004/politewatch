import builtins

import pytest
import requests

from helpers import Response
from politewatch.fetch import FetchError, fetch, fetch_page
from politewatch.rules import Rules, USER_AGENT


def test_plain_fetch_uses_our_user_agent_and_30s_timeout(monkeypatch):
    calls = []

    def get(url, **kwargs):
        calls.append((url, kwargs))
        return Response(200, "<p>hi</p>")

    monkeypatch.setattr("requests.get", get)
    html = fetch({"name": "A", "url": "https://example.com/"}, Rules({}))
    assert html == "<p>hi</p>"
    assert calls[0][1]["headers"] == {"User-Agent": USER_AGENT}
    assert calls[0][1]["timeout"] == 30


def test_plain_fetch_raises_with_the_status_and_retry_after(monkeypatch):
    monkeypatch.setattr(
        "requests.get", lambda url, **kwargs: Response(429, "slow down", {"Retry-After": "1200"})
    )
    with pytest.raises(FetchError) as caught:
        fetch_page({"name": "A", "url": "https://example.com/"}, Rules({}))
    assert caught.value.status == 429
    assert caught.value.retry_after == 1200


def test_network_error_becomes_a_fetch_error(monkeypatch):
    def get(url, **kwargs):
        raise requests.ConnectionError("offline")

    monkeypatch.setattr("requests.get", get)
    with pytest.raises(FetchError, match="request failed") as caught:
        fetch({"name": "A", "url": "https://example.com/"}, Rules({}))
    assert caught.value.status is None


def test_browser_watch_without_playwright_says_how_to_install_it(monkeypatch):
    real_import = builtins.__import__

    def no_playwright(name, *args, **kwargs):
        if name.startswith("playwright"):
            raise ModuleNotFoundError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_playwright)
    watch = {"name": "A", "url": "https://example.com/", "browser": True}
    with pytest.raises(FetchError, match="Playwright") as caught:
        fetch_page(watch, Rules({}))
    assert 'pip install "politewatch[browser]"' in str(caught.value)
    assert "python -m playwright install chromium" in str(caught.value)


def test_redirect_follows_and_checks_allow_redirects_false(monkeypatch):
    calls = []

    def get(url, **kwargs):
        calls.append((url, kwargs))
        if url == "https://example.com/start":
            return Response(302, "", {"Location": "/final"})
        return Response(200, "<p>destination</p>")

    monkeypatch.setattr("requests.get", get)
    html = fetch({"name": "A", "url": "https://example.com/start"}, Rules({}))
    assert html == "<p>destination</p>"
    # Call sequence: start, then robots.txt for redirect target, then final
    assert [c[0] for c in calls] == [
        "https://example.com/start",
        "https://example.com/robots.txt",
        "https://example.com/final",
    ]
    assert calls[0][1]["allow_redirects"] is False
    assert calls[2][1]["allow_redirects"] is False


def test_redirect_exceeding_5_raises_fetch_error(monkeypatch):
    def get(url, **kwargs):
        return Response(302, "", {"Location": url + "-next"})

    monkeypatch.setattr("requests.get", get)
    with pytest.raises(FetchError, match="too many redirects"):
        fetch({"name": "A", "url": "https://example.com/start"}, Rules({}))


def test_redirect_to_disallowed_target_raises_robots_disallowed(monkeypatch):
    def get(url, **kwargs):
        if url == "https://example.com/robots.txt":
            return Response(200, "User-agent: *\nDisallow: /disallowed\n")
        if url == "https://example.com/start":
            return Response(302, "", {"Location": "/disallowed"})
        return Response(200, "<p>secret</p>")

    monkeypatch.setattr("requests.get", get)
    rules = Rules({})
    from politewatch.fetch import RobotsDisallowedError

    with pytest.raises(RobotsDisallowedError) as caught:
        fetch_page({"name": "A", "url": "https://example.com/start"}, rules)
    assert caught.value.target_url == "https://example.com/disallowed"
    assert "Disallow: /disallowed" in caught.value.reason

