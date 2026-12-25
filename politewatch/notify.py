"""Send alerts through ntfy, Telegram and webhooks. Secrets are never printed."""

from __future__ import annotations

import os
import re
from html import escape
from pathlib import Path
from urllib.parse import urlsplit

import requests

from .config import read_text_file

DEFAULT_NTFY_SERVER = "https://ntfy.sh"
MAX_MESSAGE_BYTES = 3800
TELEGRAM_MAX_BYTES = 4096


def load_dotenv(path: Path, env: dict | None = None) -> None:
    """Read NAME=value lines for local runs. Real environment variables win."""
    target = os.environ if env is None else env
    path = Path(path)
    if not path.exists():
        return
    for line in read_text_file(path, errors="replace").splitlines():
        name, sep, value = line.strip().removeprefix("export ").partition("=")
        name = name.strip()
        if not sep or not name or name.startswith("#"):
            continue
        quoted = value.strip()
        if quoted[:1] in ("'", '"') and quoted.count(quoted[0]) > 1:
            value = quoted[1:].partition(quoted[0])[0]
        else:
            value = re.split(r"\s+#", value, maxsplit=1)[0].strip()
        target.setdefault(name, value)


def _cut_message(message: str, limit: int = MAX_MESSAGE_BYTES) -> str:
    raw = message.encode("utf-8")
    if len(raw) <= limit:
        return message
    marker = "message cut"
    prefix = raw[:max(0, limit - len(marker) - 1)].decode("utf-8", errors="ignore")
    head, newline, _tail = prefix.rpartition("\n")
    # Cut at a line break, unless that would throw away most of one huge line.
    prefix = head if newline and len(head) > len(prefix) // 2 else prefix
    return f"{prefix.rstrip()}\n{marker}" if prefix else marker


def _truncate_bytes(text: str, limit: int) -> str:
    if limit <= 0:
        return ""
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text
    return raw[:limit].decode("utf-8", errors="ignore")


def _cut_title_bytes(title: str, limit: int) -> str:
    if limit <= 0:
        return ""
    if len(title.encode("utf-8")) <= limit:
        return title
    if limit <= 3:
        return _truncate_bytes(title, limit)
    return _truncate_bytes(title, limit - 3).rstrip() + "..."


def _fit_bytes(title: str, message: str, url: str | None, max_bytes: int) -> str:
    """Fit title + message + url within max_bytes: cut message first, then title, then drop URL."""
    marker = "message cut"
    suffix = f"\n\n{url}" if url else ""
    overhead = len((f"{title}\n\n" + suffix).encode("utf-8"))
    msg_budget = min(MAX_MESSAGE_BYTES, max_bytes - overhead)
    if len(message.encode("utf-8")) <= msg_budget:
        return f"{title}\n\n{message}{suffix}"
    if msg_budget >= len(marker):
        return f"{title}\n\n{_cut_message(message, msg_budget)}{suffix}"

    min_body = message if len(message.encode("utf-8")) < len(marker) else marker
    title_budget = max_bytes - len((f"\n\n{min_body}{suffix}").encode("utf-8"))
    min_title_bytes = min(len(title.encode("utf-8")), 4)
    if not url or title_budget >= min_title_bytes:
        cut_title = _cut_title_bytes(title, title_budget)
        result = f"{cut_title}\n\n{min_body}{suffix}"
        if len(result.encode("utf-8")) <= max_bytes:
            return result

    dropped_suffix = "\n\n(URL dropped: too long)" if url else ""
    overhead = len((f"{title}\n\n" + dropped_suffix).encode("utf-8"))
    msg_budget = min(MAX_MESSAGE_BYTES, max_bytes - overhead)
    if msg_budget >= len(marker) or len(message.encode("utf-8")) <= msg_budget:
        body = message if len(message.encode("utf-8")) <= msg_budget else _cut_message(message, msg_budget)
        result = f"{title}\n\n{body}{dropped_suffix}"
    else:
        title_budget = max_bytes - len((f"\n\n{min_body}{dropped_suffix}").encode("utf-8"))
        cut_title = _cut_title_bytes(title, title_budget)
        result = f"{cut_title}\n\n{min_body}{dropped_suffix}"
    return _truncate_bytes(result, max_bytes)


