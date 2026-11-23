import re
from pathlib import Path

import politewatch

PACKAGE = Path(politewatch.__file__).parent
FORBIDDEN_CONTENT = ("bookmyshow", "district", "movie")
FORBIDDEN_IDENTIFIERS = ("pytest", "unittest", "inspect", "sys.modules")


def package_sources():
    return sorted(PACKAGE.glob("*.py"))


def test_version_matches_the_brief():
    assert politewatch.__version__ == "0.1.0"


def test_no_specific_website_words_in_the_package():
    for path in package_sources():
        text = path.read_text(encoding="utf-8").lower()
        for word in FORBIDDEN_CONTENT:
            assert word not in text, f"{word!r} found in {path.name}"


def test_no_test_framework_hooks_in_the_package():
    for path in package_sources():
        text = path.read_text(encoding="utf-8").lower()
        for token in FORBIDDEN_IDENTIFIERS:
            assert token not in text, f"{token!r} found in {path.name}"


def test_every_required_module_exists():
    names = {path.name for path in package_sources()}
    required = {
        "__init__.py",
        "config.py",
        "rules.py",
        "fetch.py",
        "detect.py",
        "notify.py",
        "state.py",
        "cli.py",
        "__main__.py",
    }
    assert required <= names


def test_pyproject_declares_the_expected_metadata():
    text = (PACKAGE.parent / "pyproject.toml").read_text(encoding="utf-8")
    assert 'name = "politewatch"' in text
    assert 'version = "0.1.0"' in text
    assert 'requires-python = ">=3.10"' in text
    assert "requests>=2.31" in text
    assert "beautifulsoup4>=4.12" in text
    assert "PyYAML>=6.0" in text
    assert 'browser = ["playwright>=1.40"]' in text
    assert 'politewatch = "politewatch.cli:main"' in text
    assert re.search(r"build-backend\s*=\s*\"setuptools.build_meta\"", text)
