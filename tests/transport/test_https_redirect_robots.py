import unittest
from pathlib import Path
from shutil import rmtree
from uuid import uuid4
from unittest.mock import patch

from requests import Response
from politewatch.cli import main


class SiteTest(unittest.TestCase):
    def test_https_redirect_obeys_https_robots(self):
        origin = "https://site.test"
        robots = origin + "/robots.txt"
        calls = []

        def serve(adapter, request, **kwargs):
            url = request.url
            calls.append(url)
            response = Response()
            response.url = url
            response.request = request
            response.status_code = 200
            response._content = b"Page contents"
            response._content_consumed = True
            if url == "http://site.test/robots.txt":
                response._content = b"User-agent: *\nAllow: /"
            elif url == "http://site.test/start":
                response.status_code = 301
                response.headers["Location"] = origin + "/private"
            elif url == robots:
                response._content = b"User-agent: *\nDisallow: /private"
            return response

        folder = Path(__file__).parent / uuid4().hex
        folder.mkdir()
        self.addCleanup(rmtree, folder)
        with patch("requests.adapters.HTTPAdapter.send", serve):
            def check(url, seconds=0):
                return main(["check-url", url, "--state", str(folder / "state.json")],
                            clock=lambda: 1800000000 + seconds)

            check("http://site.test/start")
            print("GET", calls)
            self.assertEqual(calls, ["http://site.test/robots.txt", "http://site.test/start", robots])


if __name__ == "__main__":
    unittest.main()
