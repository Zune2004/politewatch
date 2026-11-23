import pytest

from politewatch.config import ConfigError, load_watches

MINIMAL = "watches:\n  - name: A\n    url: https://example.com/\n"


def write(tmp_path, text):
    path = tmp_path / "watches.yml"
    path.write_text(text, encoding="utf-8")
    return path


def test_minimal_watch_gets_defaults(tmp_path):
    watches = load_watches(write(tmp_path, MINIMAL))
    assert len(watches) == 1
    watch = watches[0]
    assert watch["name"] == "A"
    assert watch["url"] == "https://example.com/"
    assert watch["priority"] == 4
    assert watch["every"] == 300
    assert watch["browser"] is False
    assert watch["ignore"] == []


def test_missing_file_is_a_config_error(tmp_path):
    with pytest.raises(ConfigError, match="not found"):
        load_watches(tmp_path / "missing.yml")


def test_empty_file_means_no_watches(tmp_path):
    assert load_watches(write(tmp_path, "")) == []


def test_watches_must_be_a_list(tmp_path):
    with pytest.raises(ConfigError, match="must be a list"):
        load_watches(write(tmp_path, "watches: nope\n"))


def test_name_is_required(tmp_path):
    with pytest.raises(ConfigError, match="name"):
        load_watches(write(tmp_path, "watches:\n  - url: https://example.com/\n"))


def test_duplicate_names_are_rejected(tmp_path):
    text = MINIMAL + "  - name: A\n    url: https://example.org/\n"
    with pytest.raises(ConfigError, match="duplicate watch name 'A'"):
        load_watches(write(tmp_path, text))


@pytest.mark.parametrize("url", ["ftp://example.com/", "example.com", "", 5])
def test_url_must_be_http(tmp_path, url):
    text = f"watches:\n  - name: A\n    url: {url!r}\n"
    with pytest.raises(ConfigError, match="'url'"):
        load_watches(write(tmp_path, text))


def test_unknown_key_names_the_watch(tmp_path):
    text = "watches:\n  - name: A\n    url: https://example.com/\n    typo: 1\n"
    with pytest.raises(ConfigError, match="unknown key 'typo' in watch 'A'"):
        load_watches(write(tmp_path, text))


def test_ignore_must_be_a_list(tmp_path):
    text = "watches:\n  - name: A\n    url: https://example.com/\n    ignore: one\n"
    with pytest.raises(ConfigError, match="'ignore' in watch 'A'"):
        load_watches(write(tmp_path, text))


def test_ignore_items_must_be_strings(tmp_path):
    text = "watches:\n  - name: A\n    url: https://example.com/\n    ignore: [1]\n"
    with pytest.raises(ConfigError, match="'ignore' in watch 'A'"):
        load_watches(write(tmp_path, text))


@pytest.mark.parametrize("key", ["alert_when_appears", "alert_when_gone", "new_links"])
def test_bad_regex_is_named(tmp_path, key):
    text = f"watches:\n  - name: A\n    url: https://example.com/\n    {key}: '('\n"
    with pytest.raises(ConfigError, match=f"bad regex for '{key}' in watch 'A'"):
        load_watches(write(tmp_path, text))


@pytest.mark.parametrize("priority", [0, 6, "4", True])
def test_priority_must_be_1_to_5(tmp_path, priority):
    text = f"watches:\n  - name: A\n    url: https://example.com/\n    priority: {priority!r}\n"
    with pytest.raises(ConfigError, match="'priority' in watch 'A'"):
        load_watches(write(tmp_path, text))


def test_browser_must_be_a_bool(tmp_path):
    text = "watches:\n  - name: A\n    url: https://example.com/\n    browser: 'yes'\n"
    with pytest.raises(ConfigError, match="'browser' in watch 'A'"):
        load_watches(write(tmp_path, text))


def test_selector_must_be_a_string(tmp_path):
    text = "watches:\n  - name: A\n    url: https://example.com/\n    selector: [1]\n"
    with pytest.raises(ConfigError, match="'selector' in watch 'A'"):
        load_watches(write(tmp_path, text))


def test_every_has_a_300_second_floor(tmp_path):
    text = "watches:\n  - name: A\n    url: https://example.com/\n    every: 299\n"
    with pytest.raises(ConfigError, match="at least 300"):
        load_watches(write(tmp_path, text))


def test_every_must_be_an_integer(tmp_path):
    text = "watches:\n  - name: A\n    url: https://example.com/\n    every: '300'\n"
    with pytest.raises(ConfigError, match="'every' in watch 'A'"):
        load_watches(write(tmp_path, text))


def test_permission_lowers_the_floor_to_30(tmp_path):
    text = (
        "watches:\n  - name: A\n    url: https://example.com/\n"
        "    i_have_permission: 'written OK from example.com, 2026-11'\n    every: 30\n"
    )
    watch = load_watches(write(tmp_path, text))[0]
    assert watch["every"] == 30
    assert watch["i_have_permission"].startswith("written OK")


def test_permission_floor_still_applies(tmp_path):
    text = (
        "watches:\n  - name: A\n    url: https://example.com/\n"
        "    i_have_permission: 'ok'\n    every: 29\n"
    )
    with pytest.raises(ConfigError, match="at least 30"):
        load_watches(write(tmp_path, text))


def test_permission_must_say_who_and_when(tmp_path):
    text = "watches:\n  - name: A\n    url: https://example.com/\n    i_have_permission: ''\n"
    with pytest.raises(ConfigError, match="'i_have_permission' in watch 'A'"):
        load_watches(write(tmp_path, text))


def test_unknown_top_level_key_is_rejected(tmp_path):
    text = "watches:\n  - name: A\n    url: https://example.com/\nextra_key: 123\n"
    with pytest.raises(ConfigError, match="unknown top-level key 'extra_key'"):
        load_watches(write(tmp_path, text))


@pytest.mark.parametrize("other", ["alert_when_appears: 'hi'", "alert_when_gone: 'bye'"])
def test_cannot_combine_new_links_with_appears_or_gone(tmp_path, other):
    text = f"watches:\n  - name: A\n    url: https://example.com/\n    new_links: 'job'\n    {other}\n"
    with pytest.raises(ConfigError, match="use two watches"):
        load_watches(write(tmp_path, text))

