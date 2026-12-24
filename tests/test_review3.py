"""Bugs a new user hits in 0.1.1 (review 3, 2026-12-23), plus a few guards that keep
the fixes from going too far.

Everything runs through the command line with real `requests.Response` objects, so
encodings, redirects and links behave as they do on a real site.
"""

import codecs
import json
import types

import pytest
import requests

from helpers import install_fake_playwright
from politewatch import cli
from politewatch.config import ConfigError, load_watches
from politewatch.fetch import fetch_page
from politewatch.notify import load_dotenv, notify
from politewatch.rules import Rules, _match_robots

URL = "https://site.test/page"


def reply(body="", status=200, content_type="text/html; charset=utf-8", **headers):
    response = requests.Response()
    response.status_code = status
    response._content = body if isinstance(body, bytes) else body.encode("utf-8")
    response.headers.update({"Content-Type": content_type, **headers})
    if "charset" in content_type:
        response.encoding = "utf-8"
    elif content_type.startswith("text/"):
        response.encoding = "ISO-8859-1"  # what requests itself assumes without a charset
    return response


class Lab:
    """One temporary politewatch folder, a fake web and a fake phone."""

    def __init__(self, tmp_path, clock, monkeypatch, capsys):
        self.dir, self.clock, self.capsys = tmp_path, clock, capsys
        self.pages, self.hits, self.sent = {}, [], []
        self.phone_down = False
        monkeypatch.setattr("requests.get", self._get)
        monkeypatch.setattr(cli, "notify", self._notify)

    def _get(self, url, **kwargs):
        self.hits.append(url)
        page = self.pages.get(url)
        if isinstance(page, Exception):
            raise page
        return page if page is not None else reply(status=404)

    def _notify(self, title, message, url=None, priority=4):
        if self.phone_down:
            raise RuntimeError("ntfy: down")
        self.sent.append({"title": title, "message": message, "url": url})
        return ["fake"]

    def cli(self, *args):
        rc = cli.main([str(arg) for arg in args], clock=self.clock)
        captured = self.capsys.readouterr()
        return rc, captured.out + captured.err

    def run(self, extra="", url=URL, args=()):
        """One `run` with one watch called A, then 6 minutes pass."""
        path = self.dir / "watches.yml"
        path.write_text(f"watches:\n  - name: A\n    url: '{url}'\n{extra}", encoding="utf-8")
        result = self.cli("run", "--watches", path, "--state", self.dir / "state.json", *args)
        self.clock.advance(360)
        return result

    def check(self, url=URL, *args):
        return self.cli("check-url", url, "--state", self.dir / "state.json", *args)

    def state(self):
        return json.loads((self.dir / "state.json").read_text(encoding="utf-8"))


@pytest.fixture
def lab(tmp_path, clock, monkeypatch, capsys):
    return Lab(tmp_path, clock, monkeypatch, capsys)


# ------------------------------------------------------------ missed or wrong alerts


def test_diff_keeps_lines_that_start_with_plus_or_minus_signs(lab):
    lab.pages[URL] = reply("<body><p>-- Sold out</p><p>same</p></body>")
    lab.run()
    lab.pages[URL] = reply("<body><p>same</p><p>++ In stock</p></body>")
    lab.run()
    assert "--- Sold out" in lab.sent[0]["message"]
    assert "+++ In stock" in lab.sent[0]["message"]


def test_phrase_split_by_inline_tags_still_appears(lab):
    lab.pages[URL] = reply("<body><p>Sold out</p></body>")
    lab.run("    alert_when_appears: 'in stock'\n")
    lab.pages[URL] = reply("<body><p>Now in <b>stock</b></p></body>")
    lab.run("    alert_when_appears: 'in stock'\n")
    assert len(lab.sent) == 1


def test_phrase_split_by_inline_tags_still_goes(lab):
    lab.pages[URL] = reply("<body><p>Sold <b>out</b></p></body>")
    lab.run("    alert_when_gone: 'sold out'\n")
    lab.pages[URL] = reply("<body><p>Buy now</p></body>")
    lab.run("    alert_when_gone: 'sold out'\n")
    assert len(lab.sent) == 1


