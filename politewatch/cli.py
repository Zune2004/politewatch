"""Command line: run, check-url, test-notify and --version."""

from __future__ import annotations

import argparse
import copy
import hashlib
import math
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from . import __version__
from .config import ConfigError, load_watches
from .detect import (
    DetectError,
    apply_ignores,
    evaluate,
    extract_text,
    format_new_links,
    new_links,
)
from .fetch import FetchError, PacedError, RobotsDisallowedError, fetch_page
from .notify import load_dotenv, notify
from .rules import BLOCK_STATUSES, Rules
from .state import (
    FAIL_ALERT_AFTER,
    clear_refused,
    load_state,
    note_failure,
    note_refused,
    note_success,
    save_state,
)

DEFAULT_WATCHES = Path("watches.yml")
DEFAULT_STATE = Path("state/state.json")
MIN_LOOP_SECONDS = 30
MAX_STORED_CHARS = 50_000


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="politewatch", description="Watch web pages and alert on changes, politely."
    )
    parser.add_argument("--version", action="store_true", help="print the version and exit")
    commands = parser.add_subparsers(dest="command")

    run = commands.add_parser("run", help="check every watch once (loop with --every)")
    run.add_argument("--watches", type=Path, default=DEFAULT_WATCHES)
    run.add_argument("--state", type=Path, default=DEFAULT_STATE)
    run.add_argument("--only", help="check only the watch with this name")
    run.add_argument(
        "--dry-run",
        action="store_true",
        help="print alerts; send nothing and keep no page text (pacing is saved)",
    )
    run.add_argument("--every", type=int, metavar="SECONDS", help="keep running every SECONDS")
    run.add_argument("--log", type=Path, help="append output to this file")

    check_help = "show one URL (saves only pacing and a 10-minute page cache)"
    check = commands.add_parser("check-url", help=check_help, description=check_help)
    check.add_argument("url")
    check.add_argument("--selector", help="CSS selector for the part to read")
    check.add_argument("--browser", action="store_true", help="render with Playwright")
    check.add_argument("--state", type=Path, default=DEFAULT_STATE)

    commands.add_parser("test-notify", help="send one test notification")

    install = commands.add_parser(
        "install-skill", help="install the politewatch skill for AI coding agents"
    )
    install.add_argument(
        "--project", action="store_true", help="install to project folders (./.claude and ./.agents)"
    )
    install.add_argument(
        "--dry-run", action="store_true", help="print paths and write nothing"
    )
    install.add_argument(
        "--force", action="store_true", help="overwrite existing different skill files"
    )
    return parser


