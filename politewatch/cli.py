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
from .config import ConfigError, load_watches, validate_selector, validate_url
from .detect import (
    DetectError,
    MAX_STORED_CHARS,
    apply_ignores,
    evaluate,
    extract_text,
    format_new_links,
    matches,
    new_links,
)
from .fetch import FetchError, PacedError, RobotsDisallowedError, RobotsUnavailableError, fetch_page
from .notify import load_dotenv, notify
from .rules import BLOCK_STATUSES, Rules, host_key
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
CHECK_CACHE_SECONDS = 600
VALIDATOR_MAX_AGE_SECONDS = 24 * 60 * 60
LEGACY_TEXT_LIMIT = 50_000
BASELINE_KEYS = ("url", "selector", "new_links", "browser")
VALIDATOR_KEYS = (
    "url",
    "selector",
    "ignore",
    "alert_when_appears",
    "alert_when_gone",
    "new_links",
    "browser",
)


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
    try:
        return _main(argv, clock)
    except KeyboardInterrupt:
        print("stopped")
        return 130


def _main(argv, clock) -> int:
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
    first_round = True
    while True:
        started = clock()
        try:
            run_round(args, clock)
        except Exception as exc:
            if first_round:
                raise
            prefix = "config error" if isinstance(exc, ConfigError) else "round failed"
            print(f"{prefix}: {exc}", file=sys.stderr)
        first_round = False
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
    names = {watch["name"] for watch in watches}
    if args.only is not None and args.only not in names:
        raise ConfigError(f"no watch named {args.only!r}")
    if not watches:
        print(f"no watches in {args.watches}: add one under `watches:` (example: README, Quick start)")
        return 0
    initial_state = load_state(args.state)
    state = copy.deepcopy(initial_state)
    pages = state.setdefault("pages", {})
    rules = Rules(state, clock=clock)

    indexed_watches = list(enumerate(watches))
    indexed_watches.sort(key=lambda item: _watch_sort_key(item, pages))
    shared_conditionals = _plan_conditionals(indexed_watches, pages, args, round_start)

    failed = False
    fetched = {}
    for _idx, watch in indexed_watches:
        if args.only is not None and watch["name"] != args.only:
            continue
        try:
            ok = check_watch(
                watch, pages, rules, args, clock, round_start, fetched, shared_conditionals
            )
        except Exception as exc:
            ok = False
            name = watch["name"]
            entry = pages.setdefault(name, {})
            _note_watch_failure(args, watch, entry, exc)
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


def _note_watch_failure(args, watch, entry, error) -> None:
    if note_failure(entry, error):
        title = f"Watch broken: {watch['name']}"
        message = f"{FAIL_ALERT_AFTER} checks in a row failed.\n{error}"
        if not _send(args, watch, title, message, watch["url"]):
            entry["failures"] = FAIL_ALERT_AFTER - 1


def _note_watch_refusal(args, watch, entry, reason, url) -> None:
    if note_refused(entry) and not _send(
        args, watch, f"Not allowed by robots.txt: {watch['name']}", reason, url
    ):
        clear_refused(entry)


def _record_fetch_error(rules, watch, exc, at) -> None:
    url = watch["url"]
    rules.record_attempt(url, watch=watch, at=at)
    if exc.status in BLOCK_STATUSES or exc.challenge or (
        exc.status is not None and exc.status >= 400 and exc.retry_after is not None
    ):
        rules.record_block(url, retry_after=exc.retry_after, watch=watch)
        if exc.url and host_key(exc.url) != host_key(url):
            rules.record_block(exc.url, retry_after=exc.retry_after)


def _print_baseline(watch, text, link_count, dry_run: bool = False) -> None:
    name = watch["name"]
    count = f"{len(text)} chars"
    if watch.get("new_links") is not None:
        count += f", {link_count} matching links"
    status = "baseline not saved (dry run)" if dry_run else "baseline saved"
    print(f"{name}: {status} ({count})")

    appears = watch.get("alert_when_appears")
    gone = watch.get("alert_when_gone")
    if not text:
        hint = "check the page or selector" if watch.get("browser") else "try browser: true"
        print(f"{name}: no text found; {hint}")
    elif appears and matches(appears, text):
        print(f"{name}: {appears!r} is already on the page; alerts only after it goes away and comes back")
    elif gone and not matches(gone, text):
        print(f"{name}: {gone!r} is not on the page; alerts only after it appears and goes away")