@pytest.mark.parametrize("pattern", [r"sold\ out", "sold[ -]out", "sold {1,2}out"])
def test_space_handling_keeps_other_regexes_valid(lab, pattern):
    lab.pages[URL] = reply("<body><p>Sold out</p></body>")
    lab.run(f"    alert_when_gone: '{pattern}'\n")
    lab.pages[URL] = reply("<body><p>Buy now</p></body>")
    lab.run(f"    alert_when_gone: '{pattern}'\n")
    assert len(lab.sent) == 1


def test_dot_star_does_not_reach_across_lines(lab):
    """'phone.*in stock' is about one line; another product's line must not match it."""
    extra = "    alert_when_appears: 'phone.*in stock'\n"
    lab.pages[URL] = reply("<body><p>Phone: sold out</p><p>Case: sold out</p></body>")
    lab.run(extra)
    lab.pages[URL] = reply("<body><p>Phone: sold out</p><p>Case: in stock</p></body>")
    lab.run(extra)
    assert lab.sent == []


def test_ignore_phrase_split_by_inline_tags(lab):
    extra = "    ignore: ['updated \\d+ mins ago']\n"
    lab.pages[URL] = reply("<body><p>x</p><p>Updated <b>5</b> mins ago</p></body>")
    lab.run(extra)
    lab.pages[URL] = reply("<body><p>x</p><p>Updated <b>6</b> mins ago</p></body>")
    lab.run(extra)
    assert lab.sent == []


def test_adding_an_ignore_is_not_a_page_change(lab):
    lab.pages[URL] = reply("<body><p>x</p><p>Views: 10</p></body>")
    lab.run()
    lab.run("    ignore: ['views: \\d+']\n")
    assert lab.sent == []


def test_change_far_down_a_long_page_is_seen(lab):
    filler = "".join(f"<p>line {i} of a long page</p>" for i in range(4000))
    extra = "    alert_when_appears: 'in stock'\n"
    lab.pages[URL] = reply(f"<body>{filler}<p>Sold out</p></body>")
    lab.run(extra)
    lab.pages[URL] = reply(f"<body>{filler}<p>In stock</p></body>")
    lab.run(extra)
    assert len(lab.sent) == 1


def test_utf8_page_that_only_says_so_in_a_meta_tag(lab):
    body = "<html><head><meta charset='utf-8'></head><body><p>Price ₹500 – café</p></body></html>"
    lab.pages[URL] = reply(body, content_type="text/html")
    _rc, out = lab.check()
    assert "Price ₹500 – café" in out


def test_charset_in_the_http_header_still_wins(lab):
    page = reply("<body><p>café</p></body>".encode("cp1252"), content_type="text/html; charset=windows-1252")
    page.encoding = "windows-1252"
    lab.pages[URL] = page
    _rc, out = lab.check()
    assert "café" in out


@pytest.mark.parametrize(
    "extra, url",
    [
        ("    new_links: '.'\n", URL),
        ("    selector: '#only'\n", URL),
        ("", "https://site.test/other"),
    ],
    ids=["new_links added", "selector added", "url changed"],
)
def test_editing_a_watch_saves_a_new_baseline_instead_of_alerting(lab, extra, url):
    body = "<body><a href='/1'>one</a><a href='/2'>two</a><p id='only'>{}</p></body>"
    lab.pages[URL] = reply(body.format("text"))
    lab.pages["https://site.test/other"] = reply(body.format("another page"))
    lab.run()
    rc, out = lab.run(extra, url=url)
    assert rc == 0
    assert "baseline saved" in out
    assert lab.sent == []


def test_state_from_0_1_1_still_alerts_after_the_upgrade(lab):
    """Old state has no record of the watch's settings; a change must not be swallowed."""
    old = {"pages": {"A": {"text": "Sold out", "links": [], "last_check": lab.clock.now - 400}}}
    (lab.dir / "state.json").write_text(json.dumps(old), encoding="utf-8")
    lab.pages[URL] = reply("<body><p>In stock</p></body>")
    lab.run()
    assert len(lab.sent) == 1