def _alert_text(title, message, url, *, max_bytes=None, max_chars=None, slack=False):
    if max_bytes is not None:
        return _fit_bytes(title, message, url, max_bytes)
    suffix = f"\n\n{url}" if url else ""
    limit = MAX_MESSAGE_BYTES
    if max_chars is not None:
        # Reserve room for the cut marker even when the title is huge.
        available = max_chars - len(suffix) - 2
        if available < len("message cut"):
            return (url or "")[:max_chars]
        title = title[:available - len("message cut")]
        limit = available - len(title)
    prefix = f"{title}\n\n"
    text = prefix + _cut_message(message, limit)
    return (escape(text, quote=False) if slack else text) + suffix


def _channel_error(channel, exc):
    # Exception text may contain the secret URL.
    status = getattr(getattr(exc, "response", None), "status_code", "")
    return f"{channel}: {type(exc).__name__} {status}".strip()


def notify(title: str, message: str, url: str | None = None, priority: int = 4) -> list[str]:
    """Send to every configured channel. Returns the channels that worked; raises if none did."""
    sent: list[str] = []
    errors: list[str] = []

    topic = os.environ.get("NTFY_TOPIC", "").strip()
    if topic:
        server = os.environ.get("NTFY_SERVER", DEFAULT_NTFY_SERVER).rstrip("/")
        payload = {
            "topic": topic,
            "title": title,
            "message": _cut_message(message),
            "priority": priority,
            "tags": ["bell"],
        }
        if url:
            payload["click"] = url
            payload["actions"] = [{"action": "view", "label": "Open page", "url": url}]
        headers = {}
        if os.environ.get("NTFY_TOKEN"):
            headers["Authorization"] = f"Bearer {os.environ['NTFY_TOKEN']}"
        try:
            requests.post(server, json=payload, headers=headers, timeout=20).raise_for_status()
            sent.append("ntfy")
        except requests.RequestException as exc:
            errors.append(f"ntfy: {exc}")

    bot = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if bot and chat:
        text = _alert_text(title, message, url, max_bytes=TELEGRAM_MAX_BYTES)
        try:
            requests.post(
                f"https://api.telegram.org/bot{bot}/sendMessage",
                json={"chat_id": chat, "text": text, "disable_web_page_preview": True},
                timeout=20,
            ).raise_for_status()
            sent.append("telegram")
        except requests.RequestException as exc:
            errors.append(_channel_error("telegram", exc))

    hook = os.environ.get("WEBHOOK_URL", "").strip()
    if hook:
        channel = "webhook"
        try:
            address = urlsplit(hook)
            host = address.hostname
            if host in ("discord.com", "discordapp.com"):
                channel = "discord"
                payload = {
                    "content": _alert_text(title, message, url, max_chars=2000),
                    "allowed_mentions": {"parse": []},
                }
            elif host == "hooks.slack.com":
                channel = "slack"
                payload = {"text": _alert_text(title, message, url, slack=True)}
            else:
                payload = {"title": title, "message": _cut_message(message), "url": url, "priority": priority}
            if address.scheme not in ("http", "https") or not host or address.port == 0:
                raise requests.exceptions.InvalidURL()
            requests.post(hook, json=payload, timeout=20).raise_for_status()
            sent.append(channel)
        except (requests.RequestException, ValueError) as exc:
            errors.append(_channel_error(channel, exc))

    if not sent:
        if not errors:
            raise RuntimeError(
                "No notification channel configured: set NTFY_TOPIC, "
                "TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID or WEBHOOK_URL"
            )
        raise RuntimeError("; ".join(errors))
    for error in errors:
        print(f"  warning: {error}")
    return sent
