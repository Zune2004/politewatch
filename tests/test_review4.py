import json
from types import SimpleNamespace

import pytest

from politewatch.fetch import MAX_REDIRECTS, RobotsDisallowedError, fetch_page
from politewatch.rules import Rules, _match_robots, host_key
from test_review3 import URL, BrowserPage, Lab, reply, use_browser


@pytest.fixture
def lab(tmp_path, clock, monkeypatch, capsys):
    return Lab(tmp_path, clock, monkeypatch, capsys)


def seed_legacy(lab, text):
    (lab.dir / "state.json").write_text(
        json.dumps({"pages": {"A": {"text": text}}}), encoding="utf-8"
    )


@pytest.mark.parametrize("changed", [False, True])
def test_upgrade_truncated_keyword_baseline(lab, changed):
    prefix = "x" * 50_000
    text = ("In stock " + prefix if changed else prefix) + "\nIn stock"
    seed_legacy(lab, prefix)
    lab.pages[URL] = reply(f"<body>{text}</body>")

    rc, out = lab.run("    alert_when_appears: 'In stock'\n")
    assert rc == 0
    assert lab.state()["pages"]["A"]["text"] == text
    if changed:
        assert [alert["title"] for alert in lab.sent] == ["Changed: A"]
        assert lab.sent[0]["message"].splitlines()[0] == 'Now shows "In stock"'
    else:
        assert "A: no change\n" in out
        assert lab.sent == []
        lab.pages[URL] = reply(f"<body>{prefix}\nOut of stock</body>")
        assert lab.run("    alert_when_gone: 'In stock'\n")[0] == 0
        assert [alert["title"] for alert in lab.sent] == ["Changed: A"]


@pytest.mark.parametrize("long", [False, True], ids=["short", "truncated"])
@pytest.mark.parametrize("changed", [False, True])
def test_upgrade_latin1_baseline(lab, long, changed):
    old = "café " + ("x" * 50_000 if long else "old price")
    legacy = old.encode("utf-8").decode("latin-1")[:50_000]
    seed_legacy(lab, legacy)
    text = old.replace("café ", "café now ") if changed else old
    lab.pages[URL] = reply(
        f"<head><meta charset='utf-8'></head><body>{text}</body>", content_type="text/html"
    )

    rc, out = lab.run()
    assert rc == 0
    assert lab.state()["pages"]["A"]["text"] == text
    if changed:
        assert [alert["title"] for alert in lab.sent] == ["Changed: A"]
    else:
        assert "A: no change\n" in out
        assert lab.sent == []


def test_upgrade_does_not_hide_a_change_in_literal_mojibake_like_text(lab):
    seed_legacy(lab, "cafÃ©")
    lab.pages[URL] = reply("<body>cafÃ¨</body>")

    assert lab.run()[0] == 0
    assert lab.sent == [{"title": "Changed: A", "message": "-cafÃ©\n+cafÃ¨", "url": URL}]


def test_redirect_watch_and_direct_watch_take_turns(lab, monkeypatch):
    target = "https://b.test/redirected"
    direct = "https://b.test/direct"
    lab.pages[URL] = reply(status=302, Location=target)
    path = lab.dir / "watches.yml"
    path.write_text(
        f"watches:\n  - name: Direct\n    url: {direct}\n  - name: Redirect\n    url: {URL}\n",
        encoding="utf-8",
    )
    contacts = []

    def get(url, **kwargs):
        if url in (target, direct):
            contacts.append((url, lab.clock.now))
        return lab._get(url, **kwargs)

    monkeypatch.setattr("requests.get", get)
    for round_number in range(6):
        for url in (target, direct):
            lab.pages[url] = reply(f"<body>Round {round_number}</body>")
        assert lab.cli("run", "--watches", path, "--state", lab.dir / "state.json")[0] == 0
        if round_number == 1:
            assert {name: page["text"] for name, page in lab.state()["pages"].items()} == {
                "Direct": "Round 0", "Redirect": "Round 1",
            }
        lab.clock.advance(300)

    assert [alert["title"] for alert in lab.sent] == ["Changed: Direct", "Changed: Redirect"] * 2
    assert [url for url, _ in contacts] == [direct, target] * 3
    assert all(later[1] - earlier[1] >= 299 for earlier, later in zip(contacts, contacts[1:]))


class ChainRoute:
    def __init__(self, url, responses, navigation=False):
        self.request = SimpleNamespace(
            url=url, resource_type="document" if navigation else "script",
            is_navigation_request=lambda: navigation,
        )
        self.responses = responses
        self.hits = []
        self.aborted = False
        self.fulfilled = None

    def fetch(self, *, url=None, max_redirects):
        assert max_redirects == 0
        target = url or self.request.url
        self.hits.append(target)
        return self.responses[target]

    def abort(self):
        self.aborted = True

    def fulfill(self, **kwargs):
        self.fulfilled = kwargs


def browser_response(location=None):
    return SimpleNamespace(status=302 if location is not None else 200,
                           headers={"location": location} if location is not None else {})


