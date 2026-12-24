"""0.2.0: webhook alerts (Discord, Slack, your own) and one request for watches on the same page."""

import pytest
import requests

from politewatch.notify import notify
from test_review3 import URL, Lab, reply

CHANNELS = (
    "NTFY_TOPIC", "NTFY_SERVER", "NTFY_TOKEN", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "WEBHOOK_URL",
)


@pytest.fixture
def lab(tmp_path, clock, monkeypatch, capsys):
    return Lab(tmp_path, clock, monkeypatch, capsys)


@pytest.fixture
def posts(monkeypatch):
    for name in CHANNELS:
        monkeypatch.delenv(name, raising=False)
    sent = []

    def post(url, json=None, **kwargs):
        sent.append((url, json))
        return reply(status=204)

    monkeypatch.setattr("requests.post", post)
    return sent


@pytest.mark.parametrize(
    "hook",
    ["https://discord.com/api/webhooks/1/secret", "https://discordapp.com/api/webhooks/1/secret"],
)
def test_discord_webhook(posts, monkeypatch, hook):
    monkeypatch.setenv("WEBHOOK_URL", hook)
    assert notify("Changed: A", "-old\n+new @everyone", URL) == ["discord"]
    url, body = posts[0]
    assert url == hook
    assert body["content"] == f"Changed: A\n\n-old\n+new @everyone\n\n{URL}"
    assert body["allowed_mentions"] == {"parse": []}  # page text must not ping a server


def test_discord_message_fits_and_keeps_the_link(posts, monkeypatch):
    monkeypatch.setenv("WEBHOOK_URL", "https://discord.com/api/webhooks/1/secret")
    notify("Changed: A", "\n".join(f"line {i}" for i in range(2000)), URL)
    content = posts[0][1]["content"]
    assert len(content) <= 2000  # Discord refuses anything longer
    assert "message cut" in content
    assert content.endswith(URL)


def test_slack_webhook_escapes_page_text(posts, monkeypatch):
    monkeypatch.setenv("WEBHOOK_URL", "https://hooks.slack.com/services/T/B/secret")
    assert notify("Changed: A", "a < b & <!channel>", URL) == ["slack"]
    assert posts[0][1] == {"text": f"Changed: A\n\na &lt; b &amp; &lt;!channel&gt;\n\n{URL}"}


def test_any_other_webhook_gets_plain_json(posts, monkeypatch):
    monkeypatch.setenv("WEBHOOK_URL", "https://home.test/hook")
    assert notify("Changed: A", "text", URL, 5) == ["webhook"]
    assert posts[0][1] == {"title": "Changed: A", "message": "text", "url": URL, "priority": 5}


def test_webhook_works_next_to_ntfy(posts, monkeypatch):
    monkeypatch.setenv("NTFY_TOPIC", "t")
    monkeypatch.setenv("WEBHOOK_URL", "https://home.test/hook")
    assert notify("T", "m") == ["ntfy", "webhook"]


@pytest.mark.parametrize("fault", ["refused", "bad address"])
def test_webhook_error_never_prints_the_secret_address(posts, monkeypatch, fault):
    hook = "https://discord.com/api/webhooks/1/secret"
    monkeypatch.setenv("WEBHOOK_URL", hook)

    def post(url, **kwargs):
        if fault == "refused":
            response = reply(status=404)
            response.url = url
            return response
        raise requests.exceptions.InvalidURL(f"Invalid URL {url!r}")

    monkeypatch.setattr("requests.post", post)
    with pytest.raises(RuntimeError) as caught:
        notify("T", "m")
    assert "secret" not in str(caught.value)
    assert "discord" in str(caught.value)


def test_no_channel_message_names_the_webhook(posts):
    with pytest.raises(RuntimeError, match="WEBHOOK_URL"):
        notify("T", "m")


# ------------------------------------------------------------ one page, several watches


def run_two(lab, second_url=URL, second_extra=""):
    path = lab.dir / "watches.yml"
    path.write_text(
        f"watches:\n  - name: A\n    url: '{URL}'\n    new_links: 'job'\n"
        f"  - name: B\n    url: '{second_url}'\n{second_extra}",
        encoding="utf-8",
    )
    result = lab.cli("run", "--watches", path, "--state", lab.dir / "state.json")
    lab.clock.advance(360)
    return result


def test_two_watches_on_one_page_share_one_request_every_round(lab):
    lab.pages[URL] = reply("<body><a href='/1'>job 1</a><p>Sold out</p></body>")
    extra = "    alert_when_appears: 'in stock'\n"
    _rc, out = run_two(lab, second_extra=extra)
    assert out.count("baseline saved") == 2
    lab.pages[URL] = reply("<body><a href='/1'>job 1</a><a href='/2'>job 2</a><p>In stock</p></body>")
    run_two(lab, second_extra=extra)
    assert lab.hits.count(URL) == 2
    assert sorted(s["title"] for s in lab.sent) == ["Changed: A", "Changed: B"]


def test_shared_page_still_resolves_links_after_a_redirect(lab):
    lab.pages[URL] = reply(status=301, Location="/blog/")
    lab.pages["https://site.test/blog/"] = reply("<body><a href='x'>x</a></body>")
    run_two(lab, second_extra="    new_links: 'post'\n")
    lab.pages["https://site.test/blog/"] = reply("<body><a href='post'>post</a></body>")
    run_two(lab, second_extra="    new_links: 'post'\n")
    assert [s["url"] for s in lab.sent] == ["https://site.test/blog/post"]


def test_another_page_on_the_same_site_still_waits_its_turn(lab):
    lab.pages[URL] = reply("<body>x</body>")
    lab.pages["https://site.test/other"] = reply("<body>y</body>")
    _rc, out = run_two(lab, second_url="https://site.test/other")
    assert "B: waiting (site pacing" in out
    assert "https://site.test/other" not in lab.hits


def test_a_plain_copy_is_not_used_for_a_browser_watch(lab):
    lab.pages[URL] = reply("<body>x</body>")
    _rc, out = run_two(lab, second_extra="    browser: true\n")
    assert "B: waiting (site pacing" in out


def test_a_page_fetched_with_permission_is_not_shared_past_robots_txt(lab):
    lab.pages["https://site.test/robots.txt"] = reply("User-agent: *\nDisallow: /page\n")
    lab.pages[URL] = reply("<body>x</body>")
    _rc, out = run_two(lab, second_extra="    i_have_permission: 'me, today'\n")
    assert "A: not allowed" in out
    assert "B: baseline saved" in out


def test_a_shared_page_is_only_used_when_the_watch_is_due(lab):
    lab.pages[URL] = reply("<body>x</body>")
    run_two(lab, second_extra="    every: 3600\n")
    _rc, out = run_two(lab, second_extra="    every: 3600\n")
    assert "B: waiting (3600s watch interval)" in out
