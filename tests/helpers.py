import sys
import types

import requests


class Clock:
    """A fake wall clock so pacing and back-off are tested without sleeping."""

    def __init__(self, start=1_700_000_000.0):
        self.now = start

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds
        return self.now

    def set(self, value):
        self.now = value


class Response:
    def __init__(self, status_code=200, text="", headers=None):
        self.status_code = status_code
        self.text = text
        self.headers = headers or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")


def page(body, selector="#x"):
    return f"<html><body><nav>Menu</nav><div id='x'>{body}</div><script>x=1</script></body></html>"


def robots(text, status=200):
    def get(url, **kwargs):
        return Response(status, text)

    return get


def install_fake_playwright(monkeypatch, sync_playwright_func):
    """Fake playwright modules via sys.modules, so the tests run without the real package."""
    api = types.ModuleType("playwright.sync_api")
    api.Error = Exception
    api.sync_playwright = sync_playwright_func
    package = types.ModuleType("playwright")
    package.sync_api = api
    monkeypatch.setitem(sys.modules, "playwright", package)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", api)
