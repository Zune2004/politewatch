"""Installation and loading of politewatch agent skills."""

from __future__ import annotations

import os
from pathlib import Path

SKILL_NAME = "politewatch"
SKILL_FILES = ("SKILL.md", "reference.md")


def get_skill_files() -> dict[str, str]:
    """Return filename -> content for the skill files: from the installed package, else from a source checkout."""
    import importlib.resources as importlib_resources

    try:
        ref = importlib_resources.files("politewatch.skill_data")
        if ref.joinpath("SKILL.md").is_file():
            return {name: ref.joinpath(name).read_text(encoding="utf-8") for name in SKILL_FILES}
    except ModuleNotFoundError:
        pass  # running from a source checkout without the package mapping

    repo_skills = Path(__file__).resolve().parent.parent / "skills" / SKILL_NAME
    if (repo_skills / "SKILL.md").is_file():
        return {name: (repo_skills / name).read_text(encoding="utf-8") for name in SKILL_FILES}

    raise FileNotFoundError(f"politewatch skill files not found (expected {SKILL_FILES} in skills/{SKILL_NAME})")


def install_skill(
    project: bool = False,
    dry_run: bool = False,
    force: bool = False,
    home: Path | None = None,
    project_dir: Path | None = None,
) -> int:
    """Install the politewatch skill for AI coding agents.

    Copies skill files to Claude Code and general agent skill folders.
    - user mode: ~/.claude/skills/politewatch/ and ~/.agents/skills/politewatch/
    - project mode: ./.claude/skills/politewatch/ and ./.agents/skills/politewatch/

    Returns 0 on success, 1 on error.
    """
    skill_contents = get_skill_files()

    if project:
        base = project_dir if project_dir is not None else Path(".")
        destinations = [
            base / ".claude" / "skills" / SKILL_NAME,
            base / ".agents" / "skills" / SKILL_NAME,
        ]
    else:
        if home is None:
            env_home = os.environ.get("POLITEWATCH_HOME")
            user_home = Path(env_home) if env_home else Path.home()
        else:
            user_home = Path(home)
        destinations = [
            user_home / ".claude" / "skills" / SKILL_NAME,
            user_home / ".agents" / "skills" / SKILL_NAME,
        ]

    dest_status: list[tuple[Path, str]] = []
    for dest in destinations:
        if not dest.exists():
            dest_status.append((dest, "fresh"))
            continue

        differs = False
        for name, expected_content in skill_contents.items():
            file_path = dest / name
            if not file_path.is_file():
                differs = True
                break
            try:
                if file_path.read_text(encoding="utf-8") != expected_content:
                    differs = True
                    break
            except Exception:
                differs = True
                break

        if differs:
            dest_status.append((dest, "differs"))
        else:
            dest_status.append((dest, "identical"))

    for dest, status in dest_status:
        if status == "differs" and not force:
            print(f"{dest} exists and differs; use --force to replace it")
            return 1

    for dest, status in dest_status:
        if status == "identical":
            print(f"{dest} already up to date")
            continue

        if dry_run:
            print(str(dest))
        else:
            dest.mkdir(parents=True, exist_ok=True)
            for name, content in skill_contents.items():
                (dest / name).write_text(content, encoding="utf-8")
            print(str(dest))

    return 0