def _validator_settings(watch: dict) -> dict:
    settings = {key: watch.get(key) for key in VALIDATOR_KEYS}
    settings["browser"] = bool(settings.get("browser", False))
    settings["ignore"] = list(settings.get("ignore") or [])
    return settings


def _fetch_key(watch: dict) -> tuple:
    url = watch["url"]
    browser = bool(watch.get("browser"))
    return (url, browser, bool(watch.get("i_have_permission")), watch.get("selector") if browser else None)


def _conditional_for_watch(watch: dict, entry: dict, now: float) -> dict | None:
    if watch.get("browser"):
        return None
    if "text" not in entry or "settings" not in entry:
        return None
    if entry["settings"] != {key: watch.get(key) for key in BASELINE_KEYS}:
        return None
    if entry.get("validator_settings") != _validator_settings(watch):
        return None
    validator_url = entry.get("validator_url")
    etag = entry.get("etag")
    last_modified = entry.get("last_modified")
    validated_at = entry.get("validated_at")
    if not isinstance(validator_url, str) or not validator_url:
        return None
    if not (isinstance(etag, str) and etag) and not (isinstance(last_modified, str) and last_modified):
        return None
    try:
        age = now - float(validated_at)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(age) or age < 0 or age >= VALIDATOR_MAX_AGE_SECONDS:
        return None
    return {
        "url": validator_url,
        "etag": etag if isinstance(etag, str) and etag else None,
        "last_modified": last_modified if isinstance(last_modified, str) and last_modified else None,
    }


def _plan_conditionals(indexed_watches, pages: dict, args, round_start: float) -> dict[tuple, dict | None]:
    plan: dict[tuple, dict | None] = {}
    for _idx, watch in indexed_watches:
        if args.only is not None and watch["name"] != args.only:
            continue
        if watch.get("browser"):
            continue
        entry = pages.get(watch["name"], {})
        last_check = entry.get("last_check")
        if last_check is not None:
            try:
                if (round_start - float(last_check)) < (float(watch.get("every", 300)) - 1.0):
                    continue
            except (TypeError, ValueError):
                pass
        key = _fetch_key(watch)
        cond = _conditional_for_watch(watch, entry, round_start)
        if key not in plan:
            plan[key] = cond
        elif plan[key] != cond:
            plan[key] = None
    return plan


def _apply_validators(entry: dict, watch: dict, validators: dict | None, fetched_at: float) -> None:
    for key in ("etag", "last_modified", "validator_url", "validator_settings", "validated_at"):
        entry.pop(key, None)
    if watch.get("browser") or not validators:
        return
    etag = validators.get("etag")
    last_modified = validators.get("last_modified")
    if not etag and not last_modified:
        return
    if etag:
        entry["etag"] = etag
    if last_modified:
        entry["last_modified"] = last_modified
    entry["validator_url"] = validators["url"]
    entry["validator_settings"] = _validator_settings(watch)
    entry["validated_at"] = fetched_at


def _load_check_url_cache(watch: dict, rules: Rules, args, now: float):
    state_path = getattr(args, "state", None)
    if state_path is None:
        return None
    url = watch["url"]
    browser = bool(watch.get("browser"))
    url_hash = hashlib.sha256(url.encode("utf-8")).hexdigest()
    cache_key = f"browser-{url_hash}" if browser else url_hash
    cache_meta = (rules.state.get("check_url_cache") or {}).get(cache_key)
    if not isinstance(cache_meta, dict):
        return None
    if cache_meta.get("url", url) != url:
        return None
    if cache_meta.get("status") != 200:
        return None
    try:
        fetched_at = float(cache_meta["fetched_at"])
    except (KeyError, TypeError, ValueError):
        return None
    if (now - fetched_at) < 0 or (now - fetched_at) >= CHECK_CACHE_SECONDS:
        return None
    cache_file = Path(state_path).parent / "check-url-cache" / cache_key
    if not cache_file.exists():
        return None
    try:
        html = cache_file.read_text(encoding="utf-8")
    except OSError:
        return None
    final_url = cache_meta.get("final_url") or url
    validators = None
    if not browser and (cache_meta.get("etag") or cache_meta.get("last_modified")):
        validators = {
            "url": final_url,
            "etag": cache_meta.get("etag"),
            "last_modified": cache_meta.get("last_modified"),
        }
    return html, 200, final_url, validators, fetched_at


