import unittest
from pathlib import Path
from shutil import rmtree
from uuid import uuid4
from unittest.mock import patch

from requests import Response
from politewatch.cli import main


class SiteTest(unittest.TestCase):
    def test_wildcard_consumes_leading_star_and_suffix(self):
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
            if url == robots:
                response._content = b"\xef\xbb\xbfUser-agent: Other\nUser-agent: politewatch\nDisallow: /search?q=*$ # all searches\nCrawl-delay: 900"
            return response

        folder = Path(__file__).parent / uuid4().hex
        folder.mkdir()
        self.addCleanup(rmtree, folder)
        with patch("requests.adapters.HTTPAdapter.send", serve):
            def check(url, seconds=0):
                return main(["check-url", url, "--state", str(folder / "state.json")],
                            clock=lambda: 1800000000 + seconds)

            check(origin + "/search?q=*books")
            print("GET", calls)
            self.assertEqual(calls, [robots])


if __name__ == "__main__":
    unittest.main()
