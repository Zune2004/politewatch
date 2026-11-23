"""Send alerts through ntfy and/or Telegram. Secrets are never printed."""

from __future__ import annotations

import os
from pathlib import Path

import requests

DEFAULT_NTFY_SERVER = "https://ntfy.sh"
NTFY_MAX_CHARS = 3800
TELEGRAM_MAX_CHARS = 4000


def load_dotenv(path: Path, env: dict | None = None) -> None:
    """Read NAME=value lines for local runs. Real environment variables win."""
    target = os.environ if env is None else env
    path = Path(path)
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        name, sep, value = line.strip().partition("=")
        if sep and not name.startswith("#"):
            target.setdefault(name.strip(), value.strip().strip('"').strip("'"))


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
            "message": message[:NTFY_MAX_CHARS],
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
        text = f"{title}\n\n{message}" + (f"\n\n{url}" if url else "")
        try:
            requests.post(
                f"https://api.telegram.org/bot{bot}/sendMessage",
                json={"chat_id": chat, "text": text[:TELEGRAM_MAX_CHARS], "disable_web_page_preview": True},
                timeout=20,
            ).raise_for_status()
            sent.append("telegram")
        except requests.RequestException as exc:
            # The exception text would include the bot token in the URL; keep it out of logs.
            errors.append(f"telegram: {type(exc).__name__} {getattr(exc.response, 'status_code', '')}".strip())

    if not sent:
        if not errors:
            raise RuntimeError(
                "No notification channel configured: set NTFY_TOPIC and/or "
                "TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID"
            )
        raise RuntimeError("; ".join(errors))
    for error in errors:
        print(f"  warning: {error}")
    return sent
