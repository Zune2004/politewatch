"""The site-rules guard: robots.txt, per-host pacing and back-off.

Every fetch (plain and browser) goes through this module, so the tool never
takes more from a site than its robots.txt and pacing allow.
"""

from __future__ import annotations

import email.utils
import math
import sys
import time
from datetime import timezone
from urllib.parse import quote, urlsplit

import requests
from requests.utils import requote_uri
from urllib3.exceptions import LocationParseError
from urllib3.util import parse_url

USER_AGENT = "politewatch/0.2 (+https://github.com/Zune2004/politewatch)"
PRODUCT_TOKEN = "politewatch"
HOST_GAP_SECONDS = 300
GAP_TOLERANCE_SECONDS = 1.0
PERMISSION_GAP_SECONDS = 30
ROBOTS_MAX_AGE_SECONDS = 24 * 60 * 60
ROBOTS_UNAVAILABLE_CACHE_SECONDS = 10 * 60
ROBOTS_REFUSAL_CAP_SECONDS = 24 * 60 * 60
ROBOTS_UNAVAILABLE_CAP_SECONDS = 6 * 60 * 60
ROBOTS_TIMEOUT = 15
ROBOTS_MAX_BYTES = 500 * 1024
BACKOFF_BASE_SECONDS = 600
BACKOFF_CAP_SECONDS = 6 * 60 * 60
BACKOFF_MAX_SECONDS = 7 * 24 * 60 * 60
BLOCK_STATUSES = frozenset({403, 429, 503})
CHALLENGE_MARKERS = ("just a moment", "attention required", "captcha")
UNRESERVED_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._~"
)


def host_key(url: str) -> str:
    """The pacing key: lowercase host, no userinfo, no trailing dot, default port dropped."""
    return _authority(url, drop_default=True)


def _authority(url: str, drop_default: bool) -> str:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if not host.isascii():
        try:
            prepared = requests.PreparedRequest()
            prepared.prepare_url(url, None)
            host = urlsplit(prepared.url).hostname or host
        except (requests.RequestException, ValueError, LocationParseError):
            pass
    if host.endswith("."):
        host = host.rstrip(".")
    if ":" in host:
        host = f"[{host}]"
    try:
        port = parts.port
    except ValueError:
        port = None
    default_port = {"http": 80, "https": 443}.get((parts.scheme or "").lower())
    if port is not None and (not drop_default or port != default_port):
        host = f"{host}:{port}"
    return host


def is_challenge(title: str | None) -> bool:
    """A bot-check page, recognised by its title alone. We never try to get past one."""
    text = (title or "").lower()
    return any(marker in text for marker in CHALLENGE_MARKERS)


def parse_retry_after(value: str | None, clock=time.time) -> float | None:
    if not value or not isinstance(value, str):
        return None
    value = value.strip()
    if not value:
        return None
    try:
        num = float(value)
        if not math.isfinite(num) or num < 0:
            return None
        return num
    except ValueError:
        pass
    try:
        dt = email.utils.parsedate_to_datetime(value)
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            now = clock() if callable(clock) else float(clock)
            return max(0.0, dt.timestamp() - now)
    except Exception:
        pass
    return None


def _strip_bom(text: str) -> str:
    if text.startswith("\ufeff"):
        text = text.lstrip("\ufeff")
    if text.startswith("\u00ef\u00bb\u00bf"):
        text = text[len("\u00ef\u00bb\u00bf"):]
    return text


def _normalize_for_match(raw: str) -> str:
    """RFC 9309 2.2.2: percent-encode non-ASCII (UTF-8), decode unreserved ASCII escapes."""
    encoded = quote(raw, safe="/%!*=$:;@&()+,?'-._~")
    out: list[str] = []
    i = 0
    while i < len(encoded):
        ch = encoded[i]
        if ch == "%" and i + 2 < len(encoded):
            hexpart = encoded[i + 1 : i + 3]
            try:
                val = int(hexpart, 16)
            except ValueError:
                out.append(ch)
                i += 1
                continue
            c = chr(val)
            if c in UNRESERVED_CHARS:
                out.append(c)
            else:
                out.append(f"%{hexpart.upper()}")
            i += 3
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _glob_match(pattern: str, target: str, anchored: bool) -> bool:
    """Linear-time '*' glob matching (no regex backtracking)."""
    prefix, *chunks = pattern.split("*")
    if not chunks:
        return target == prefix if anchored else target.startswith(prefix)
    if not target.startswith(prefix):
        return False
    start, end = len(prefix), len(target)
    if anchored:
        suffix = chunks.pop()
        if not target.endswith(suffix):
            return False
        end -= len(suffix)
    # Reserve the anchored suffix and search forward without revisiting matches.
    for chunk in chunks:
        if chunk:
            pos = target.find(chunk, start, end)
            if pos < 0:
                return False
            start = pos + len(chunk)
    return start <= end


