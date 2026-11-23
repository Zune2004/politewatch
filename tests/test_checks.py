"""Tests for checks.py enforcing network boundary ban and suppression ban."""

from __future__ import annotations

from pathlib import Path

from checks import check_network_file, check_suppressions_file

MSG_NETWORK_SUFFIX = (
    "outside the guard -> make the request in politewatch/fetch.py (pages) or "
    "politewatch/rules.py (robots.txt), which check robots.txt and pacing first"
)


def test_current_politewatch_passes_checks():
    root = Path(__file__).resolve().parents[1]
    pkg_dir = root / "politewatch"
    py_files = sorted(pkg_dir.glob("*.py"))
    assert py_files, "expected politewatch/*.py files"

    net_errors = []
    supp_errors = []
    for path in py_files:
        net_errors.extend(check_network_file(path, root=root))
        supp_errors.extend(check_suppressions_file(path, root=root))

    assert net_errors == []
    assert supp_errors == []


def test_example2_detect_with_import_requests(tmp_path):
    mod = tmp_path / "politewatch" / "detect.py"
    mod.parent.mkdir(parents=True)
    mod.write_text("import requests\n", encoding="utf-8")

    errors = check_network_file(mod, root=tmp_path)
    assert len(errors) == 1
    expected = (
        f"politewatch/detect.py:1: network import 'requests' {MSG_NETWORK_SUFFIX}"
    )
    assert errors[0] == expected
    assert "network import 'requests' outside the guard" in errors[0]
    assert "make the request in politewatch/fetch.py (pages) or politewatch/rules.py (robots.txt)" in errors[0]


def test_example2_banned_network_import_variants(tmp_path):
    mod = tmp_path / "politewatch" / "detect.py"
    mod.parent.mkdir(parents=True, exist_ok=True)

    cases = [
        ("from requests import get\n", "requests"),
        ("import urllib.request\n", "urllib.request"),
        ("from urllib import request\n", "urllib.request"),
        ("from urllib.request import urlopen\n", "urllib.request"),
        ("import http.client\n", "http.client"),
        ("from http import client\n", "http.client"),
        ("from http.client import HTTPConnection\n", "http.client"),
        ("import socket\n", "socket"),
        ("from socket import socket\n", "socket"),
        ("from playwright.sync_api import sync_playwright\n", "playwright"),
        ("import aiohttp\n", "aiohttp"),
        ("from aiohttp import ClientSession\n", "aiohttp"),
        ("import httpx\n", "httpx"),
        ("from httpx import get\n", "httpx"),
    ]

    for code, expected_name in cases:
        mod.write_text(code, encoding="utf-8")
        errors = check_network_file(mod, root=tmp_path)
        assert len(errors) == 1, f"Failed for code: {code}"
        expected = f"politewatch/detect.py:1: network import '{expected_name}' {MSG_NETWORK_SUFFIX}"
        assert errors[0] == expected
        assert f"network import '{expected_name}' outside the guard" in errors[0]
        assert "make the request in politewatch/fetch.py (pages) or politewatch/rules.py (robots.txt)" in errors[0]


def test_example2_allowed_modules_everywhere(tmp_path):
    mod = tmp_path / "politewatch" / "detect.py"
    mod.parent.mkdir(parents=True, exist_ok=True)
    code = (
        "import urllib.parse\n"
        "from urllib.parse import urljoin, quote\n"
        "import email.utils\n"
        "from email.utils import parsedate_to_datetime\n"
    )
    mod.write_text(code, encoding="utf-8")
    errors = check_network_file(mod, root=tmp_path)
    assert errors == []


def test_example3_tests_folder_allowed_to_import_requests(tmp_path):
    test_file = tmp_path / "tests" / "test_detect.py"
    test_file.parent.mkdir(parents=True)
    code = (
        "import requests\n"
        "from requests import get\n"
        "import http.client\n"
    )
    test_file.write_text(code, encoding="utf-8")
    errors = check_network_file(test_file, root=tmp_path)
    assert errors == []


def test_example4_suppression_markers_banned_in_politewatch(tmp_path):
    mod = tmp_path / "politewatch" / "detect.py"
    mod.parent.mkdir(parents=True, exist_ok=True)
    code = (
        "x = 1  # noqa\n"
        "y = 2  # type: ignore\n"
        "z = 3  # pragma: no cover\n"
        "a = 4  # noqa: E501\n"
        "b = 5  # type: ignore[attr-defined]\n"
    )
    mod.write_text(code, encoding="utf-8")
    errors = check_suppressions_file(mod, root=tmp_path)
    assert len(errors) == 5
    for i, line_no in enumerate([1, 2, 3, 4, 5]):
        expected = f"politewatch/detect.py:{line_no}: suppression marker -> fix the cause instead"
        assert errors[i] == expected
        assert "suppression marker" in errors[i]
        assert "fix the cause instead" in errors[i]


def test_example4_normal_comments_allowed(tmp_path):
    mod = tmp_path / "politewatch" / "detect.py"
    mod.parent.mkdir(parents=True, exist_ok=True)
    code = (
        "# Normal comment explaining something\n"
        "x = 1  # note about variable\n"
    )
    mod.write_text(code, encoding="utf-8")
    errors = check_suppressions_file(mod, root=tmp_path)
    assert errors == []
