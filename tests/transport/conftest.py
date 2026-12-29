"""These tests fake HTTPAdapter.send so Requests can prepare the real URL."""

import pytest
import requests


@pytest.fixture(autouse=True)
def prepared_requests(_no_network, monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError("a test tried to use the network")

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", blocked)
    monkeypatch.setattr(requests, "get", requests.api.get)
