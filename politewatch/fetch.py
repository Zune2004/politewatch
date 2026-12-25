"""Fetch a page politely: plain HTTP, or a real headless browser when asked."""

from __future__ import annotations

import re
import time
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup
from bs4.dammit import UnicodeDammit
from urllib3.exceptions import LocationParseError
from urllib3.util import parse_url

from .rules import BLOCK_STATUSES, USER_AGENT, host_key, is_challenge, parse_retry_after

REQUEST_TIMEOUT = 30
BROWSER_TIMEOUT_MS = 60_000
BROWSER_SELECTOR_TIMEOUT_MS = 30_000
BROWSER_IDLE_TIMEOUT_MS = 15_000
MAX_REDIRECTS = 5
REDIRECT_STATUSES = (301, 302, 303, 307, 308)
SKIPPED_RESOURCES = ("image", "media", "font")


class FetchError(Exception):
    """A page could not be fetched (HTTP error, network error or challenge page)."""

    def __init__(self, status, message: str, challenge: bool = False, retry_after=None, url=None):
        super().__init__(message)
        self.status = status
        self.challenge = challenge
        self.retry_after = retry_after
        self.url = url


class RobotsDisallowedError(FetchError):
    """A redirect target is forbidden by robots.txt."""

    def __init__(self, target_url: str, reason: str):
        super().__init__(None, reason, url=target_url)
        self.target_url = target_url
        self.reason = reason


class RobotsUnavailableError(FetchError):
    """A target could not be checked because its robots.txt was unavailable."""


class PacedError(FetchError):
    """A redirect hop goes to a host that is not due yet; the request was not made."""

    def __init__(self, url: str, retry_in: float, backoff: bool = False):
        host = host_key(url) or url
        kind = "back-off" if backoff else "site pacing"
        super().__init__(None, f"waiting ({kind}, try again in {int(retry_in)} s) for {host}", url=url)
        self.retry_in = int(retry_in)
        self.waiting_kind = kind


def _watch_for_url(watch: dict, url: str) -> dict:
    """i_have_permission belongs to the watch's own host; it never travels to another host."""
    if host_key(watch["url"]) == host_key(url):
        return watch
    target_watch = dict(watch)
    target_watch.pop("i_have_permission", None)
    return target_watch


def _check_target_robots(rules, url: str, watch: dict) -> None:
    allowed, reason = rules.allowed(url, watch)
    if not allowed:
        robots = rules.robots_info(url)
        if robots.get("status") == "unavailable" and not robots.get("refused"):
            # The robots cache already tracks retries. This is not a page HTTP error.
            raise RobotsUnavailableError(None, reason, url=url)
        raise RobotsDisallowedError(url, reason)


def _page_title(html: str | None) -> str | None:
    try:
        soup = BeautifulSoup(html or "", "html.parser")
        title = soup.find("title")
    except Exception:
        return None
    return title.get_text(" ", strip=True) if title else None


def _redirect_target(url: str, location: str, hops: int) -> str:
    if hops >= MAX_REDIRECTS:
        raise FetchError(None, f"too many redirects (exceeded {MAX_REDIRECTS})", url=url)
    try:
        target = urljoin(url, location)
        parts = parse_url(target)
        if parts.scheme in ("http", "https") and parts.host:
            return target
    except (ValueError, LocationParseError):
        pass
    raise FetchError(None, f"invalid redirect Location {location!r}", url=url)


def _header(headers, name: str) -> str | None:
    if not headers:
        return None
    val = headers.get(name)
    if val is not None:
        return val
    target = name.lower()
    for key, value in headers.items():
        if str(key).lower() == target:
            return value
    return None