def test_new_link_is_resolved_against_the_page_we_were_redirected_to(lab):
    extra = "    new_links: 'post'\n"
    lab.pages[URL] = reply(status=301, Location="/blog/")
    lab.pages["https://site.test/blog/"] = reply("<body><a href='post-1'>post 1</a></body>")
    lab.run(extra)
    lab.pages["https://site.test/blog/"] = reply(
        "<body><a href='post-1'>post 1</a><a href='post-2'>post 2</a></body>"
    )
    lab.run(extra)
    assert lab.sent[0]["url"] == "https://site.test/blog/post-2"


def test_new_link_honours_base_href(lab):
    extra = "    new_links: 'post'\n"
    page = "<head><base href='/docs/'></head><body><a href='{0}'>{0}</a></body>"
    lab.pages[URL] = reply(page.format("post-1"))
    lab.run(extra)
    lab.pages[URL] = reply(page.format("post-2"))
    lab.run(extra)
    assert lab.sent[0]["url"] == "https://site.test/docs/post-2"


def test_one_malformed_link_does_not_break_the_watch(lab):
    lab.pages[URL] = reply("<body><a href='http://[bad'>x</a><a href='/1'>one</a></body>")
    rc, out = lab.run("    new_links: '.'\n")
    assert rc == 0, out
    assert lab.state()["pages"]["A"]["links"] == ["https://site.test/1"]


def test_refusal_alert_is_retried_when_the_phone_was_unreachable(lab):
    lab.pages["https://site.test/robots.txt"] = reply("User-agent: *\nDisallow: /page\n")
    lab.phone_down = True
    lab.run()
    lab.phone_down = False
    lab.run()
    lab.run()
    assert [s["title"] for s in lab.sent] == ["Not allowed by robots.txt: A"]


def test_broken_alert_is_retried_when_the_phone_was_unreachable(lab):
    lab.pages[URL] = reply(status=500)
    lab.phone_down = True
    for _ in range(3):
        lab.run()
    lab.phone_down = False
    lab.run()
    lab.run()
    assert [s["title"] for s in lab.sent] == ["Watch broken: A"]


# ------------------------------------------------------------ message size


@pytest.mark.parametrize("channel", ["ntfy", "telegram"])
def test_long_message_is_cut_by_bytes_and_says_so(monkeypatch, channel):
    posts = []

    def post(url, json=None, **kwargs):
        posts.append(json)
        return reply()

    monkeypatch.setattr("requests.post", post)
    for name in ("NTFY_TOPIC", "NTFY_SERVER", "NTFY_TOKEN", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):
        monkeypatch.delenv(name, raising=False)
    if channel == "ntfy":
        monkeypatch.setenv("NTFY_TOPIC", "t")
    else:
        monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "b")
        monkeypatch.setenv("TELEGRAM_CHAT_ID", "1")
    notify("Changed", "\n".join(f"価格 {i}" for i in range(2000)), "https://site.test/click")
    text = posts[0].get("message") or posts[0]["text"]
    assert len(text.encode("utf-8")) <= 4096  # ntfy turns anything longer into a file
    assert "価格 0\n" in text
    assert "message cut" in text
    if channel == "telegram":
        assert text.endswith("https://site.test/click")


def test_cut_message_keeps_the_start_of_one_huge_new_line(monkeypatch):
    posts = []
    monkeypatch.setattr("requests.post", lambda url, json=None, **kwargs: posts.append(json) or reply())
    monkeypatch.setenv("NTFY_TOPIC", "t")
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    notify("Changed", "-Sold out\n+In stock " + "x" * 9000, None)
    assert "+In stock" in posts[0]["message"]


def test_short_message_is_sent_unchanged(monkeypatch):
    posts = []
    monkeypatch.setattr("requests.post", lambda url, json=None, **kwargs: posts.append(json) or reply())
    monkeypatch.setenv("NTFY_TOPIC", "t")
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    notify("Changed", "small\nchange", None)
    assert posts[0]["message"] == "small\nchange"


# ------------------------------------------------------------ files written on Windows


