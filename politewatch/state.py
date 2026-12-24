"""Load and save JSON state atomically, and track failures per watch."""

from __future__ import annotations

import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

FAIL_ALERT_AFTER = 3


def load_state(path: Path) -> dict:
    path = Path(path)
    if not path.exists():
        return {}
    try:
        text = path.read_text(encoding="utf-8")
        data = json.loads(text)
        if not isinstance(data, dict):
            raise ValueError("state JSON is not an object")
        for key in ("pages", "hosts"):
            entries = data.get(key, {})
            if not isinstance(entries, dict):
                raise ValueError(f"state {key!r} is not an object")
            if any(not isinstance(entry, dict) for entry in entries.values()):
                raise ValueError(f"state {key!r} contains an entry that is not an object")
        return data
    except (json.JSONDecodeError, ValueError, UnicodeDecodeError) as exc:
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
        corrupt_name = f"{path.name}.corrupt-{timestamp}"
        corrupt_path = path.parent / corrupt_name
        try:
            os.replace(path, corrupt_path)
        except OSError:
            pass
        msg = f"warning: state file {path} is corrupt ({exc}); renamed to {corrupt_name}"
        print(msg, file=sys.stderr)
        return {}


def save_state(path: Path, state: dict) -> None:
    """Write to a temporary file in the same folder, then replace: never a half file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=str(path.parent), prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(state, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def note_failure(entry: dict, error) -> bool:
    """Count a failed check. Returns True exactly when the "Watch broken" alert is due."""
    failures = int(entry.get("failures", 0)) + 1
    entry["failures"] = min(failures, FAIL_ALERT_AFTER)
    entry["last_error"] = str(error)
    return failures == FAIL_ALERT_AFTER


def note_success(entry: dict) -> bool:
    """Clear the failure count. Returns True when a "Watch OK again" alert is due."""
    recovered = int(entry.get("failures", 0)) >= FAIL_ALERT_AFTER
    entry.pop("failures", None)
    entry.pop("last_error", None)
    return recovered


def note_refused(entry: dict) -> bool:
    """A robots.txt refusal alerts once and is remembered, so it does not repeat."""
    alert = not entry.get("refused")
    entry["refused"] = True
    return alert


def clear_refused(entry: dict) -> None:
    entry.pop("refused", None)