def check_watch(
    watch: dict,
    pages: dict,
    rules: Rules,
    args,
    clock,
    round_start=None,
    fetched=None,
    shared_conditionals=None,
) -> bool:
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
            _note_watch_failure(args, watch, entry, err_msg)
            entry["last_check"] = now
            pages[name] = entry
            return False

    allowed, reason = rules.allowed(url, watch)
    if not allowed:
        _note_watch_refusal(args, watch, entry, reason, url)
        entry["last_check"] = now
        pages[name] = entry
        print(f"{name}: not allowed ({reason})")
        return True

    is_new_watch = "text" not in entry
    key = _fetch_key(watch)
    cached = None
    if fetched is not None and key in fetched:
        html, status, final_url, validators, fetched_at, sent_conditional = fetched[key]
        watch["final_url"] = final_url
    else:
        if is_new_watch:
            cached = _load_check_url_cache(watch, rules, args, clock())
        if cached is not None:
            html, status, final_url, validators, fetched_at = cached
            watch["final_url"] = final_url
            sent_conditional = False
        else:
            due, why = rules.due(url, watch)
            if not due:
                remaining = rules.wait_seconds(url, watch)
                print(f"{name}: waiting (site pacing, try again in {remaining} s)")
                return True

            cond = (
                shared_conditionals.get(key)
                if shared_conditionals is not None
                else _conditional_for_watch(watch, entry, now)
            )
            if cond is not None:
                watch["_conditional"] = cond
            else:
                watch.pop("_conditional", None)
            sent_conditional = cond is not None

            request_start = clock()
            try:
                html, status = fetch_page(watch, rules)
            except PacedError as exc:
                print(f"{name}: {exc}")
                return True
            except RobotsDisallowedError as exc:
                rules.record_attempt(url, watch=watch, at=request_start)
                _note_watch_refusal(args, watch, entry, f"{exc.target_url}: {exc.reason}", exc.target_url)
                entry["last_check"] = now
                pages[name] = entry
                print(f"{name}: not allowed ({exc.reason})")
                return True
            except FetchError as exc:
                _record_fetch_error(rules, watch, exc, request_start)
                _note_watch_failure(args, watch, entry, exc)
                entry["last_check"] = now
                pages[name] = entry
                print(f"{name}: failed ({entry['failures']}x): {exc}")
                return False
            finally:
                watch.pop("_conditional", None)

            final_url = watch.get("final_url", url)
            validators = watch.pop("_validators", None)
            if status == 304 and (not sent_conditional or is_new_watch):
                exc = FetchError(304, "HTTP 304", url=final_url)
                _record_fetch_error(rules, watch, exc, request_start)
                _note_watch_failure(args, watch, entry, exc)
                entry["last_check"] = now
                pages[name] = entry
                print(f"{name}: failed ({entry['failures']}x): {exc}")
                return False

            if watch.pop("_host_blocked", False):
                rules.record_attempt(url, watch=watch, at=request_start)
            else:
                rules.record_success(url, watch=watch, at=request_start)
            fetched_at = request_start
            if fetched is not None:
                fetched[key] = (html, status, final_url, validators, fetched_at, sent_conditional)

    settings = {key: watch.get(key) for key in BASELINE_KEYS}
    legacy = "settings" not in entry
    edited = not legacy and entry["settings"] != settings

    if status == 304:
        if not sent_conditional or is_new_watch or edited:
            exc = FetchError(304, "HTTP 304", url=watch.get("final_url", url))
            _note_watch_failure(args, watch, entry, exc)
            entry["last_check"] = now
            pages[name] = entry
            print(f"{name}: failed ({entry['failures']}x): {exc}")
            return False
        clear_refused(entry)
        entry["last_check"] = now
        if note_success(entry):
            _send(args, watch, f"Watch OK again: {name}", "Checks are succeeding again.", url)
        pages[name] = entry
        print(f"{name}: no change (304)")
        return True

    clear_refused(entry)
    entry["last_check"] = now

    ignores = watch.get("ignore", [])
    try:
        raw_text = extract_text(html, watch.get("selector"))
        text = apply_ignores(raw_text, ignores)
    except DetectError as exc:
        _note_watch_failure(args, watch, entry, exc)
        pages[name] = entry
        print(f"{name}: failed ({entry['failures']}x): {exc}")
        return False

    if len(text) > MAX_STORED_CHARS:
        print(f"{name}: only the first {MAX_STORED_CHARS:,} characters are compared")
        text = text[:MAX_STORED_CHARS]
    discovered = new_links(watch, html)
    if edited:
        entry.pop("text", None)
        entry.pop("links", None)
        print(f"{name}: watch was edited")
    if note_success(entry) and not edited:
        _send(args, watch, f"Watch OK again: {name}", "Checks are succeeding again.", url)
    entry["settings"] = settings
    seen = set(entry.get("links", []))
    snapshot = dict(text=text, ignore=ignores, links=sorted(seen | {link for _label, link in discovered}))

    if "text" not in entry:
        entry.update(snapshot)
        _apply_validators(entry, watch, validators, fetched_at)
        pages[name] = entry
        _print_baseline(watch, text, len(discovered), dry_run=args.dry_run)
        return True

    old = entry["text"]
    compared_text = text
    previous_ignores = entry.get("ignore")
    if previous_ignores != ignores:
        old = apply_ignores(old, ignores)
        # Restoring previously ignored text cannot by itself be a page change.
        if previous_ignores is not None and old != text:
            if apply_ignores(raw_text, previous_ignores)[:MAX_STORED_CHARS] == entry["text"]:
                compared_text = old
    if legacy:
        truncated = len(entry["text"]) == LEGACY_TEXT_LIMIT
        if truncated:
            compared_text = text[:LEGACY_TEXT_LIMIT]
        # When both versions look like mojibake, keep the comparison sensitive to accents.
        damage = r"[\u00c2-\u00f4][\u0080-\u00bf]"
        if re.search(damage, old) and not re.search(damage, text):
            ascii_old = re.sub(r"[^!-~]", "", old)
            ascii_new = re.sub(r"[^!-~]", "", text)
            if ascii_new == ascii_old or (truncated and ascii_new.startswith(ascii_old)):
                compared_text = old
    fresh = [(label, link) for label, link in discovered if link not in seen]
    message = format_new_links(fresh)
    # In new_links mode the matching links are the whole signal: text churn is ignored.
    if message is None and watch.get("new_links") is None and old != compared_text:
        message = evaluate(watch, old, compared_text)

    if message is None:
        entry.update(snapshot)
        _apply_validators(entry, watch, validators, fetched_at)
        pages[name] = entry
        print(f"{name}: no change" if old == compared_text else f"{name}: changed, but nothing to alert about")
        return True

    click = fresh[0][1] if fresh else url
    if not _send(args, watch, f"Changed: {name}", message, click):
        pages[name] = entry  # keep the old text so the alert is retried next round
        return False
    entry.update(snapshot)
    _apply_validators(entry, watch, validators, fetched_at)
    entry["changed"] = iso_now(clock)
    pages[name] = entry
    if args.dry_run:
        print(f"{name}: changed (dry run, nothing sent)")
    else:
        print(f"{name}: changed - alert sent")
    return True