def run_route(lab, monkeypatch, route, state=None, **watch_options):
    lab.pages[URL] = reply("<body>plain</body>")
    page = BrowserPage()
    page.route_to_try = route
    use_browser(monkeypatch, page)
    rules = Rules({} if state is None else state, clock=lab.clock)
    assert fetch_page({"name": "A", "url": URL, "browser": True, **watch_options}, rules)[1] == 200


def test_browser_checks_robots_at_each_redirect_hop(lab, monkeypatch):
    first, second, private = "https://site.test/a.js", "https://b.test/b.js", "https://b.test/private/c.js"
    lab.pages["https://b.test/robots.txt"] = reply("User-agent: *\nDisallow: /private/\n")
    route = ChainRoute(first, {first: browser_response(second), second: browser_response(private)})
    state = {}

    run_route(lab, monkeypatch, route, state, i_have_permission="site.test only")

    assert route.hits == [first, second]
    assert route.aborted and route.fulfilled is None
    assert state["hosts"]["site.test"]["last_permission_fetch"] == lab.clock.now
    assert "last_fetch" not in state["hosts"]["site.test"]
    assert state["hosts"]["b.test"]["last_fetch"] == lab.clock.now


@pytest.mark.parametrize("navigation", [False, True], ids=["subrequest", "navigation"])
def test_browser_follows_allowed_chain(lab, monkeypatch, navigation):
    first, second, final = ("https://site.test/" + path for path in ("a", "b", "sub/c"))
    response = browser_response()
    route = ChainRoute(first, {first: browser_response("/b"), second: browser_response("/sub/c"),
                               final: response}, navigation=navigation)

    run_route(lab, monkeypatch, route)

    assert route.hits == [first, second, final]
    assert not route.aborted
    if navigation:
        assert route.fulfilled == {"status": 302, "headers": {"location": final}}
    else:
        assert route.fulfilled == {"response": response}


@pytest.mark.parametrize("iframe", [False, True], ids=["main", "iframe"])
def test_only_a_refused_main_page_fails_the_watch(lab, monkeypatch, iframe):
    class Page(BrowserPage):
        def goto(self, url, **kwargs):
            result = super().goto(url, **kwargs)
            if not iframe:
                raise RuntimeError("Page.goto: net::ERR_FAILED")
            return result

    private = "https://site.test/private/x"
    lab.pages["https://site.test/robots.txt"] = reply("User-agent: *\nDisallow: /private/\n")
    lab.pages[URL] = reply("<body>plain</body>")
    route = ChainRoute(URL, {URL: browser_response(private)}, navigation=True)
    route.request.frame = SimpleNamespace(parent_frame=object() if iframe else None)
    page = Page()
    page.route_to_try = route
    use_browser(monkeypatch, page)
    watch = {"name": "A", "url": URL, "browser": True}
    if iframe:
        assert fetch_page(watch, Rules({}, clock=lab.clock))[1] == 200
    else:
        with pytest.raises(RobotsDisallowedError):
            fetch_page(watch, Rules({}, clock=lab.clock))
    assert route.aborted and route.hits == [URL]


@pytest.mark.parametrize(
    "extra,target,followed",
    [
        ({"method": "POST"}, "https://site.test/b", False),
        ({"headers": {"authorization": "x"}}, "https://b.test/b", False),
        ({"headers": {"authorization": "x"}}, "https://site.test/b", True),
    ],
    ids=["post", "auth-other-host", "auth-same-host"],
)
def test_browser_does_not_repeat_a_post_or_credentials_on_redirect(lab, monkeypatch, extra, target, followed):
    first = "https://site.test/a"
    route = ChainRoute(first, {first: browser_response(target), target: browser_response()})
    vars(route.request).update(extra)

    run_route(lab, monkeypatch, route)

    assert route.hits == ([first, target] if followed else [first])
    assert route.aborted is not followed


def test_browser_aborts_redirect_chain_at_limit(lab, monkeypatch):
    urls = [f"https://site.test/r{i}" for i in range(MAX_REDIRECTS + 2)]
    route = ChainRoute(urls[0], {url: browser_response(next_url) for url, next_url in zip(urls, urls[1:])})

    run_route(lab, monkeypatch, route)

    assert route.hits == urls[:-1]
    assert route.aborted and route.fulfilled is None


@pytest.mark.parametrize("redirected", [False, True], ids=["initial", "redirect"])
def test_browser_aborts_host_backoff_even_with_permission(lab, monkeypatch, redirected):
    first, paused = "https://b.test/start", "https://site.test/a.js"
    route = ChainRoute(first if redirected else paused, {
        first: browser_response(paused), paused: browser_response(),
    })
    # The plain precheck uses the same host but the route handler must still obey its back-off.
    state = {"hosts": {"site.test": {"backoff_until": lab.clock.now + 600}}}

    run_route(lab, monkeypatch, route, state, i_have_permission="site.test only")

    assert route.hits == ([first] if redirected else [])
    assert route.aborted and route.fulfilled is None


