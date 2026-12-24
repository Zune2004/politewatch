"""Turn a page into the text we compare, and decide what is worth alerting about."""

from __future__ import annotations

import difflib
import re
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

MAX_DIFF_LINES = 12
MAX_STORED_CHARS = 1_000_000
REMOVED_TAGS = ("script", "style", "noscript", "template", "svg")
IGNORED_SCHEMES = ("#", "javascript:", "mailto:", "tel:")


class DetectError(Exception):
    """The page could not be read as expected (usually a selector that matched nothing)."""


def _soup(html: str) -> BeautifulSoup:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(REMOVED_TAGS):
        tag.decompose()
    return soup


def _nodes(soup: BeautifulSoup, selector: str | None):
    nodes = soup.select(selector) if selector else [soup.body or soup]
    if not nodes:
        raise DetectError(
            f"selector {selector!r} matched nothing (page layout changed, or the site blocked the check)"
        )
    return nodes


def extract_text(html: str, selector: str | None) -> str:
    lines = []
    for node in _nodes(_soup(html), selector):
        for line in node.get_text("\n").splitlines():
            line = " ".join(line.split())
            if line:
                lines.append(line)
    return "\n".join(lines)


def _text_regex(pattern: str) -> re.Pattern[str]:
    flexible = re.sub(
        r"\\.| ", lambda token: r"\s" if token[0] in (" ", r"\ ") else token[0], pattern
    )
    try:
        return re.compile(flexible, re.IGNORECASE)
    except re.error:
        # A space can be part of regex syntax, such as a range in [ -~].
        return re.compile(pattern, re.IGNORECASE)


def matches(pattern: str, text: str) -> bool:
    return _text_regex(pattern).search(text) is not None


def apply_ignores(text: str, patterns: list[str]) -> str:
    for pattern in patterns:
        text = _text_regex(pattern).sub("", text)
    return "\n".join(line.strip() for line in text.splitlines() if line.strip())


def diff_summary(old: str, new: str) -> str:
    out = []
    diff = difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=0)
    next(diff, None)
    next(diff, None)
    for line in diff:
        if line.startswith("@@"):
            continue
        out.append(line)
    if len(out) > MAX_DIFF_LINES:
        out = out[:MAX_DIFF_LINES] + [f"... and {len(out) - MAX_DIFF_LINES} more changed lines"]
    return "\n".join(out) or "(whitespace-only change)"


def extract_links(html: str, selector: str | None, pattern: str, base_url: str) -> list[tuple[str, str]]:
    """(link text, absolute URL) for every <a href> matching `pattern` on text or URL."""
    regex = re.compile(pattern, flags=re.IGNORECASE)
    found: list[tuple[str, str]] = []
    seen: set[str] = set()
    soup = _soup(html)
    base = soup.find("base", href=True)
    if base:
        try:
            base_url = urljoin(base_url, base["href"])
        except ValueError:
            pass
    for node in _nodes(soup, selector):
        anchors = node.find_all("a", href=True)
        if node.name == "a" and node.has_attr("href"):
            anchors.insert(0, node)
        for anchor in anchors:
            href = anchor["href"].strip()
            if not href or href.startswith(IGNORED_SCHEMES):
                continue
            try:
                url = urljoin(base_url, href)
                urlsplit(url)
            except ValueError:
                continue
            if url in seen:
                continue
            text = " ".join(anchor.get_text(" ").split())
            if regex.search(text) or regex.search(url):
                seen.add(url)
                found.append((text or url, url))
    return found


def new_links(watch: dict, html: str) -> list[tuple[str, str]]:
    pattern = watch.get("new_links")
    if pattern is None:
        return []
    base_url = watch.get("final_url") or watch["url"]
    return extract_links(html, watch.get("selector"), pattern, base_url)


def format_new_links(fresh: list[tuple[str, str]]) -> str | None:
    if not fresh:
        return None
    plural = "" if len(fresh) == 1 else "s"
    body = "\n".join(f"{text} → {url}" for text, url in fresh)
    return f"{len(fresh)} new link{plural}:\n{body}"


def evaluate(watch: dict, old: str, new: str) -> str | None:
    """Return the alert message for this change, or None if no alert is due."""
    if old is None or old == new:
        return None
    appears = watch.get("alert_when_appears")
    gone = watch.get("alert_when_gone")
    if not appears and not gone:
        return diff_summary(old, new)

    reasons = []
    if appears and matches(appears, new) and not matches(appears, old):
        reasons.append(f'Now shows "{appears}"')
    if gone and matches(gone, old) and not matches(gone, new):
        reasons.append(f'No longer shows "{gone}"')
    if not reasons:
        return None
    return "\n".join(reasons) + "\n\n" + diff_summary(old, new)