@pytest.mark.parametrize(
    "raw",
    [
        codecs.BOM_UTF16_LE + "NTFY_TOPIC=abc\r\n".encode("utf-16-le"),  # PowerShell 5: echo ... > .env
        codecs.BOM_UTF8 + b"NTFY_TOPIC=abc\r\n",
        b"export NTFY_TOPIC=abc\n",
        b"NTFY_TOPIC=abc  # my topic\n",
        b"# caf\xe9\nNTFY_TOPIC='abc'\n",
        b"NTFY_TOPIC='abc'  # it's mine\n",
    ],
    ids=["utf-16", "utf-8 bom", "export", "comment", "not utf-8", "comment after quotes"],
)
def test_dotenv_written_by_common_tools(tmp_path, raw):
    path = tmp_path / ".env"
    path.write_bytes(raw)
    env = {}
    load_dotenv(path, env)
    assert env == {"NTFY_TOPIC": "abc"}


def test_dotenv_keeps_a_hash_inside_a_value(tmp_path):
    path = tmp_path / ".env"
    path.write_text("NTFY_TOKEN=a#b\nQUOTED='c # d'\n", encoding="utf-8")
    env = {}
    load_dotenv(path, env)
    assert env == {"NTFY_TOKEN": "a#b", "QUOTED": "c # d"}


def test_utf16_watches_file_loads(tmp_path):
    path = tmp_path / "watches.yml"
    text = f"watches:\n  - name: A\n    url: '{URL}'\n"
    path.write_bytes(codecs.BOM_UTF16_LE + text.encode("utf-16-le"))
    assert load_watches(path)[0]["name"] == "A"


def test_watches_file_that_is_not_utf8_is_a_config_error(tmp_path):
    path = tmp_path / "watches.yml"
    path.write_bytes(b"watches:\n  - name: caf\xe9\n    url: 'https://site.test/'\n")
    with pytest.raises(ConfigError, match="UTF-8"):
        load_watches(path)


def test_watches_path_that_is_a_folder_is_a_config_error(tmp_path):
    with pytest.raises(ConfigError):
        load_watches(tmp_path)


