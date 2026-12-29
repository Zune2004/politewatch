import unittest
from pathlib import Path
from shutil import rmtree
from uuid import uuid4
from unittest.mock import patch

from requests import Response
from politewatch.cli import main


class SiteTest(unittest.TestCase):
    def test_idn_spellings_share_pacing(self):
        origin = "https://xn--bcher-kva.test"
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
                response._content = b"User-agent: *\nAllow: /"
            return response

        folder = Path(__file__).parent / uuid4().hex
        folder.mkdir()
        self.addCleanup(rmtree, folder)
        with patch("requests.adapters.HTTPAdapter.send", serve):
            def check(url, seconds=0):
                return main(["check-url", url, "--state", str(folder / "state.json")],
                            clock=lambda: 1800000000 + seconds)

            check("https://b\u00fccher.test/a")
            check(origin + "/b", 10)
            print("GET", calls)
            self.assertEqual(calls, [robots, origin + "/a"])


if __name__ == "__main__":
    unittest.main()