def _reconfigure_output() -> None:
    """Windows consoles and pipes are often cp1252; pages contain ▼, ₹, emoji and CJK."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            is_tty = stream.isatty()
        except (AttributeError, OSError, ValueError):
            is_tty = False
        try:
            if is_tty:
                reconfigure(errors="replace")
            else:
                reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError, AttributeError):
            pass


def main(argv: list[str] | None = None, clock=time.time) -> int:
    _reconfigure_output()
    parser = build_parser()
    args = parser.parse_args(argv)
    if getattr(args, "version", False) and not args.command:
        print(__version__)
        return 0
    if args.command is None:
        parser.print_help()
        return 0
    load_dotenv(Path(".env"))
    if args.command == "test-notify":
        return test_notify()
    if args.command == "install-skill":
        from .skills import install_skill

        return install_skill(
            project=args.project,
            dry_run=args.dry_run,
            force=args.force,
        )
    if args.command == "check-url":
        return check_url(args, clock=clock)
    try:
        return run(args, clock=clock)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2


def iso_now(clock) -> str:
    return datetime.fromtimestamp(clock(), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------- run


def run(args, clock=time.time) -> int:
    if args.every is not None and args.every < MIN_LOOP_SECONDS:
        raise ConfigError(f"--every must be at least {MIN_LOOP_SECONDS} seconds")
    if args.log:
        args.log.parent.mkdir(parents=True, exist_ok=True)
        sys.stdout = sys.stderr = open(args.log, "a", encoding="utf-8", buffering=1)
    if args.every is None:
        return run_round(args, clock)
    while True:
        started = clock()
        run_round(args, clock)
        time.sleep(max(0.0, args.every - (clock() - started)))


def _watch_sort_key(item: tuple[int, dict], pages: dict):
    idx, watch = item
    entry = pages.get(watch["name"], {})
    last_check = entry.get("last_check")
    try:
        check_time = float("-inf") if last_check is None else float(last_check)
    except (TypeError, ValueError):
        name = watch["name"]
        print(
            f"warning: resetting page entry {name!r}: invalid last_check {last_check!r}",
            file=sys.stderr,
        )
        pages.pop(watch["name"], None)
        check_time = float("-inf")
    return (check_time, idx)


def _save_state_for_round(args, state, initial_state):
    if args.dry_run:
        dry_state = dict(initial_state)
        dry_state["hosts"] = state.get("hosts", {})
        save_state(args.state, dry_state)
    else:
        save_state(args.state, state)


def run_round(args, clock) -> int:
    round_start = clock()
    watches = load_watches(args.watches)
    initial_state = load_state(args.state)
    state = copy.deepcopy(initial_state)
    pages = state.setdefault("pages", {})
    rules = Rules(state, clock=clock)
    names = {watch["name"] for watch in watches}
    if args.only and args.only not in names:
        raise ConfigError(f"no watch named {args.only!r}")

    indexed_watches = list(enumerate(watches))
    indexed_watches.sort(key=lambda item: _watch_sort_key(item, pages))

    failed = False
    for _idx, watch in indexed_watches:
        if args.only and watch["name"] != args.only:
            continue
        try:
            ok = check_watch(watch, pages, rules, args, clock, round_start)
        except Exception as exc:
            ok = False
            name = watch["name"]
            entry = pages.setdefault(name, {})
            if note_failure(entry, exc):
                _send(args, watch, f"Watch broken: {name}", f"{FAIL_ALERT_AFTER} checks in a row failed.\n{exc}", watch.get("url"))
            entry["last_check"] = clock()
            print(f"{name}: failed ({entry.get('failures', 1)}x): {exc}")
        failed = failed or not ok
        _save_state_for_round(args, state, initial_state)

    if not args.dry_run:
        for name in set(pages) - names:
            del pages[name]
    _save_state_for_round(args, state, initial_state)
    return 1 if failed else 0


def _send(args, watch, title: str, message: str, click: str | None) -> bool:
    priority = int(watch.get("priority", 4))
    if args.dry_run:
        print(f"[dry-run] would send: {title}")
        for line in message.splitlines():
            print(f"    {line}")
        return True
    try:
        channels = notify(title, message, click, priority)
        print(f"  sent via {', '.join(channels)}")
        return True
    except RuntimeError as exc:
        print(f"  ALERT NOT SENT: {exc}")
        return False


def check_watch(watch: dict, pages: dict, rules: Rules, args, clock, round_start=None) -> bool:
    """Check one watch. Returns False only when it could not be checked or alerted."""
    # The round's start time decides "is this watch due", so a slow earlier watch does
    # not push this one into the next round. Host pacing keeps using real request times.
    now = clock() if round_start is None else round_start
    name = watch["name"]
    url = watch["url"]
    entry = dict(pages.get(name, {}))
    last_check = entry.get("last_check")
    if last_check is not None:
        try:
            last_check = float(last_check)
        except (TypeError, ValueError):
            print(
                f"warning: resetting page entry {name!r}: invalid last_check {last_check!r}",
                file=sys.stderr,
            )
            entry = {}
            last_check = None
    interval = float(watch.get("every", 300))
    if last_check is not None and (now - last_check) < (interval - 1.0):
        print(f"{name}: waiting ({int(interval)}s watch interval)")
        return True

    paused, until = rules.backoff(url)
    if paused:
        remaining = max(1, int(math.ceil(until - clock())))
        print(f"{name}: waiting (back-off, try again in {remaining} s)")
        return True

    if not watch.get("i_have_permission"):
        robots = rules.robots_info(url)
        if robots.get("status") == "unavailable":
            if robots.get("refused"):
                err_msg = robots.get("message") or (
                    f"robots.txt refuses automated access (HTTP {robots.get('code')})"
                )
            else:
                err = robots.get("code") or robots.get("error")
                err_msg = f"robots.txt unavailable: {err}"
            print(f"{name}: waiting ({err_msg})")
            if note_failure(entry, err_msg):
                _send(args, watch, f"Watch broken: {name}", f"{FAIL_ALERT_AFTER} checks in a row failed.\n{err_msg}", url)
            entry["last_check"] = now
            pages[name] = entry
            return False

    allowed, reason = rules.allowed(url, watch)
    if not allowed:
        if note_refused(entry):
            _send(args, watch, f"Not allowed by robots.txt: {name}", reason, url)
        entry["last_check"] = now
        pages[name] = entry
        print(f"{name}: not allowed ({reason})")
        return True

    due, why = rules.due(url, watch)
    if not due:
        remaining = rules.wait_seconds(url, watch)
        print(f"{name}: waiting (site pacing, try again in {remaining} s)")
        return True

    request_start = clock()
    try:
        html, _status = fetch_page(watch, rules)
    except PacedError as exc:
        entry["last_check"] = now
        pages[name] = entry
        print(f"{name}: {exc}")
        return True
    except RobotsDisallowedError as exc:
        rules.record_attempt(url, watch=watch, at=request_start)
        if note_refused(entry):
            _send(args, watch, f"Not allowed by robots.txt: {name}", f"{exc.target_url}: {exc.reason}", exc.target_url)
        entry["last_check"] = now
        pages[name] = entry
        print(f"{name}: not allowed ({exc.reason})")
        return True
    except FetchError as exc:
        rules.record_attempt(url, watch=watch, at=request_start)
        if exc.status in BLOCK_STATUSES or exc.challenge:
            rules.record_block(url, retry_after=exc.retry_after, watch=watch, at=request_start)
        if note_failure(entry, exc):
            _send(args, watch, f"Watch broken: {name}", f"{FAIL_ALERT_AFTER} checks in a row failed.\n{exc}", url)
        entry["last_check"] = now
        pages[name] = entry
        print(f"{name}: failed ({entry['failures']}x): {exc}")
        return False

    clear_refused(entry)
    rules.record_success(url, watch=watch, at=request_start)
    entry["last_check"] = now

    try:
        text = extract_text(html, watch.get("selector"))
        text = apply_ignores(text, watch.get("ignore", []))
    except DetectError as exc:
        if note_failure(entry, exc):
            _send(args, watch, f"Watch broken: {name}", f"{FAIL_ALERT_AFTER} checks in a row failed.\n{exc}", url)
        pages[name] = entry
        print(f"{name}: failed ({entry['failures']}x): {exc}")
        return False

    if note_success(entry):
        _send(args, watch, f"Watch OK again: {name}", "Checks are succeeding again.", url)

    text = text[:MAX_STORED_CHARS]
    discovered = new_links(watch, html)
    seen = set(entry.get("links", []))

    if "text" not in entry:
        entry["text"] = text
        entry["links"] = sorted(seen | {link for _label, link in discovered})
        pages[name] = entry
        print(f"{name}: baseline saved ({len(text)} chars)")
        return True

    old = entry["text"]
    fresh = [(label, link) for label, link in discovered if link not in seen]
    message = format_new_links(fresh)
    # In new_links mode the matching links are the whole signal: text churn is ignored.
    if message is None and not watch.get("new_links") and old != text:
        message = evaluate(watch, old, text)

    if message is None:
        entry["text"] = text
        entry["links"] = sorted(seen | {link for _label, link in discovered})
        pages[name] = entry
        print(f"{name}: no change" if old == text else f"{name}: changed, but nothing to alert about")
        return True

    click = fresh[0][1] if fresh else url
    if not _send(args, watch, f"Changed: {name}", message, click):
        pages[name] = entry  # keep the old text so the alert is retried next round
        return False
    entry["text"] = text
    entry["links"] = sorted(seen | {link for _label, link in discovered})
    entry["changed"] = iso_now(clock)
    pages[name] = entry
    print(f"{name}: changed - alert sent")
    return True


# ---------------------------------------------------------------- other commands


def check_url(args, clock=time.time) -> int:
    if not re.match(r"^https?://", args.url or ""):
        print(
            f"error: URL must start with http:// or https://: {args.url}",
            file=sys.stderr,
        )
        return 2
    state = load_state(args.state)
    rules = Rules(state, clock=clock)
    watch = {"name": "check-url", "url": args.url, "selector": args.selector, "browser": args.browser}
    now = clock()

    allowed, reason = rules.allowed(args.url)
    print(f"robots.txt: {'allowed' if allowed else 'disallowed'} - {reason}")
    delay = rules.crawl_delay(args.url)
    print(f"crawl-delay: {delay if delay is not None else 'none'}")
    if not allowed:
        save_state(args.state, state)  # keep the robots.txt answer we just got
        print("not fetching: robots.txt disallows this page")
        return 0

    url_hash = hashlib.sha256(args.url.encode("utf-8")).hexdigest()
    cache_dir = args.state.parent / "check-url-cache"
    cache_file = cache_dir / url_hash

    cached_html = None
    cached_status = None
    if cache_file.exists():
        cache_meta = state.get("check_url_cache", {}).get(url_hash)
        fetched_at = cache_meta.get("fetched_at") if cache_meta else None
        if fetched_at is not None and now - fetched_at < 600:
            cached_html = cache_file.read_text(encoding="utf-8")
            cached_status = cache_meta.get("status", 200)
            age = int(now - fetched_at)
            print(f"(cached copy from {age} s ago, no new request)")

    if cached_html is not None:
        html = cached_html
        status = cached_status
    else:
        due, why = rules.due(args.url, watch)
        if not due:
            host = rules._host(args.url)
            last_fetch = float(rules._entry(host).get("last_fetch", float("-inf")))
            elapsed = int(now - last_fetch)
            gap = rules._gap(args.url, watch)
            paused, until = rules.backoff(args.url)
            if paused:
                remaining = max(1, int(math.ceil(until - now)))
            else:
                remaining = max(1, int(math.ceil(gap - (now - last_fetch))))
            print(f"waiting: this site was contacted {elapsed} s ago; try again in {remaining} s")
            return 0

        try:
            html, status = fetch_page(watch, rules)
        except RobotsDisallowedError as exc:
            rules.record_attempt(args.url, at=now)
            save_state(args.state, state)
            print(f"robots.txt: disallowed - {exc.reason}")
            print("not fetching: robots.txt disallows this page")
            return 0
        except FetchError as exc:
            rules.record_attempt(args.url, at=now)
            if exc.status in BLOCK_STATUSES or exc.challenge:
                rules.record_block(args.url, retry_after=exc.retry_after, at=now)
            save_state(args.state, state)
            print(f"HTTP status: {exc.status if exc.status is not None else 'network error'}")
            print(f"fetch failed: {exc}")
            return 1

        rules.record_success(args.url, at=now)
        cache_dir.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(html, encoding="utf-8")
        state.setdefault("check_url_cache", {})[url_hash] = {
            "fetched_at": now,
            "status": status,
        }
        save_state(args.state, state)

    print(f"HTTP status: {status if status is not None else 'unknown'}")
    try:
        text = extract_text(html, args.selector)
    except DetectError as exc:
        print(f"could not extract text: {exc}")
        return 1
    for line in text.splitlines()[:40]:
        print(line)
    return 0


def test_notify() -> int:
    try:
        channels = notify("politewatch", "Test notification - setup works.", None, 3)
    except RuntimeError as exc:
        print(f"test notification failed: {exc}")
        return 1
    print(f"Test sent via {', '.join(channels)}")
    return 0