def _resolve(watch: dict, rules, clock) -> tuple[str, requests.Response, bool]:
    """GET the watch URL, following redirects politely.

    Every request is recorded against the host it went to, and a hop to a host
    that is not due is refused before it is requested.
    """
    current_url = watch["url"]
    redirects_followed = 0
    contacted_hosts: set[str] = set()
    cond = None if watch.get("browser") else watch.get("_conditional")

    while True:
        target_watch = _watch_for_url(watch, current_url)
        if rules is not None and redirects_followed > 0:
            _check_target_robots(rules, current_url, target_watch)
            hop_host = host_key(current_url)
            # Only the first hop to a host is a new site contact in this fetch.
            due, why = (True, "due") if hop_host in contacted_hosts else rules.due(
                current_url, target_watch
            )
            if not due:
                raise PacedError(
                    current_url,
                    rules.wait_seconds(current_url, target_watch),
                    backoff=why.startswith("waiting (back-off"),
                )

        headers = {"User-Agent": USER_AGENT}
        sent_validators = False
        if cond and current_url == cond.get("url"):
            if cond.get("etag"):
                headers["If-None-Match"] = cond["etag"]
                sent_validators = True
            if cond.get("last_modified"):
                headers["If-Modified-Since"] = cond["last_modified"]
                sent_validators = True

        start = clock()
        try:
            response = requests.get(
                current_url,
                headers=headers,
                timeout=REQUEST_TIMEOUT,
                allow_redirects=False,
            )
        except (requests.RequestException, ValueError) as exc:
            # requests parses the Location header itself and lets a plain ValueError out.
            raise FetchError(None, f"request failed: {exc}", url=current_url) from exc

        if rules is not None:
            rules.record_attempt(current_url, watch=target_watch, at=start)
        contacted_hosts.add(host_key(current_url))

        if response.status_code in REDIRECT_STATUSES:
            location = _header(response.headers, "Location")
            if location:
                current_url = _redirect_target(current_url, location, redirects_followed)
                redirects_followed += 1
                continue
        return current_url, response, sent_validators


def _plain(watch: dict, rules=None) -> tuple[str, int]:
    clock = getattr(rules, "clock", time.time)
    watch.pop("_validators", None)
    watch.pop("_host_blocked", None)
    final_url, response, sent_validators = _resolve(watch, rules, clock)
    watch["final_url"] = final_url
    status = response.status_code
    retry_after = parse_retry_after(_header(response.headers, "Retry-After"), clock=clock)
    if status == 304:
        if not sent_validators:
            raise FetchError(status, "HTTP 304", retry_after=retry_after, url=final_url)
        return "", 304
    if status >= 400:
        raise FetchError(status, f"HTTP {status}", retry_after=retry_after, url=final_url)

    content_type = _header(response.headers, "Content-Type") or ""
    content = getattr(response, "content", None)
    text = None
    if content and not re.search(r"(?:^|;)\s*charset\s*=", content_type, re.IGNORECASE):
        text = UnicodeDammit(content, is_html=True).unicode_markup
    if text is None:
        text = response.text
    if status == 200:
        title = _page_title(text)
        if is_challenge(title):
            raise FetchError(
                status, f"challenge page: {title!r}", challenge=True,
                retry_after=retry_after, url=final_url,
            )
        etag = (_header(response.headers, "ETag") or "").strip() or None
        last_modified = (_header(response.headers, "Last-Modified") or "").strip() or None
        if etag or last_modified:
            watch["_validators"] = {
                "url": final_url,
                "etag": etag,
                "last_modified": last_modified,
            }
    return text, status


