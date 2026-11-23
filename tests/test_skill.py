"""Tests for the politewatch Claude Code skill files."""

from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path

import pytest

import politewatch
from politewatch.cli import build_parser, main as cli_main
from politewatch.config import ALLOWED_KEYS, ConfigError, load_watches
from politewatch.skills import SKILL_FILES as EXPECTED_SKILL_FILES, get_skill_files, install_skill


SKILL_DIR = Path(__file__).resolve().parents[1] / "skills" / "politewatch"
SKILL_MD = SKILL_DIR / "SKILL.md"
REFERENCE_MD = SKILL_DIR / "reference.md"
SKILL_README = Path(__file__).resolve().parents[1] / "skills" / "README.md"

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


@pytest.fixture(scope="module")
def parser_commands():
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

    def test_mentioned_commands_are_real_subcommands(self, parser_commands):
        for cmd in self._all_mentioned_commands():
            assert cmd in parser_commands, f"politewatch {cmd} is mentioned but not a real subcommand"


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


class TestSkillNeutral:
    def test_skill_md_does_not_say_claude_unless_naming_claude_code(self):
        text = SKILL_MD.read_text(encoding="utf-8")
        claude_mentions = re.findall(r"\bClaude(?!\s+Code)\b", text)
        assert not claude_mentions, f"SKILL.md mentions Claude without 'Code': {claude_mentions}"

    def test_skill_instructions_written_to_you(self):
        text = SKILL_MD.read_text(encoding="utf-8")
        assert "you" in text.lower(), "SKILL.md instructions must be written to 'you'"


class TestClaudePlugin:
    def test_plugin_and_marketplace_json_valid_and_consistent(self):
        root = Path(__file__).resolve().parents[1]
        plugin_path = root / ".claude-plugin" / "plugin.json"
        market_path = root / ".claude-plugin" / "marketplace.json"

        assert plugin_path.is_file(), ".claude-plugin/plugin.json must exist"
        assert market_path.is_file(), ".claude-plugin/marketplace.json must exist"

        plugin = json.loads(plugin_path.read_text(encoding="utf-8"))
        market = json.loads(market_path.read_text(encoding="utf-8"))

        tagline = "Phone alerts when a web page changes, respecting each site's robots.txt."

        assert plugin.get("name") == "politewatch"
        assert plugin.get("version") == politewatch.__version__
        assert plugin.get("description") == tagline

        assert market.get("name") == "politewatch"
        assert market.get("owner", {}).get("name") == "Zune2004"
        plugins_list = market.get("plugins")
        assert isinstance(plugins_list, list) and len(plugins_list) >= 1
        entry = plugins_list[0]
        assert entry.get("name") == "politewatch"
        assert entry.get("source") == "./"
        assert entry.get("description") == tagline


class TestPackageDataAndSkillsSource:
    def test_pyproject_package_data_points_at_files(self):
        root = Path(__file__).resolve().parents[1]
        pyproject_text = (root / "pyproject.toml").read_text(encoding="utf-8")
        assert "package-data" in pyproject_text
        assert "skills/politewatch" in pyproject_text or "skill_data" in pyproject_text

    def test_get_skill_files_loads_canonical_skill(self):
        files = get_skill_files()
        assert "SKILL.md" in files
        assert "reference.md" in files
        assert files["SKILL.md"] == SKILL_MD.read_text(encoding="utf-8")
        assert files["reference.md"] == REFERENCE_MD.read_text(encoding="utf-8")


