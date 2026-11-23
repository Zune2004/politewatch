import pytest

from helpers import Response
from politewatch.notify import load_dotenv, notify

SECRETS = ("NTFY_TOPIC", "NTFY_TOKEN", "NTFY_SERVER", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in SECRETS:
        monkeypatch.delenv(name, raising=False)


def test_no_channel_is_a_clear_error():
    with pytest.raises(RuntimeError, match="No notification channel"):
        notify("t", "m")


def test_ntfy_sends_topic_and_click_without_printing_the_topic(monkeypatch, capsys):
    calls = []

    def post(url, **kwargs):
        calls.append((url, kwargs))
        return Response(200)

    monkeypatch.setattr("requests.post", post)
    monkeypatch.setenv("NTFY_TOPIC", "secret-topic")
    channels = notify("Changed: A", "hello", "https://example.com/page", 3)
    assert channels == ["ntfy"]
    url, kwargs = calls[0]
    assert url == "https://ntfy.sh"
    assert kwargs["json"]["topic"] == "secret-topic"
    assert kwargs["json"]["click"] == "https://example.com/page"
    captured = capsys.readouterr()
    assert "secret-topic" not in captured.out + captured.err


def test_ntfy_custom_server_and_token(monkeypatch):
    calls = []

    def post(url, **kwargs):
        calls.append((url, kwargs))
        return Response(200)

    monkeypatch.setattr("requests.post", post)
    monkeypatch.setenv("NTFY_TOPIC", "t")
    monkeypatch.setenv("NTFY_SERVER", "https://ntfy.example.com/")
    monkeypatch.setenv("NTFY_TOKEN", "tok")
    notify("t", "m")
    url, kwargs = calls[0]
    assert url == "https://ntfy.example.com"
    assert kwargs["headers"]["Authorization"] == "Bearer tok"


def test_telegram_sends_and_keeps_the_token_out_of_output(monkeypatch, capsys):
    calls = []

    def post(url, **kwargs):
        calls.append((url, kwargs))
        return Response(200)

    monkeypatch.setattr("requests.post", post)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    channels = notify("t", "m", "https://example.com/")
    assert channels == ["telegram"]
    url, kwargs = calls[0]
    assert "123:abc" in url
    assert kwargs["json"]["chat_id"] == "42"
    captured = capsys.readouterr()
    assert "123:abc" not in captured.out + captured.err


def test_both_channels_are_used(monkeypatch):
    calls = []

    def post(url, **kwargs):
        calls.append(url)
        return Response(200)

    monkeypatch.setattr("requests.post", post)
    monkeypatch.setenv("NTFY_TOPIC", "t")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "b")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "c")
    assert notify("t", "m") == ["ntfy", "telegram"]
    assert len(calls) == 2


def test_dotenv_loads_values_but_real_environment_wins(tmp_path):
    path = tmp_path / ".env"
    path.write_text("NTFY_TOPIC=from-file\n# comment\nNTFY_SERVER=https://s\n", encoding="utf-8")
    env = {"NTFY_TOPIC": "real"}
    load_dotenv(path, env)
    assert env["NTFY_TOPIC"] == "real"
    assert env["NTFY_SERVER"] == "https://s"
    assert "# comment" not in env


def test_dotenv_missing_file_is_fine(tmp_path):
    env = {}
    load_dotenv(tmp_path / "absent", env)
    assert env == {}
