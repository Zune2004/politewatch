"""Read and validate the watches YAML file."""

from __future__ import annotations

import codecs
import re
from pathlib import Path
from urllib.parse import urlsplit

import soupsieve

import yaml

ALLOWED_KEYS = {
    "name",
    "url",
    "selector",
    "browser",
    "alert_when_appears",
    "alert_when_gone",
    "ignore",
    "new_links",
    "every",
    "priority",
    "i_have_permission",
}
REGEX_KEYS = ("alert_when_appears", "alert_when_gone", "new_links")
DEFAULT_EVERY = 300
MIN_EVERY = 300
MIN_EVERY_WITH_PERMISSION = 30


class ConfigError(Exception):
    """The watches file is missing or does not follow the schema."""


def read_text_file(path: Path, errors: str = "strict") -> str:
    raw = path.read_bytes()
    encoding = "utf-16" if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)) else "utf-8-sig"
    return raw.decode(encoding, errors=errors)


def validate_url(url, label: str = "URL") -> None:
    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
        raise ConfigError(f"{label} must start with http:// or https://: {url!r}")
    try:
        parts = urlsplit(url)
        host = parts.hostname if parts.port != 0 else None
    except ValueError:
        host = None
    if not host or not host.strip(".") or re.search(r"[\s\x00-\x1f\x7f-\x9f]", url):
        raise ConfigError(f"{label} must have a usable host and no spaces or control characters: {url!r}")


def validate_selector(selector, label: str = "'selector'") -> None:
    if selector is None:
        return
    if not isinstance(selector, str):
        raise ConfigError(f"{label} must be a CSS selector string")
    try:
        soupsieve.compile(selector)
    except (soupsieve.SelectorSyntaxError, NotImplementedError) as exc:
        raise ConfigError(f"bad selector for {label}: {exc}") from exc


def load_watches(path: Path) -> list[dict]:
    path = Path(path)
    try:
        text = read_text_file(path)
    except FileNotFoundError as exc:
        raise ConfigError(f"watches file not found: {path}") from exc
    except UnicodeDecodeError as exc:
        raise ConfigError(f"could not decode {path}; save the file as UTF-8") from exc
    except OSError as exc:
        raise ConfigError(f"could not read {path}: {exc}") from exc
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"could not read {path}: {exc}") from exc
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: the top level must be a mapping with a 'watches' list")
    for key in sorted(set(data) - {"watches"}, key=str):
        raise ConfigError(f"unknown top-level key {key!r}")
    watches = data.get("watches")
    if watches is None:
        watches = []
    if not isinstance(watches, list):
        raise ConfigError("'watches' must be a list")
    seen: set[str] = set()
    return [_validate(raw, index, seen) for index, raw in enumerate(watches)]


def _validate(raw, index: int, seen: set[str]) -> dict:
    if not isinstance(raw, dict):
        raise ConfigError(f"watch #{index} must be a mapping")
    name = raw.get("name")
    label = name if isinstance(name, str) and name.strip() else f"#{index}"
    for key in sorted(set(raw) - ALLOWED_KEYS, key=str):
        raise ConfigError(f"unknown key {key!r} in watch {label!r}")
    if not isinstance(name, str) or not name.strip():
        raise ConfigError(f"watch {label!r} needs a non-empty 'name'")
    if name in seen:
        raise ConfigError(f"duplicate watch name {name!r}")
    seen.add(name)

    url = raw.get("url")
    validate_url(url, f"'url' in watch {name!r}")
    validate_selector(raw.get("selector"), f"'selector' in watch {name!r}")

    browser = raw.get("browser", False)
    if not isinstance(browser, bool):
        raise ConfigError(f"'browser' in watch {name!r} must be true or false")

    ignore = raw.get("ignore", [])
    if not isinstance(ignore, list) or not all(isinstance(item, str) for item in ignore):
        raise ConfigError(f"'ignore' in watch {name!r} must be a list of strings")
    for item in ignore:
        try:
            re.compile(item)
        except (re.error, OverflowError) as exc:
            raise ConfigError(f"bad regex for 'ignore' in watch {name!r}: {exc}") from exc

    for key in REGEX_KEYS:
        pattern = raw.get(key)
        if pattern is None:
            continue
        if not isinstance(pattern, str):
            raise ConfigError(f"'{key}' in watch {name!r} must be a regex string")
        try:
            re.compile(pattern)
        except (re.error, OverflowError) as exc:
            raise ConfigError(f"bad regex for '{key}' in watch {name!r}: {exc}") from exc

    if raw.get("new_links") is not None and (raw.get("alert_when_appears") or raw.get("alert_when_gone")):
        raise ConfigError(
            f"watch {name!r} cannot combine 'new_links' with 'alert_when_appears' or 'alert_when_gone'; use two watches"
        )

    priority = raw.get("priority", 4)
    if isinstance(priority, bool) or not isinstance(priority, int) or not 1 <= priority <= 5:
        raise ConfigError(f"'priority' in watch {name!r} must be a whole number from 1 to 5")

    permission = raw.get("i_have_permission")
    if permission is not None and (not isinstance(permission, str) or not permission.strip()):
        raise ConfigError(
            f"'i_have_permission' in watch {name!r} must be a non-empty string "
            "saying who allowed it and when"
        )

    every = raw.get("every", DEFAULT_EVERY)
    if isinstance(every, bool) or not isinstance(every, int):
        raise ConfigError(f"'every' in watch {name!r} must be a whole number of seconds")
    minimum = MIN_EVERY_WITH_PERMISSION if permission else MIN_EVERY
    if every < minimum:
        extra = " (i_have_permission)" if permission else ""
        raise ConfigError(f"'every' in watch {name!r} must be at least {minimum} seconds{extra}")

    watch = dict(raw)
    watch.update(
        name=name,
        url=url,
        browser=browser,
        ignore=list(ignore),
        priority=priority,
        every=every,
    )
    return watch