@pytest.mark.parametrize(
    "url",
    ["https://site.test/public/../private/x?check=1", "https://site.test/public/%2e%2E/private/x?check=1", "https://site.test/public/../private/x;params?check=1"],
)
def test_robots_matches_normalized_path_query_and_parameters(lab, url):
    lab.pages["https://site.test/robots.txt"] = reply(
        "User-agent: *\nDisallow: /private/x*?check=1$\n"
    )
    rc, out = lab.check(url)
    assert rc == 0
    assert "robots.txt: disallowed - robots.txt from site.test says 'Disallow: /private/x*?check=1$'\n" in out
    assert lab.hits == ["https://site.test/robots.txt"]


def test_robots_rejects_an_unparseable_url():
    allowed, reason, _ = _match_robots("User-agent: *\nDisallow: /\n", "http://[bad")
    assert allowed is False
    assert reason == "cannot match robots.txt for invalid URL: 'http://[bad'"


def test_page_404_retry_after_pauses_host(lab):
    lab.pages[URL] = reply(status=404, **{"Retry-After": "1200"})

    assert lab.check()[0] == 1

    assert lab.state()["hosts"]["site.test"]["backoff_until"] == lab.clock.now + 1200
    lab.clock.advance(600)
    assert lab.check()[0] == 0
    assert lab.hits.count(URL) == 1


def test_robots_502_retry_after_delays_next_attempt(lab):
    robots_url = "https://site.test/robots.txt"
    lab.pages[robots_url] = reply(status=502, **{"Retry-After": "1200"})

    assert lab.check()[0] == 1
    lab.clock.advance(900)
    assert lab.check()[0] == 1
    assert lab.hits == [robots_url]
    lab.clock.advance(300)
    lab.pages[robots_url] = reply("User-agent: *\n")
    lab.pages[URL] = reply("<body>page</body>")
    assert lab.check()[0] == 0
    assert lab.hits == [robots_url, robots_url, URL]


@pytest.mark.parametrize("browser", [False, True], ids=["plain", "browser"])
def test_bad_redirect_location_is_reported_and_pacing_is_saved(lab, monkeypatch, browser):
    if browser:
        class FailedNavigation(BrowserPage):
            def goto(self, url, **kwargs):
                super().goto(url, **kwargs)
                if self.route_to_try.aborted:
                    raise RuntimeError("Page.goto: net::ERR_FAILED")

        page = FailedNavigation()
        route = ChainRoute(URL, {URL: browser_response("http://[bad")}, navigation=True)
        page.route_to_try = route
        use_browser(monkeypatch, page)
        lab.pages[URL] = reply("<body>plain</body>")
    else:
        lab.pages[URL] = reply(status=302, Location="http://[bad")

    rc, out = lab.check(URL, *(["--browser"] if browser else []))
    assert rc == 1
    assert "fetch failed: invalid redirect Location 'http://[bad'\n" in out
    assert lab.state()["hosts"]["site.test"]["last_fetch"] == lab.clock.now
    if browser:
        assert route.aborted and route.fulfilled is None


def test_requests_own_error_for_a_bad_location_is_reported(lab, monkeypatch):
    # The real requests.get raises this while it parses the Location header.
    robots_url = "https://site.test/robots.txt"

    def get(url, **kwargs):
        lab.hits.append(url)
        if url in broken:
            raise ValueError("Invalid IPv6 URL")
        return reply("User-agent: *\n")

    monkeypatch.setattr("requests.get", get)
    broken = {URL}
    rc, out = lab.check()
    assert rc == 1 and "fetch failed: request failed: Invalid IPv6 URL\n" in out
    assert lab.state()["hosts"]["site.test"]["last_fetch"] == lab.clock.now
    broken = {robots_url}
    lab.clock.advance(2 * 86400)
    lab.hits.clear()
    assert lab.check()[0] == 1
    assert lab.hits == [robots_url]


def test_empty_watches_preserves_saved_baselines(lab):
    lab.pages[URL] = reply("<body>Original text</body>")
    assert lab.run()[0] == 0
    path = lab.dir / "watches.yml"
    path.write_text("watches: []\n", encoding="utf-8")

    assert lab.cli("run", "--watches", path, "--state", lab.dir / "state.json")[0] == 0
    assert lab.state()["pages"]["A"]["text"] == "Original text"
    lab.pages[URL] = reply("<body>Updated text</body>")
    assert lab.run()[0] == 0
    assert lab.sent == [{"title": "Changed: A", "message": "-Original text\n+Updated text", "url": URL}]


def test_ipv6_robots_url_and_host_key(lab):
    url = "http://[::1]:8000/x"
    robots_url = "http://[::1]:8000/robots.txt"
    lab.pages[robots_url] = reply("User-agent: *\nDisallow: /x\n")

    assert host_key(url) == "[::1]:8000"
    assert host_key("https://[::1]:443/x") == "[::1]"
    rc, out = lab.check(url)
    assert rc == 0
    assert "robots.txt: disallowed - robots.txt from [::1]:8000 says 'Disallow: /x'\n" in out
    assert lab.hits == [robots_url]
