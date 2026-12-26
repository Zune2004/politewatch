"""A missing package at start gives a message, not a traceback."""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def start(tmp_path, code):
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    return subprocess.run([sys.executable, "-c", code], cwd=tmp_path, env=env, capture_output=True, text=True)


def test_missing_package_is_named(tmp_path):
    for package in ("soupsieve", "yaml", "requests", "bs4"):
        run = start(tmp_path, f"import sys; sys.modules[{package!r}] = None; from politewatch.__main__ import main; sys.exit(main(['--version']))")
        assert run.returncode == 1, run.stderr
        assert "Traceback" not in run.stderr
        assert "python -m pip install politewatch" in run.stderr


def test_complete_install_starts(tmp_path):
    run = start(tmp_path, "import sys; from politewatch.__main__ import main; sys.exit(main(['--version']))")
    assert run.returncode == 0, run.stderr