class _RobotsGroup:
    def __init__(self):
        self.agents: list[str] = []
        self.rules: list[tuple[str, str]] = []  # ("allow" | "disallow", raw_pattern)
        self.crawl_delay: float | None = None


def _parse_robots(text: str) -> list[_RobotsGroup]:
    groups: list[_RobotsGroup] = []
    current: _RobotsGroup | None = None
    in_rules = False

    for raw_line in _strip_bom(text or "").splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            # RFC 9309: empty lines are allowed inside a group. They do not end a group;
            # only a user-agent line that follows a rule line starts a new group.
            continue
        field, sep, value = line.partition(":")
        if not sep:
            continue
        field = field.strip().lower()
        value = value.strip()
        if field == "user-agent":
            if in_rules or current is None:
                if current and current.agents:
                    groups.append(current)
                current = _RobotsGroup()
                in_rules = False
            current.agents.append(value.lower())
        elif current and current.agents and field in ("allow", "disallow", "crawl-delay"):
            in_rules = True
            if field in ("allow", "disallow"):
                current.rules.append((field, value))
            else:
                delay = Rules._finite_non_negative(value)
                if delay is not None:
                    current.crawl_delay = delay

    if current and current.agents:
        groups.append(current)
    return groups


def _select_groups(groups: list[_RobotsGroup]) -> list[_RobotsGroup]:
    # "politewatch/2.0" in robots.txt still names us: compare the product token before any version
    selected = [g for g in groups if any(a.strip().lower().split("/")[0].strip() == PRODUCT_TOKEN for a in g.agents)]
    if not selected:
        selected = [g for g in groups if any(a.strip() == "*" for a in g.agents)]
    return selected


def _compiled_rules(groups: list[_RobotsGroup]) -> tuple[list[tuple[str, str]], float | None]:
    rules: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()  # repeated rules change nothing; keep the state small
    crawl_delay = None
    for g in groups:
        for rule_type, raw_pattern in g.rules:
            if not raw_pattern or (rule_type, raw_pattern) in seen:
                continue
            seen.add((rule_type, raw_pattern))
            rules.append((rule_type, raw_pattern))
        if g.crawl_delay is not None and crawl_delay is None:
            crawl_delay = g.crawl_delay
    return rules, crawl_delay


def _match_compiled_rules(
    compiled_rules: list[tuple[str, str]], url: str
) -> tuple[bool, str, float | None]:
    try:
        # As sent: requests decodes %2e to '.', and servers then resolve '..'.
        parts = parse_url(requote_uri(url))
        host = host_key(url)
    except (LocationParseError, ValueError):
        return False, f"cannot match robots.txt for invalid URL: {url!r}", None
    path = parts.path or "/"
    if path == "/robots.txt":
        return True, f"robots.txt from {host} allows /robots.txt", None

    target = f"{path}?{parts.query}" if parts.query else path
    if not target.startswith("/"):
        target = "/" + target
    norm_target = _normalize_for_match(target)

    best_match: tuple[int, int, str] | None = None
    for rule_type, raw_pattern in compiled_rules:
        norm_pattern = _normalize_for_match(raw_pattern)
        anchored = norm_pattern.endswith("$")
        content = norm_pattern[:-1] if anchored else norm_pattern
        if _glob_match(content, norm_target, anchored):
            score = (len(norm_pattern), 1 if rule_type == "allow" else 0)
            rule_str = f"{rule_type.title()}: {raw_pattern}"
            if best_match is None or score > (best_match[0], best_match[1]):
                best_match = (score[0], score[1], rule_str)

    if best_match is None:
        return True, f"robots.txt from {host} has no rule against this page", None

    is_allowed = best_match[1] == 1
    reason = f"robots.txt from {host} says '{best_match[2]}'"
    return is_allowed, reason, None


