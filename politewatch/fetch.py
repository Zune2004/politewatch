"""Fetch a page politely: plain HTTP, or a real headless browser when asked."""

from __future__ import annotations

import time
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from .rules import USER_AGENT, host_key, is_challenge, parse_retry_after

REQUEST_TIMEOUT = 30
BROWSER_TIMEOUT_MS = 60_000
BROWSER_SELECTOR_TIMEOUT_MS = 30_000
BROWSER_IDLE_TIMEOUT_MS = 15_000
MAX_REDIRECTS = 5
REDIRECT_STATUSES = (301, 302, 303, 307, 308)
SKIPPED_RESOURCES = ("image", "media", "font")


class FetchError(Exception):
    """A page could not be fetched (HTTP error, network error or challenge page)."""

    def __init__(self, status, message: str, challenge: bool = False, retry_after=None):
        super().__init__(message)
        self.status = status
        self.challenge = challenge
        self.retry_after = retry_after


class RobotsDisallowedError(FetchError):
    """A redirect target is forbidden by robots.txt."""

    def __init__(self, target_url: str, reason: str):
        super().__init__(None, reason)
        self.target_url = target_url
        self.reason = reason


class PacedError(FetchError):
    """A redirect hop goes to a host that is not due yet; the request was not made."""

    def __init__(self, url: str, retry_in: float, backoff: bool = False):
        host = host_key(url) or url
        kind = "back-off" if backoff else "site pacing"
        super().__init__(None, f"waiting ({kind}, try again in {int(retry_in)} s) for {host}")
        self.url = url
        self.retry_in = int(retry_in)
        self.waiting_kind = kind


def _watch_for_url(watch: dict, url: str) -> dict:
    """i_have_permission belongs to the watch's own host; it never travels to another host."""
    if host_key(watch["url"]) == host_key(url):
        return watch
    target_watch = dict(watch)
    target_watch.pop("i_have_permission", None)
    return target_watch


def _page_title(html: str | None) -> str | None:
    try:
        soup = BeautifulSoup(html or "", "html.parser")
        title = soup.find("title")
    except Exception:
        return None
    return title.get_text(" ", strip=True) if title else None