def test_mixed_type_unknown_keys_are_a_config_error(tmp_path):
    path = tmp_path / "watches.yml"
    path.write_text(f"watches:\n  - name: A\n    url: '{URL}'\n    on: 1\n    foo: 2\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="unknown key"):
        load_watches(path)


@pytest.mark.parametrize("url", ["https://", "http://[bad", "http://exa mple.com/"])
def test_url_without_a_usable_host_is_rejected_before_any_request(lab, url):
    rc, out = lab.run(url=url)
    assert rc == 2
    assert "url" in out.lower()
    rc, out = lab.check(url)
    assert rc == 2
    assert "url" in out.lower()
    assert lab.hits == []


def test_empty_watches_file_says_there_is_nothing_to_check(lab):
    path = lab.dir / "watches.yml"
    path.write_text("watches:\n", encoding="utf-8")
    rc, out = lab.cli("run", "--watches", path, "--state", lab.dir / "state.json")
    assert rc == 0
    assert "no watches" in out


# ------------------------------------------------------------ check-url


def test_check_url_bad_selector_is_refused_before_any_request(lab):
    rc, out = lab.check(URL, "--selector", "div[[")
    assert rc == 2
    assert "selector" in out
    assert lab.hits == []


def test_check_url_does_not_blame_robots_txt_for_a_network_error(lab):
    lab.pages["https://site.test/robots.txt"] = requests.ConnectionError("name not resolved")
    rc, out = lab.check()
    assert rc == 1
    assert "robots.txt: unavailable" in out
    assert "disallow" not in out


@pytest.mark.parametrize("status", [401, 403])
def test_check_url_still_calls_a_refused_robots_txt_disallowed(lab, status):
    lab.pages["https://site.test/robots.txt"] = reply(status=status)
    rc, out = lab.check()
    assert rc == 0
    assert "robots.txt: disallowed" in out


def test_check_url_browser_never_shows_the_plain_cached_copy(lab, monkeypatch):
    seen = []

    def fake_fetch(watch, rules):
        seen.append(watch["browser"])
        return f"<body><p>browser={watch['browser']}</p></body>", 200

    monkeypatch.setattr(cli, "fetch_page", fake_fetch)
    lab.check()
    _rc, out = lab.check(URL, "--browser")
    assert "browser=False" not in out
    assert "waiting" in out  # same site, so the second request is paced
    lab.clock.advance(301)
    _rc, out = lab.check(URL, "--browser")
    assert "browser=True" in out
    assert seen == [False, True]


def test_check_url_says_when_there_is_more_text(lab):
    lab.pages[URL] = reply("<body>" + "".join(f"<p>row {i}</p>" for i in range(100)) + "</body>")
    _rc, out = lab.check()
    assert "row 39\n" in out
    assert "row 40" not in out
    assert "60 more lines" in out


def test_page_without_text_points_to_browser_mode(lab):
    lab.pages[URL] = reply("<body><div id='root'></div><script>render()</script></body>")
    _rc, out = lab.check()
    assert "no text" in out
    assert "browser" in out
    lab.clock.advance(400)
    _rc, out = lab.run()
    assert "no text" in out
    assert "browser" in out


def test_check_url_redirect_to_a_paced_host_says_waiting(lab):
    lab.pages[URL] = reply(status=302, Location="https://www.site.test/page")
    lab.pages["https://www.site.test/page"] = reply("<body>x</body>")
    lab.check("https://www.site.test/page")
    rc, out = lab.check()
    assert rc == 0
    assert "waiting" in out
    assert "network error" not in out


# ------------------------------------------------------------ baseline tells the truth


def test_baseline_warns_when_the_awaited_text_is_already_there(lab):
    lab.pages[URL] = reply("<body><p>Email me when in stock</p></body>")
    _rc, out = lab.run("    alert_when_appears: 'in stock'\n", args=["--dry-run"])
    assert "already" in out


def test_baseline_warns_when_the_text_to_lose_is_not_there(lab):
    lab.pages[URL] = reply("<body><p>Buy now</p></body>")
    _rc, out = lab.run("    alert_when_gone: 'sold out'\n")
    assert "not on the page" in out


def test_baseline_says_how_many_links_match(lab):
    lab.pages[URL] = reply("<body><a href='/1'>job 1</a><a href='/2'>job 2</a><a href='/x'>x</a></body>")
    _rc, out = lab.run("    new_links: 'job'\n")
    assert "2 matching links" in out


# ------------------------------------------------------------ the loop


def loop(lab, monkeypatch, on_sleep):
    path = lab.dir / "watches.yml"
    good = f"watches:\n  - name: A\n    url: '{URL}'\n"
    path.write_text(good, encoding="utf-8")
    rounds = []

    def sleep(seconds):
        rounds.append(seconds)
        lab.clock.advance(300)
        on_sleep(len(rounds), path, good)

    monkeypatch.setattr("time.sleep", sleep)
    rc, out = lab.cli("run", "--watches", path, "--state", lab.dir / "state.json", "--every", "300")
    return rc, out, rounds


def test_loop_survives_a_half_saved_watches_file_and_ctrl_c_is_quiet(lab, monkeypatch):
    lab.pages[URL] = reply("<body>a</body>")

    def on_sleep(count, path, good):
        if count == 1:
            path.write_text("watches: [", encoding="utf-8")
        elif count == 2:
            path.write_text(good, encoding="utf-8")
        elif count == 3:
            raise KeyboardInterrupt

    rc, out, rounds = loop(lab, monkeypatch, on_sleep)
    assert rc == 130
    assert len(rounds) == 3
    assert "config error" in out
    assert "A: no change" in out


def test_loop_survives_a_state_file_that_is_locked_for_a_moment(lab, monkeypatch):
    """On Windows a virus scanner or backup can hold state.json for a second."""
    lab.pages[URL] = reply("<body>a</body>")
    real_save, locked = cli.save_state, [False]

    def save(path, state):
        if locked[0]:
            raise PermissionError("state.json is in use")
        real_save(path, state)

    monkeypatch.setattr(cli, "save_state", save)

    def on_sleep(count, path, good):
        locked[0] = count == 1
        if count == 3:
            raise KeyboardInterrupt

    rc, out, rounds = loop(lab, monkeypatch, on_sleep)
    assert rc == 130
    assert len(rounds) == 3
    assert "state.json is in use" in out


def test_loop_with_a_bad_file_at_the_start_still_exits_2(lab):
    path = lab.dir / "watches.yml"
    path.write_text("watches: [", encoding="utf-8")
    rc, _out = lab.cli("run", "--watches", path, "--state", lab.dir / "s.json", "--every", "300")
    assert rc == 2


# ------------------------------------------------------------ rules


def test_sitemap_line_does_not_end_a_robots_group():
    """RFC 9309 2.2.4: other records must not interfere with the groups."""
    text = "User-agent: *\nSitemap: https://site.test/s.xml\nUser-agent: other\nDisallow: /\n"
    assert _match_robots(text, URL)[0] is False


def test_crawl_delay_still_ends_a_group():
    text = "User-agent: other\nCrawl-delay: 10\nUser-agent: *\nDisallow: /private\n"
    assert _match_robots(text, URL)[2] is None


def test_infinite_crawl_delay_is_ignored(lab):
    lab.pages["https://site.test/robots.txt"] = reply("User-agent: *\nCrawl-delay: inf\n")
    lab.pages[URL] = reply("<body>x</body>")
    lab.run()
    rc, out = lab.run()
    assert rc == 0, out
    assert "A: no change" in out


def test_redirect_there_and_back_is_one_page_fetch(lab):
    """a -> b -> a: the hosts of this fetch were already contacted by it, so it may finish."""
    lab.pages[URL] = reply(status=302, Location="https://consent.test/ok")
    lab.pages["https://consent.test/ok"] = reply(status=302, Location="https://site.test/final")
    lab.pages["https://site.test/final"] = reply("<body>x</body>")
    rc, out = lab.run()
    assert rc == 0
    assert "baseline saved" in out


def test_block_after_a_redirect_pauses_the_host_that_sent_it(lab):
    lab.pages[URL] = reply(status=302, Location="https://b.test/page")
    lab.pages["https://b.test/page"] = reply(status=429, **{"Retry-After": "7200"})
    start = lab.clock.now
    lab.run()
    hosts = lab.state()["hosts"]
    assert hosts["b.test"]["backoff_until"] >= start + 7200
    assert hosts["site.test"]["backoff_until"] >= start + 7200


# ------------------------------------------------------------ browser mode


class BrowserPage:
    """Just enough of a Playwright page: one sub-request, then the content."""

    url = URL
    route_to_try = None

    def route(self, pattern, handler):
        self.handler = handler

    def goto(self, url, **kwargs):
        if self.route_to_try is not None:
            self.handler(self.route_to_try)
        return types.SimpleNamespace(status=200, headers={})

    def title(self):
        return "Example"

    def content(self):
        return "<body><p>rendered</p></body>"

    def wait_for_load_state(self, state, timeout=None):
        pass

    def wait_for_selector(self, selector, timeout=None, **kwargs):
        raise Exception("Page.wait_for_selector: Timeout 30000ms exceeded.")


def use_browser(monkeypatch, page):
    class Browser:
        def new_page(self, **kwargs):
            return page

        def close(self):
            pass

    class Playwright:
        class chromium:
            @staticmethod
            def launch():
                return Browser()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    install_fake_playwright(monkeypatch, Playwright)


def test_browser_one_dead_script_does_not_fail_the_page(lab, monkeypatch):
    class Dead:
        aborted = False

        class request:
            url = "https://site.test/tracker.js"
            resource_type = "script"

        def fetch(self, **kwargs):
            raise Exception("Route.fetch: socket hang up (ECONNRESET)")

        def abort(self, *args):
            self.aborted = True

    page = BrowserPage()
    page.route_to_try = Dead()
    use_browser(monkeypatch, page)
    lab.pages[URL] = reply("<body>plain</body>")
    html, status = fetch_page({"name": "A", "url": URL, "browser": True}, Rules({}, clock=lab.clock))
    assert "rendered" in html
    assert status == 200
    assert page.route_to_try.aborted is True


def test_browser_missing_selector_gives_the_selector_message(lab, monkeypatch):
    use_browser(monkeypatch, BrowserPage())
    lab.pages[URL] = reply("<body>plain</body>")
    rc, out = lab.check(URL, "--browser", "--selector", "#nope")
    assert rc == 1
    assert "matched nothing" in out
    assert "network error" not in out