# ---------------------------------------------------------------- other commands


def _report_robots_denial(rules, url, reason) -> int:
    robots = rules.robots_info(url)
    if robots.get("status") == "unavailable" and not robots.get("refused"):
        detail = robots.get("code") or robots.get("error") or reason
        print(f"robots.txt: unavailable - {detail}")
        print("not fetching: robots.txt could not be read")
        return 1
    print(f"robots.txt: disallowed - {reason}")
    print("not fetching: robots.txt disallows this page")
    return 0


def _drop_expired_cache(cache_dir, entries, now) -> None:
    for key, metadata in list(entries.items()):
        if now - metadata["fetched_at"] >= CHECK_CACHE_SECONDS:
            if re.fullmatch(r"(?:browser-)?[0-9a-f]{64}", key):
                (cache_dir / key).unlink(missing_ok=True)
            del entries[key]


def check_url(args, clock=time.time) -> int:
    try:
        validate_url(args.url)
        validate_selector(args.selector, "--selector")
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    state = load_state(args.state)
    rules = Rules(state, clock=clock)
    watch = {"name": "check-url", "url": args.url, "selector": args.selector, "browser": args.browser}
    now = clock()

    allowed, reason = rules.allowed(args.url)
    if not allowed:
        rc = _report_robots_denial(rules, args.url, reason)
        save_state(args.state, state)
        return rc
    print(f"robots.txt: allowed - {reason}")
    delay = rules.crawl_delay(args.url)
    print(f"crawl-delay: {delay if delay is not None else 'none'}")

    url_hash = hashlib.sha256(args.url.encode("utf-8")).hexdigest()
    cache_key = f"browser-{url_hash}" if args.browser else url_hash
    cache_dir = args.state.parent / "check-url-cache"
    cache_file = cache_dir / cache_key
    entries = state.setdefault("check_url_cache", {})

    cached_html = None
    cached_status = None
    if cache_file.exists():
        cache_meta = entries.get(cache_key)
        fetched_at = cache_meta.get("fetched_at") if cache_meta else None
        if fetched_at is not None and now - fetched_at < CHECK_CACHE_SECONDS:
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
            last_fetch = rules._entry(host_key(args.url)).get("last_fetch")
            remaining = rules.wait_seconds(args.url, watch)
            if last_fetch is not None:
                elapsed = int(now - float(last_fetch))
                print(f"waiting: this site was contacted {elapsed} s ago; try again in {remaining} s")
            else:
                print(f"{why}; try again in {remaining} s")
            save_state(args.state, state)
            return 0

        try:
            html, status = fetch_page(watch, rules)
        except PacedError as exc:
            save_state(args.state, state)
            print(exc)
            return 0
        except (RobotsDisallowedError, RobotsUnavailableError) as exc:
            rules.record_attempt(args.url, at=now)
            rc = _report_robots_denial(rules, exc.url, str(exc))
            save_state(args.state, state)
            return rc
        except FetchError as exc:
            _record_fetch_error(rules, watch, exc, now)
            save_state(args.state, state)
            print(f"HTTP status: {exc.status if exc.status is not None else 'network error'}")
            print(f"fetch failed: {exc}")
            return 1

        rules.record_success(args.url, at=now)
        cache_dir.mkdir(parents=True, exist_ok=True)
        _drop_expired_cache(cache_dir, entries, now)
        cache_file.write_text(html, encoding="utf-8")
        validators = watch.pop("_validators", None)
        cache_meta = {
            "fetched_at": now,
            "status": status,
            "url": args.url,
            "final_url": watch.get("final_url", args.url),
        }
        if status == 200 and not args.browser and validators:
            if validators.get("etag"):
                cache_meta["etag"] = validators["etag"]
            if validators.get("last_modified"):
                cache_meta["last_modified"] = validators["last_modified"]
        entries[cache_key] = cache_meta
        save_state(args.state, state)

    print(f"HTTP status: {status if status is not None else 'unknown'}")
    try:
        text = extract_text(html, args.selector)
    except DetectError as exc:
        print(f"could not extract text: {exc}")
        return 1
    lines = text.splitlines()
    for line in lines[:40]:
        print(line)
    if len(lines) > 40:
        print(f"... ({len(lines) - 40} more lines)")
    if not lines:
        hint = "check the page or --selector" if args.browser else "try --browser"
        print(f"no text found; {hint}")
    return 0


def test_notify() -> int:
    try:
        channels = notify("politewatch", "Test notification - setup works.", None, 3)
    except RuntimeError as exc:
        print(f"test notification failed: {exc}")
        return 1
    print(f"Test sent via {', '.join(channels)}")
    return 0
