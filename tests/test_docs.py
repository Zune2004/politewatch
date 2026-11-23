"""Tests that keep README.md and examples/watches.yml honest."""

from __future__ import annotations

import re
from pathlib import Path

from politewatch.config import ALLOWED_KEYS, load_watches
from politewatch.rules import USER_AGENT

ROOT = Path(__file__).resolve().parents[1]
README = ROOT / "README.md"
EXAMPLES = ROOT / "examples" / "watches.yml"

YAML_BLOCK = re.compile(r"```yaml[ \t]*\n(.*?)```", flags=re.DOTALL)
USER_AGENT_IN_TEXT = re.compile(r"politewatch/\d+\.\d+ \(\+https://[^)\s]+\)")


def _readme() -> str:
    return README.read_text(encoding="utf-8")


def _reference_table_keys(text: str) -> list[str]:
    lines = text.splitlines()
    start = None
    for index, line in enumerate(lines):
        if line.strip().lower().startswith("## ") and "watches.yml reference" in line.lower():
            start = index + 1
            break
    assert start is not None, "README.md needs a 'watches.yml reference' section"

    keys: list[str] = []
    for line in lines[start:]:
        if line.startswith("## "):
            break
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        first = stripped.strip("|").split("|")[0].strip().strip("`").strip()
        if not first or first.lower() == "key" or set(first) <= {"-", ":"}:
            continue
        keys.append(first)
    return keys


def test_readme_yaml_watches_blocks_load(tmp_path):
    checked = 0
    for index, block in enumerate(YAML_BLOCK.findall(_readme())):
        if not any(line.startswith("watches:") for line in block.splitlines()):
            continue
        path = tmp_path / f"readme-block-{index}.yml"
        path.write_text(block, encoding="utf-8")
        watches = load_watches(path)
        assert isinstance(watches, list)
        checked += 1
    assert checked >= 1, "README.md has no yaml block with a top-level watches: key"


def test_examples_watches_load():
    watches = load_watches(EXAMPLES)
    assert isinstance(watches, list)
    assert len(watches) >= 2


def test_readme_reference_table_matches_allowed_keys():
    keys = set(_reference_table_keys(_readme()))
    assert keys == set(ALLOWED_KEYS), (
        f"README table only: {sorted(keys - set(ALLOWED_KEYS))}; "
        f"config only: {sorted(set(ALLOWED_KEYS) - keys)}"
    )


def test_readme_user_agent_matches_code():
    found = set(USER_AGENT_IN_TEXT.findall(_readme()))
    assert found, "README.md must state the User-Agent"
    assert found == {USER_AGENT}, f"README User-Agent {sorted(found)} != {USER_AGENT!r}"


def test_readme_does_not_contain_the_moment():
    assert "the moment" not in _readme(), "README.md must not contain 'the moment'"


def test_readme_does_not_contain_example_com():
    assert "example.com" not in _readme(), "README.md must not contain 'example.com'"


def test_readme_mentions_own_risk():
    assert "own risk" in _readme(), "README.md must mention 'own risk'"


def test_no_shipped_workflow():
    assert not (ROOT / ".github" / "workflows" / "check.yml").exists(), ".github/workflows/check.yml must not exist"
    assert not (ROOT / "examples" / "github-actions").exists(), "examples/github-actions must not exist"


def test_tagline_identical_across_docs_and_metadata():
    expected = "Phone alerts when a web page changes, respecting each site's robots.txt."

    readme_text = _readme()
    readme_lines = [line.strip() for line in readme_text.splitlines() if line.strip()]
    assert readme_lines[0] == "# politewatch"
    readme_tagline = readme_lines[1]
    assert readme_tagline == expected, f"README tagline {readme_tagline!r} != {expected!r}"

    pyproject_text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    m = re.search(r'description\s*=\s*"(.*?)"', pyproject_text)
    assert m, "pyproject.toml must have a description field"
    pyproject_tagline = m.group(1)
    assert pyproject_tagline == expected, f"pyproject description {pyproject_tagline!r} != {expected!r}"

    skill_readme_text = (ROOT / "skills" / "README.md").read_text(encoding="utf-8")
    skill_lines = [line.strip() for line in skill_readme_text.splitlines() if line.strip()]
    assert skill_lines[0] == "# politewatch skill"
    skill_tagline = skill_lines[1]
    assert skill_tagline == expected, f"skill/README tagline {skill_tagline!r} != {expected!r}"

    assert readme_tagline == pyproject_tagline == skill_tagline == expected


def test_demo_gif_present_and_valid():
    readme = _readme()
    expected_md = "![politewatch demo: refuses a page robots.txt forbids, watches one it allows](docs/demo.gif)"
    expected_caption = "Real output, recorded 2026-11-23."
    assert expected_md in readme, f"README.md must reference docs/demo.gif using {expected_md!r}"
    assert expected_caption in readme, f"README.md must include caption {expected_caption!r}"

    # Verify placement right under tagline
    lines = [line.strip() for line in readme.splitlines() if line.strip()]
    tagline_idx = lines.index("Phone alerts when a web page changes, respecting each site's robots.txt.")
    assert lines[tagline_idx + 1] == expected_md, "demo gif must appear right under tagline"
    assert lines[tagline_idx + 2] == expected_caption, "demo gif caption must appear right under gif"

    gif_path = ROOT / "docs" / "demo.gif"
    assert gif_path.exists(), "docs/demo.gif must exist"
    assert gif_path.is_file(), "docs/demo.gif must be a file"

    content = gif_path.read_bytes()
    assert len(content) > 0, "docs/demo.gif must not be empty"
    assert len(content) < 2.5 * 1024 * 1024, f"docs/demo.gif must be under 2.5 MB (was {len(content)} bytes)"
    assert content[:6] in (b"GIF87a", b"GIF89a"), f"docs/demo.gif must be a valid GIF (header: {content[:6]!r})"
