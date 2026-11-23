"""Tests for the politewatch Claude Code skill files."""

from __future__ import annotations

import re
import tempfile
from pathlib import Path

import pytest

from politewatch.cli import build_parser
from politewatch.config import ALLOWED_KEYS, ConfigError, load_watches


SKILL_DIR = Path(__file__).resolve().parents[1] / "skill" / "politewatch"
SKILL_MD = SKILL_DIR / "SKILL.md"
REFERENCE_MD = SKILL_DIR / "reference.md"
SKILL_README = Path(__file__).resolve().parents[1] / "skill" / "README.md"

# All skill files that may contain yaml fenced blocks.
SKILL_FILES = [SKILL_MD, REFERENCE_MD, SKILL_README]


def _strip_front_matter(text: str) -> tuple[str, dict | None]:
    """Return (body, front_matter_or_None)."""
    if not text.startswith("---\n"):
        return text, None
    end = text.find("\n---\n", 4)
    if end == -1:
        return text, None
    body = text[end + 5 :]
    try:
        import yaml
    except ImportError:
        return body, None
    try:
        fm = yaml.safe_load(text[4:end])
    except Exception:
        return body, None
    return body, fm


def _yaml_blocks(path: Path) -> list[str]:
    """Return every fenced yaml block's inner text."""
    text = path.read_text(encoding="utf-8")
    return re.findall(r"```yaml\s*\n(.*?)```", text, flags=re.DOTALL)


def _command_mentions(text: str) -> list[str]:
    """Return subcommand tokens mentioned as `politewatch <command>` anywhere.

    This catches both inline backtick mentions (``politewatch run``) and
    code-block mentions (``politewatch run --only ...``). We only keep tokens
    that look like subcommands or top-level flags; watch keys, flag values and
    prose words are not reported.
    """
    # Strip YAML front matter so the description is not scanned.
    body = text
    if text.startswith("---\n"):
        end = text.find("\n---\n", 4)
        if end != -1:
            body = text[end + 5 :]

    # inline backtick: `politewatch run` / `politewatch test-notify`
    inline = re.findall(r"`politewatch\s+([a-z][a-z0-9_-]*)`", text)

    # code-block / prose mentions: politewatch <cmd> [--flag|<arg>|...]
    # We require the token to be followed by whitespace and then --, <, or end-of-line
    # so that prose like "politewatch is" / "politewatch sends" is not captured.
    block_pat = re.compile(r"politewatch\s+([a-z][a-z0-9_-]*)\s+(?:--|<|$)")
    block = block_pat.findall(body)

    seen: list[str] = []
    for token in inline + block:
        if token not in seen:
            seen.append(token)
    return seen


def _watch_key_mentions(text: str) -> list[str]:
    """Return backtick-quoted words that look like watch keys.

    The brief asks that every watch key named in reference.md is an allowed key and
    that every allowed key is named there. The reference uses backticks around key
    names in prose, so we match ``key`` tokens. We do not treat YAML table cells or
    literal values (true / false / None / numbers) as key mentions because those are
    not watch keys.
    """
    keys: list[str] = []
    for m in re.finditer(r"`([a-z][a-z0-9_]*)`", text):
        if m.group(1) in ALLOWED_KEYS:
            keys.append(m.group(1))
    return keys


class TestFrontMatter:
    def test_name_is_politewatch(self):
        text = SKILL_MD.read_text(encoding="utf-8")
        _, fm = _strip_front_matter(text)
        assert fm is not None, "SKILL.md must start with YAML front matter"
        assert isinstance(fm, dict), "front matter must parse to a mapping"
        assert fm.get("name") == "politewatch", fm

    def test_description_under_1024_chars(self):
        text = SKILL_MD.read_text(encoding="utf-8")
        _, fm = _strip_front_matter(text)
        assert fm is not None
        desc = fm.get("description")
        assert isinstance(desc, str), "description must be a string"
        assert len(desc) < 1024, f"description is {len(desc)} chars"


class TestCommands:
    def _all_mentioned_commands(self):
        seen: list[str] = []
        for path in SKILL_FILES:
            if not path.is_file():
                continue
            for token in _command_mentions(path.read_text(encoding="utf-8")):
                if token not in seen:
                    seen.append(token)
        return seen

    @pytest.fixture(scope="class")
    def _parser_commands(self):
        parser = build_parser()
        cmds: set[str] = set()
        for action in parser._actions:
            if action.dest in ("help", "command"):
                continue
            cmds.add(action.dest)
        subparsers = None
        for action in parser._actions:
            if getattr(action, "choices", None):
                subparsers = action
                break
        if subparsers is not None and getattr(subparsers, "choices", None):
            cmds |= set(subparsers.choices.keys())
        return cmds

    def test_mentioned_commands_are_real_subcommands(self, _parser_commands):
        for cmd in self._all_mentioned_commands():
            assert cmd in _parser_commands, f"politewatch {cmd} is mentioned but not a real subcommand"


class TestWatchKeys:
    def test_reference_keys_are_allowed(self):
        text = REFERENCE_MD.read_text(encoding="utf-8")
        for key in _watch_key_mentions(text):
            assert key in ALLOWED_KEYS, f"{key!r} named in reference.md is not an allowed watch key"

    def test_all_allowed_keys_are_named_in_reference(self):
        text = REFERENCE_MD.read_text(encoding="utf-8")
        named = set(_watch_key_mentions(text))
        missing = sorted(ALLOWED_KEYS - named)
        assert not missing, f"allowed keys not named in reference.md: {missing}"


class TestYamlBlocks:
    def _write_load(self, block: str) -> list[dict]:
        with tempfile.NamedTemporaryFile(
            suffix=".yml", mode="w", encoding="utf-8", delete=False
        ) as fh:
            fh.write(block.strip())
            path = fh.name
        try:
            return load_watches(Path(path))
        finally:
            try:
                Path(path).unlink()
            except FileNotFoundError:
                pass

    def test_yaml_blocks_with_watches_load(self):
        for path in SKILL_FILES:
            for block in _yaml_blocks(path):
                stripped = block.strip()
                if not stripped.startswith("watches:"):
                    continue
                try:
                    watch_list = self._write_load(block)
                except Exception as exc:
                    pytest.fail(f"yaml block in {path} did not load: {exc}")
                assert isinstance(watch_list, list), "load_watches should return a list"

    def test_skill_md_under_150_lines(self):
        lines = SKILL_MD.read_text(encoding="utf-8").splitlines()
        assert len(lines) < 150, f"SKILL.md is {len(lines)} lines"


class TestSkillRules:
    def test_skill_contains_state_file_rule(self):
        text = SKILL_MD.read_text(encoding="utf-8")
        assert (
            "never delete, move or swap the state file, and never pass a fresh `--state`"
            in text.lower()
        ), "SKILL.md must contain the state-file rule"

    def test_skill_contains_do_not_set_up_watch_terms_rule(self):
        text = SKILL_MD.read_text(encoding="utf-8")
        assert re.search(
            r"do\s+\*{0,2}not\*{0,2}\s+set up the watch", text, re.IGNORECASE
        ), "SKILL.md must contain the 'do not set up the watch' terms rule"

    def test_reference_does_not_contain_without_saving_anything(self):
        text = REFERENCE_MD.read_text(encoding="utf-8")
        assert (
            "without saving anything" not in text
        ), "reference.md must not contain 'without saving anything'"