def _match_robots(text: str, url: str) -> tuple[bool, str, float | None]:
    groups = _parse_robots(text)
    selected = _select_groups(groups)
    compiled_rules, crawl_delay = _compiled_rules(selected)
    allowed, reason, _ = _match_compiled_rules(compiled_rules, url)
    return allowed, reason, crawl_delay


class Rules:
    """Answers "may we fetch this URL now?" and remembers the answers in a state dict."""

    def __init__(self, state: dict, clock=time.time):
        self.state = state
        self.clock = clock
        self.hosts = state.setdefault("hosts", {})
        for name, entry in list(self.hosts.items()):
            if "robots" in entry and "scheme" not in entry["robots"]:
                entry.setdefault("legacy_robots", []).append(entry.pop("robots"))
            if not name.isascii():
                # Preserve explicit ports in old pacing keys, even :80 or :443.
                key = _authority("https://" + name, drop_default=False)
                if key != name:
                    merged = self._entry(key)
                    for field in ("last_fetch", "last_permission_fetch", "backoff_until", "backoff_level"):
                        if field in entry:
                            merged[field] = max(entry[field], merged.get(field, entry[field]))
                    merged.setdefault("legacy_robots", []).extend(entry.get("legacy_robots", []))
                    del self.hosts[name]

    # ------------------------------------------------------------ helpers

    @staticmethod
    def _host(url: str) -> str:
        return host_key(url)

    def _entry(self, host: str) -> dict:
        return self.hosts.setdefault(host, {})

    def _robots_url(self, url: str) -> str:
        parts = urlsplit(url)
        return f"{parts.scheme}://{host_key(url)}/robots.txt"

    # ------------------------------------------------------------ robots.txt

    def _fetch_robots(self, url: str) -> dict:
        try:
            response = requests.get(
                self._robots_url(url),
                headers={"User-Agent": USER_AGENT},
                timeout=ROBOTS_TIMEOUT,
            )
        except (requests.RequestException, ValueError) as exc:  # ValueError: malformed redirect
            return {"status": "unavailable", "error": str(exc)}
        if response.status_code == 429 or response.status_code >= 500:
            return {
                "status": "unavailable",
                "code": response.status_code,
                "retry_after": parse_retry_after(
                    response.headers.get("Retry-After"), clock=self.clock
                ),
            }
        if response.status_code in (401, 403):
            # Deliberately stricter than RFC 9309: the owner rule is "never break a site's rules";
            # a site whose edge answers 401/403 to our robots.txt request is refusing us.
            return {
                "status": "unavailable",
                "code": response.status_code,
                "refused": True,
                "retry_after": parse_retry_after(response.headers.get("Retry-After"), clock=self.clock),
                "message": f"robots.txt refuses automated access (HTTP {response.status_code})",
            }
        if 400 <= response.status_code < 500:
            return {"status": "allow_all", "code": response.status_code}
        raw = getattr(response, "content", None)
        if raw is None:
            raw = response.text.encode("utf-8", errors="replace")
        if isinstance(raw, str):
            raw = raw.encode("utf-8", errors="replace")
        raw = raw[:ROBOTS_MAX_BYTES]
        text = raw.decode("utf-8", errors="replace")
        text = _strip_bom(text)
        groups = _parse_robots(text)
        selected = _select_groups(groups)
        compiled_rules, crawl_delay = _compiled_rules(selected)
        return {
            "status": "ok",
            "code": response.status_code,
            "rules": compiled_rules,
            "crawl_delay": crawl_delay,
        }

    @staticmethod
    def _expires(cached: dict) -> float:
        if cached.get("next_fetch_at") is not None:
            return float(cached["next_fetch_at"])
        ttl = ROBOTS_UNAVAILABLE_CACHE_SECONDS if cached["status"] == "unavailable" else ROBOTS_MAX_AGE_SECONDS
        return float(cached.get("fetched_at", 0)) + ttl

    def _load_robots(self, url: str) -> dict:
        entry = self._entry(self._host(url))
        now = self.clock()
        scheme = urlsplit(url).scheme
        key = "robots" if scheme == "https" else "http_robots"
        cached = entry.get(key)
        if cached and now < self._expires(cached):
            return cached
        if not cached:
            # State from before rules were kept per scheme: a refusal or pause still counts for both
            # schemes. Any other old answer is asked for again once, not trusted for the wrong scheme.
            legacy = entry.get("legacy_robots", [])
            for old in legacy:
                if old.get("status") == "unavailable" and now < self._expires(old):
                    return old
            cached = max(legacy, key=lambda item: item.get("refusal_level", 0), default=None)
        fresh = self._fetch_robots(url)
        fresh["fetched_at"] = now
        if fresh.get("status") == "unavailable":
            repeated = cached if cached and cached.get("status") == "unavailable" else None
            level = int(repeated.get("refusal_level", 0)) + 1 if repeated else 1
            if fresh.get("refused"):
                pause = min(
                    ROBOTS_UNAVAILABLE_CACHE_SECONDS * (2 ** (level - 1)),
                    ROBOTS_REFUSAL_CAP_SECONDS,
                )
            elif fresh.get("code") == 429 or (fresh.get("code") or 0) >= 500:
                pause = min(
                    ROBOTS_UNAVAILABLE_CACHE_SECONDS * (2 ** (level - 1)),
                    ROBOTS_UNAVAILABLE_CAP_SECONDS,
                )
            else:
                pause = None
            if pause is not None:
                retry = self._finite_non_negative(fresh.get("retry_after")) or 0.0
                pause = min(max(retry, pause), BACKOFF_MAX_SECONDS)
                fresh["refusal_level"] = level
                fresh["next_fetch_at"] = now + pause
        fresh["scheme"] = scheme
        entry[key] = fresh
        if "robots" in entry and "http_robots" in entry:
            entry.pop("legacy_robots", None)
        return fresh

    def robots_info(self, url: str) -> dict:
        return self._load_robots(url)

    def allowed(self, url: str, watch: dict | None = None) -> tuple[bool, str]:
        """(may fetch, reason). A watch with i_have_permission skips robots.txt entirely."""
        permission = (watch or {}).get("i_have_permission")
        if permission:
            return True, f"i_have_permission: {permission}"
        host = self._host(url)
        cached = self._load_robots(url)
        if cached["status"] == "allow_all":
            return True, f"robots.txt from {host} returned HTTP {cached.get('code')}: everything allowed"
        if cached["status"] == "unavailable":
            code = cached.get("code") or "network error"
            if cached.get("refused"):
                return False, f"robots.txt from {host} answered HTTP {code}: the site refuses automated access"
            return False, f"robots.txt from {host} unavailable ({code}): staying away for now"
        compiled_rules = cached.get("rules")
        if compiled_rules is None:
            # Back-compat for old state format with raw text.
            is_allowed, reason, _delay = _match_robots(cached.get("text", ""), url)
            return is_allowed, reason
        is_allowed, reason, _ = _match_compiled_rules(compiled_rules, url)
        return is_allowed, reason

    def crawl_delay(self, url: str) -> float | None:
        cached = self._load_robots(url)
        if cached["status"] != "ok":
            return None
        if "crawl_delay" in cached:
            return cached.get("crawl_delay")
        _allowed, _reason, delay = _match_robots(cached.get("text", ""), url)
        return delay

    def _cached_crawl_delay(self, url: str) -> float | None:
        # Pacing must not trigger a fresh robots.txt request (that would be traffic
        # during a back-off), so it only uses what is already cached.
        entry = self._entry(self._host(url))
        answers = [entry[key] for key in ("robots", "http_robots") if key in entry]
        delays = []
        for cached in answers or entry.get("legacy_robots", []):
            if cached.get("status") == "ok":
                delay = cached.get("crawl_delay")
                if "crawl_delay" not in cached:
                    _, _, delay = _match_robots(cached.get("text", ""), url)
                if delay is not None:
                    delays.append(delay)
        return max(delays, default=None)

    # ------------------------------------------------------------ pacing / back-off

    @staticmethod
    def _is_permission_watch(watch: dict | None) -> bool:
        return bool((watch or {}).get("i_have_permission"))

    def _now(self, at: float | None) -> float:
        return self.clock() if at is None else float(at)

    @staticmethod
    def _finite_non_negative(value) -> float | None:
        try:
            num = float(value)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(num) or num < 0:
            return None
        return num

    def _gap(self, url: str, watch: dict | None) -> float:
        if self._is_permission_watch(watch):
            return PERMISSION_GAP_SECONDS
        crawl = self._cached_crawl_delay(url)
        return max(HOST_GAP_SECONDS, crawl or 0.0)

    def _pacing_time(self, host: str, entry: dict, key: str, default: float) -> float:
        """Read a numeric pacing field; a hand-edited wrong type resets the host entry once."""
        if key not in entry:
            return default
        value = entry[key]
        try:
            num = float(value)
        except (TypeError, ValueError):
            num = None
        if num is None or not math.isfinite(num):
            print(
                f"warning: resetting host entry {host!r}: invalid {key} {value!r}",
                file=sys.stderr,
            )
            for pacing_key in ("last_fetch", "last_permission_fetch", "backoff_until", "backoff_level"):
                entry.pop(pacing_key, None)
            return default
        return num

    def _last_fetch_for(self, host: str, entry: dict, watch: dict | None) -> float:
        key = "last_permission_fetch" if self._is_permission_watch(watch) else "last_fetch"
        return self._pacing_time(host, entry, key, float("-inf"))

    def _record_fetch_time(self, entry: dict, watch: dict | None, at: float) -> None:
        if self._is_permission_watch(watch):
            entry["last_permission_fetch"] = at
        else:
            entry["last_fetch"] = at
            # A normal fetch also counts as host activity for permission watches.
            entry["last_permission_fetch"] = at

    def backoff(self, url: str) -> tuple[bool, float]:
        host = self._host(url)
        until = self._pacing_time(host, self._entry(host), "backoff_until", 0.0)
        return until > self.clock(), until

    def due(self, url: str, watch: dict | None = None) -> tuple[bool, str]:
        blocked, until = self.backoff(url)
        if blocked:
            return False, f"waiting (back-off until {int(until)})"
        host = self._host(url)
        entry = self._entry(host)
        last = self._last_fetch_for(host, entry, watch)
        # A loop round can start a few ms early (timer jitter); without this the check would wait a whole extra round.
        if self.clock() - last < self._gap(url, watch) - GAP_TOLERANCE_SECONDS:
            return False, "waiting (site pacing)"
        return True, "due"

    def wait_seconds(self, url: str, watch: dict | None = None) -> int:
        """How many seconds until this URL is due again (at least 1)."""
        blocked, until = self.backoff(url)
        if blocked:
            return max(1, int(math.ceil(until - self.clock())))
        host = self._host(url)
        entry = self._entry(host)
        last = self._last_fetch_for(host, entry, watch)
        remaining = self._gap(url, watch) - (self.clock() - last)
        return max(1, int(math.ceil(remaining)))

    def record_attempt(self, url: str, watch: dict | None = None, at: float | None = None) -> None:
        entry = self._entry(self._host(url))
        self._record_fetch_time(entry, watch, self._now(at))

    def record_success(self, url: str, watch: dict | None = None, at: float | None = None) -> None:
        entry = self._entry(self._host(url))
        self._record_fetch_time(entry, watch, self._now(at))
        entry.pop("backoff_until", None)
        entry.pop("backoff_level", None)

    def record_block(
        self, url: str, retry_after: float | None = None, watch: dict | None = None, at: float | None = None
    ) -> float:
        """Pause the host. Honours Retry-After in full (up to 7 days); our own back-off caps at 6 h."""
        entry = self._entry(self._host(url))
        now = self._now(at)
        self._record_fetch_time(entry, watch, now)
        level = int(entry.get("backoff_level", 0)) + 1
        entry["backoff_level"] = level
        retry = self._finite_non_negative(retry_after)
        base = BACKOFF_BASE_SECONDS
        our_pause = min(base * (2 ** (level - 1)), BACKOFF_CAP_SECONDS)
        pause = max(retry or 0.0, our_pause)
        pause = min(pause, BACKOFF_MAX_SECONDS)
        if not math.isfinite(pause) or pause < 0:
            pause = our_pause
        entry["backoff_until"] = now + pause
        return pause