def _browser(watch: dict, rules) -> tuple[str, int | None]:
    clock = getattr(rules, "clock", time.time)
    watch.pop("_validators", None)
    watch.pop("_host_blocked", None)
    try:
        from playwright.sync_api import Error as PlaywrightError, sync_playwright
    except ImportError as exc:
        raise FetchError(
            None,
            'this watch needs Playwright: pip install "politewatch[browser]" '
            "then python -m playwright install chromium",
        ) from exc

    final_url, precheck, _ = _resolve(watch, rules, clock)
    if precheck.status_code == 304 or precheck.status_code >= 400:
        raise FetchError(
            precheck.status_code,
            f"HTTP {precheck.status_code}",
            retry_after=parse_retry_after(_header(precheck.headers, "Retry-After"), clock=clock),
            url=final_url,
        )
    if rules is not None and host_key(final_url) != host_key(watch["url"]):
        target_watch = _watch_for_url(watch, final_url)
        _check_target_robots(rules, final_url, target_watch)

    blocked_count = 0
    last_blocked_url = None
    navigation_error = None
    blocked_hosts: set[str] = set()
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page(user_agent=USER_AGENT, service_workers="block")

                def handle_route(route):
                    nonlocal blocked_count, last_blocked_url, navigation_error
                    req = route.request
                    if req.resource_type in SKIPPED_RESOURCES:
                        route.abort()
                        return
                    if rules is None or not req.url.startswith(("http://", "https://")):
                        route.continue_()
                        return
                    navigation = getattr(req, "is_navigation_request", lambda: False)()
                    # Iframes navigate too, but a refused iframe must not fail the whole watch.
                    in_iframe = getattr(getattr(req, "frame", None), "parent_frame", None) is not None
                    target = req.url
                    try:
                        for hops in range(MAX_REDIRECTS + 1):
                            target_watch = _watch_for_url(watch, target)
                            target_host = host_key(target)
                            if target_host in blocked_hosts or rules.backoff(target)[0]:
                                raise PacedError(target, rules.wait_seconds(target, target_watch), backoff=True)
                            _check_target_robots(rules, target, target_watch)

                            start = clock()
                            try:
                                response = route.fetch(url=target, max_redirects=0)
                            finally:
                                rules.record_attempt(target, watch=target_watch, at=start)

                            if not (navigation and not in_iframe) and response.status in BLOCK_STATUSES:
                                if target_host and target_host not in blocked_hosts:
                                    blocked_hosts.add(target_host)
                                    retry_after = parse_retry_after(
                                        _header(response.headers, "Retry-After"), clock=clock
                                    )
                                    rules.record_block(
                                        target, retry_after=retry_after, watch=target_watch, at=start
                                    )
                                route.fulfill(response=response)
                                return

                            location = _header(response.headers, "Location")
                            if response.status not in REDIRECT_STATUSES or not location:
                                break
                            previous, target = target, _redirect_target(target, location, hops)
                            # route.fetch repeats the method, body and headers: never send a
                            # POST on, or a page's Authorization header to another host.
                            if getattr(req, "method", "GET") not in ("GET", "HEAD") or (
                                host_key(target) != host_key(previous)
                                and "authorization" in getattr(req, "headers", {})
                            ):
                                raise FetchError(None, "redirect not followed", url=target)
                    except FetchError as exc:
                        if isinstance(exc, RobotsDisallowedError):
                            blocked_count += 1
                            last_blocked_url = exc.target_url
                        if navigation and not in_iframe:
                            navigation_error = exc
                        route.abort()
                        return
                    except PlaywrightError:
                        route.abort()
                        return

                    # Preserve the navigation URL so relative links use the final page as their base.
                    if navigation and target != req.url:
                        route.fulfill(status=302, headers={"location": target})
                    else:
                        route.fulfill(response=response)

                page.route("**/*", handle_route)
                try:
                    response = page.goto(
                        final_url, wait_until="domcontentloaded", timeout=BROWSER_TIMEOUT_MS
                    )
                except PlaywrightError:
                    if navigation_error is not None:
                        raise navigation_error
                    raise
                if isinstance(navigation_error, RobotsUnavailableError):
                    raise navigation_error
                status = response.status if response else None
                headers = getattr(response, "headers", {})
                retry_after = parse_retry_after(
                    headers.get("retry-after") or headers.get("Retry-After"), clock=clock
                )
                if status is not None and status >= 400:
                    raise FetchError(status, f"HTTP {status}", retry_after=retry_after, url=page.url)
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
                    _check_target_robots(rules, page.url, target_watch)
                title = page.title()
                if is_challenge(title):
                    raise FetchError(
                        status, f"challenge page: {title!r}", challenge=True,
                        retry_after=retry_after, url=page.url,
                    )
                try:
                    if watch.get("selector"):
                        page.wait_for_selector(watch["selector"], timeout=BROWSER_SELECTOR_TIMEOUT_MS)
                    else:
                        page.wait_for_load_state("networkidle", timeout=BROWSER_IDLE_TIMEOUT_MS)
                except PlaywrightError:
                    pass  # Use the loaded content and let text extraction check the selector.
                if isinstance(navigation_error, RobotsUnavailableError):
                    raise navigation_error
                if blocked_count > 0:
                    print(f"  blocked {blocked_count} requests disallowed by robots.txt")
                watch["final_url"] = page.url
                if host_key(watch["url"]) in blocked_hosts or host_key(page.url) in blocked_hosts:
                    watch["_host_blocked"] = True
                return page.content(), status
            finally:
                browser.close()
    except FetchError:
        raise
    except PlaywrightError as exc:
        message = str(exc).partition("\n")[0]
        raise FetchError(None, f"browser failed: {message}", url=final_url) from exc


def fetch_page(watch: dict, rules) -> tuple[str, int | None]:
    """(HTML, HTTP status). Every request carries the politewatch User-Agent."""
    if watch.get("browser"):
        return _browser(watch, rules)
    return _plain(watch, rules)


def fetch(watch: dict, rules) -> str:
    return fetch_page(watch, rules)[0]
