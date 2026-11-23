"""PW-9 checks: network boundary ban, suppression ban, and test suite runner."""

from __future__ import annotations

import ast
from pathlib import Path
import re
import subprocess
import sys

ALLOWED_NETWORK_FILES = frozenset({"fetch.py", "rules.py", "notify.py"})
SUPPRESSION_RE = re.compile(r"#\s*(noqa\b|type:\s*ignore\b|pragma:\s*no\s+cover\b)", re.IGNORECASE)
NETWORK_TARGETS = ("requests", "urllib.request", "http.client", "socket", "playwright", "aiohttp", "httpx")
NETWORK_BAN_MSG = (
    "network import '{banned}' outside the guard -> make the request in "
    "politewatch/fetch.py (pages) or politewatch/rules.py (robots.txt), which check robots.txt and pacing first"
)


def match_banned(name: str) -> str | None:
    for target in NETWORK_TARGETS:
        if name == target or name.startswith(f"{target}."):
            return target
    return None


def find_network_import(node: ast.AST) -> str | None:
    if isinstance(node, ast.Import):
        for alias in node.names:
            banned = match_banned(alias.name)
            if banned:
                return banned
    elif isinstance(node, ast.ImportFrom):
        mod = node.module or ""
        banned = match_banned(mod)
        if banned:
            return banned
        for alias in node.names:
            banned = match_banned(f"{mod}.{alias.name}" if mod else alias.name)
            if banned:
                return banned
    return None


def _rel_path(path: Path, root: Path | None) -> str:
    try:
        return path.relative_to(root).as_posix() if root else path.as_posix()
    except ValueError:
        return path.as_posix()


def check_network_file(path: Path, root: Path | None = None) -> list[str]:
    path = Path(path)
    if "tests" in path.parts or path.name in ALLOWED_NETWORK_FILES:
        return []
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except Exception:
        return []
    rel = _rel_path(path, root)
    nodes = sorted(
        [n for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))],
        key=lambda n: n.lineno,
    )
    errors = []
    for node in nodes:
        banned = find_network_import(node)
        if banned:
            errors.append(f"{rel}:{node.lineno}: {NETWORK_BAN_MSG.format(banned=banned)}")
    return errors


def check_suppressions_file(path: Path, root: Path | None = None) -> list[str]:
    path = Path(path)
    if "tests" in path.parts:
        return []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except Exception:
        return []
    rel = _rel_path(path, root)
    errors = []
    for lineno, line in enumerate(lines, start=1):
        if SUPPRESSION_RE.search(line):
            errors.append(f"{rel}:{lineno}: suppression marker -> fix the cause instead")
    return errors


def main() -> int:
    root = Path(__file__).resolve().parent
    pkg_dir = root / "politewatch"
    py_files = sorted(pkg_dir.glob("*.py"))

    net_errors = [err for path in py_files for err in check_network_file(path, root=root)]
    if net_errors:
        for err in net_errors:
            print(err, flush=True)
        return 1
    print("network imports: ok", flush=True)

    supp_errors = [err for path in py_files for err in check_suppressions_file(path, root=root)]
    if supp_errors:
        for err in supp_errors:
            print(err, flush=True)
        return 1
    print("suppression markers: ok", flush=True)

    return subprocess.run([sys.executable, "-m", "pytest", "-q", "tests"]).returncode


if __name__ == "__main__":
    sys.exit(main())