def _resolve(watch: dict, rules, clock) -> tuple[str, requests.Response]:
    """GET the watch URL, following redirects politely.

    Every request is recorded against the host it went to, and a hop to a host
    that is not due is refused before it is requested.
    """
    current_url = watch["url"]
    redirects_followed = 0
    previous_host = host_key(current_url)

    while True:
        target_watch = _watch_for_url(watch, current_url)
        if rules is not None and redirects_followed > 0:
            allowed, reason = rules.allowed(current_url, target_watch)
            if not allowed:
                raise RobotsDisallowedError(current_url, reason)
            hop_host = host_key(current_url)
            # A redirect to another host is a new site contact and must be paced. A hop on
            # the same host is the site moving us along within one page fetch.
            due, why = (True, "due") if hop_host == previous_host else rules.due(
                current_url, target_watch
            )
            if not due:
                raise PacedError(
                    current_url,
                    rules.wait_seconds(current_url, target_watch),
                    backoff=why.startswith("waiting (back-off"),
                )

        start = clock()
        try:
            response = requests.get(
                current_url,
                headers={"User-Agent": USER_AGENT},
                timeout=REQUEST_TIMEOUT,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            raise FetchError(None, f"request failed: {exc}") from exc

        if rules is not None:
            rules.record_attempt(current_url, watch=target_watch, at=start)
        previous_host = host_key(current_url)

        if response.status_code in REDIRECT_STATUSES:
            location = response.headers.get("Location")
            if location:
                if redirects_followed >= MAX_REDIRECTS:
                    raise FetchError(None, "too many redirects (exceeded 5)")
                redirects_followed += 1
                current_url = urljoin(current_url, location)
                continue
        return current_url, response


def _plain(watch: dict, rules=None) -> tuple[str, int]:
    clock = getattr(rules, "clock", time.time)
    _final_url, response = _resolve(watch, rules, clock)

    if response.status_code >= 400:
        raise FetchError(
            response.status_code,
            f"HTTP {response.status_code}",
            retry_after=parse_retry_after(response.headers.get("Retry-After"), clock=clock),
        )
    if response.status_code == 200:
        title = _page_title(response.text)
        if is_challenge(title):
            raise FetchError(response.status_code, f"challenge page: {title!r}", challenge=True)
    return response.text, response.status_code


def _browser(watch: dict, rules) -> tuple[str, int | None]:
    clock = getattr(rules, "clock", time.time)
    try:
        from playwright.sync_api import Error as PlaywrightError, sync_playwright
    except ImportError as exc:
        raise FetchError(
            None,
            'this watch needs Playwright: pip install "politewatch[browser]" '
            "then python -m playwright install chromium",
        ) from exc

    final_url, precheck = _resolve(watch, rules, clock)
    if precheck.status_code >= 400:
        raise FetchError(
            precheck.status_code,
            f"HTTP {precheck.status_code}",
            retry_after=parse_retry_after(precheck.headers.get("Retry-After"), clock=clock),
        )
    if rules is not None and host_key(final_url) != host_key(watch["url"]):
        target_watch = _watch_for_url(watch, final_url)
        allowed, reason = rules.allowed(final_url, target_watch)
        if not allowed:
            raise RobotsDisallowedError(final_url, reason)

    blocked_count = 0
    last_blocked_url = None
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page(user_agent=USER_AGENT, service_workers="block")

                def handle_route(route):
                    nonlocal blocked_count, last_blocked_url
                    req = route.request
                    if req.resource_type in SKIPPED_RESOURCES:
                        route.abort()
                        return
                    if rules is None or not req.url.startswith(("http://", "https://")):
                        route.continue_()
                        return
                    req_watch = _watch_for_url(watch, req.url)
                    allowed, _reason = rules.allowed(req.url, req_watch)
                    if not allowed:
                        blocked_count += 1
                        last_blocked_url = req.url
                        route.abort()
                        return
                    # Resolve the hop ourselves so a redirect into a disallowed path is
                    # never requested: Chromium does not call this handler for redirect hops.
                    start = clock()
                    response = route.fetch(max_redirects=0)
                    rules.record_attempt(req.url, watch=req_watch, at=start)
                    if response.status in REDIRECT_STATUSES:
                        location = response.headers.get("location") or response.headers.get(
                            "Location"
                        )
                        if location:
                            target_url = urljoin(req.url, location)
                            target_watch = _watch_for_url(watch, target_url)
                            target_allowed, _reason = rules.allowed(target_url, target_watch)
                            if not target_allowed:
                                blocked_count += 1
                                last_blocked_url = target_url
                                route.abort()
                                return
                    route.fulfill(response=response)

                page.route("**/*", handle_route)
                response = page.goto(
                    final_url, wait_until="domcontentloaded", timeout=BROWSER_TIMEOUT_MS
                )
                status = response.status if response else None
                if status is not None and status >= 400:
                    raise FetchError(
                        status,
                        f"HTTP {status}",
                        retry_after=parse_retry_after(response.headers.get("Retry-After"), clock=clock),
                    )
                if blocked_count > 0 and (
                    page.url.startswith("chrome-error://") or page.url == "about:blank"
                ):
                    target = last_blocked_url or final_url
                    raise RobotsDisallowedError(
                        target,
                        "navigation to a page robots.txt disallows was blocked: " + target,
                    )
                if rules is not None and page.url != final_url:
                    target_watch = _watch_for_url(watch, page.url)
                    allowed, reason = rules.allowed(page.url, target_watch)
                    if not allowed:
                        raise RobotsDisallowedError(page.url, reason)
                if is_challenge(page.title()):
                    raise FetchError(status, f"challenge page: {page.title()!r}", challenge=True)
                if watch.get("selector"):
                    page.wait_for_selector(
                        watch["selector"], timeout=BROWSER_SELECTOR_TIMEOUT_MS
                    )
                else:
                    try:
                        page.wait_for_load_state("networkidle", timeout=BROWSER_IDLE_TIMEOUT_MS)
                    except PlaywrightError:
                        pass  # busy pages never go idle; use what has loaded
                if blocked_count > 0:
                    print(f"  blocked {blocked_count} requests disallowed by robots.txt")
                return page.content(), status
            finally:
                browser.close()
    except FetchError:
        raise
    except PlaywrightError as exc:
        raise FetchError(None, f"browser failed: {str(exc).splitlines()[0]}") from exc


def fetch_page(watch: dict, rules) -> tuple[str, int | None]:
    """(HTML, HTTP status). Every request carries the politewatch User-Agent."""
    if watch.get("browser"):
        return _browser(watch, rules)
    return _plain(watch, rules)


def fetch(watch: dict, rules) -> str:
    return fetch_page(watch, rules)[0]