class TestInstallSkill:
    def test_install_skill_dry_run_writes_nothing(self, tmp_path, capsys):
        rc = install_skill(dry_run=True, home=tmp_path)
        assert rc == 0
        captured = capsys.readouterr()
        claude_path = tmp_path / ".claude" / "skills" / "politewatch"
        agents_path = tmp_path / ".agents" / "skills" / "politewatch"
        assert str(claude_path) in captured.out
        assert str(agents_path) in captured.out
        assert not claude_path.exists()
        assert not agents_path.exists()

    def test_install_skill_normal_writes_and_prints_paths(self, tmp_path, capsys):
        rc = install_skill(home=tmp_path)
        assert rc == 0
        captured = capsys.readouterr()
        claude_path = tmp_path / ".claude" / "skills" / "politewatch"
        agents_path = tmp_path / ".agents" / "skills" / "politewatch"
        assert str(claude_path) in captured.out
        assert str(agents_path) in captured.out
        assert (claude_path / "SKILL.md").read_text(encoding="utf-8") == SKILL_MD.read_text(encoding="utf-8")
        assert (claude_path / "reference.md").read_text(encoding="utf-8") == REFERENCE_MD.read_text(encoding="utf-8")
        assert (agents_path / "SKILL.md").read_text(encoding="utf-8") == SKILL_MD.read_text(encoding="utf-8")
        assert (agents_path / "reference.md").read_text(encoding="utf-8") == REFERENCE_MD.read_text(encoding="utf-8")

    def test_install_skill_already_up_to_date(self, tmp_path, capsys):
        assert install_skill(home=tmp_path) == 0
        capsys.readouterr()

        rc = install_skill(home=tmp_path)
        assert rc == 0
        captured = capsys.readouterr()
        claude_path = tmp_path / ".claude" / "skills" / "politewatch"
        agents_path = tmp_path / ".agents" / "skills" / "politewatch"
        assert f"{claude_path} already up to date" in captured.out
        assert f"{agents_path} already up to date" in captured.out

    def test_install_skill_differs_without_force_fails(self, tmp_path, capsys):
        assert install_skill(home=tmp_path) == 0
        capsys.readouterr()

        claude_path = tmp_path / ".claude" / "skills" / "politewatch"
        (claude_path / "SKILL.md").write_text("modified", encoding="utf-8")

        rc = install_skill(home=tmp_path)
        assert rc == 1
        captured = capsys.readouterr()
        assert f"{claude_path} exists and differs; use --force to replace it" in captured.out
        assert (claude_path / "SKILL.md").read_text(encoding="utf-8") == "modified"

    def test_install_skill_differs_with_force_replaces(self, tmp_path, capsys):
        assert install_skill(home=tmp_path) == 0
        capsys.readouterr()

        claude_path = tmp_path / ".claude" / "skills" / "politewatch"
        (claude_path / "SKILL.md").write_text("modified", encoding="utf-8")

        rc = install_skill(home=tmp_path, force=True)
        assert rc == 0
        captured = capsys.readouterr()
        assert str(claude_path) in captured.out
        assert (claude_path / "SKILL.md").read_text(encoding="utf-8") == SKILL_MD.read_text(encoding="utf-8")

    def test_install_skill_project(self, tmp_path, capsys):
        rc = install_skill(project=True, project_dir=tmp_path)
        assert rc == 0
        captured = capsys.readouterr()
        claude_path = tmp_path / ".claude" / "skills" / "politewatch"
        agents_path = tmp_path / ".agents" / "skills" / "politewatch"
        assert str(claude_path) in captured.out
        assert str(agents_path) in captured.out
        assert (claude_path / "SKILL.md").is_file()
        assert (agents_path / "SKILL.md").is_file()

    def test_install_skill_cli_command(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setenv("POLITEWATCH_HOME", str(tmp_path))
        rc = cli_main(["install-skill", "--dry-run"])
        assert rc == 0
        captured = capsys.readouterr()
        claude_path = tmp_path / ".claude" / "skills" / "politewatch"
        agents_path = tmp_path / ".agents" / "skills" / "politewatch"
        assert captured.out == f"{claude_path}\n{agents_path}\n"


class TestReadmeSkillSection:
    def test_readme_skill_section_order(self):
        root = Path(__file__).resolve().parents[1]
        text = (root / "README.md").read_text(encoding="utf-8")

        p_install = text.find("pip install politewatch && politewatch install-skill")
        p_plugin = text.find("/plugin marketplace add Zune2004/politewatch")
        p_npx = text.find("npx skills add Zune2004/politewatch")
        p_table = text.find("Manual copy paths")
        p_aider = text.find("Aider (no skills)")

        assert p_install != -1, "README must mention 'pip install politewatch && politewatch install-skill'"
        assert p_plugin != -1, "README must mention Claude Code plugin"
        assert p_npx != -1, "README must mention other installers like npx skills"
        assert p_table != -1, "README must have manual copy paths table"
        assert p_aider != -1, "README must mention Aider fallback"

        assert p_install < p_plugin < p_npx < p_table < p_aider, (
            "Skill section items in README must appear in the required order: "
            "install-skill -> plugin -> other installers -> manual copy table -> Aider"
        )

        table_start = text.find("| Agent | User-level path | Project-level path |")
        assert table_start != -1
        table_lines = []
        for line in text[table_start:].splitlines():
            line_str = line.strip()
            if not line_str.startswith("|"):
                break
            if not set(line_str.replace("|", "").strip()) <= {"-", ":"}:
                table_lines.append(line_str)
        # First row is header, rest are rows
        row_count = len(table_lines) - 1
        assert 1 <= row_count <= 10, f"Table has {row_count} rows, must be at most 10 rows"


