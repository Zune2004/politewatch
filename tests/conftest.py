import pytest

from helpers import Response


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    """Every test is offline unless it installs its own fake."""

    def blocked(*args, **kwargs):
        raise AssertionError("a test tried to use the network")

    monkeypatch.setattr("requests.get", blocked)
    monkeypatch.setattr("requests.post", blocked)


@pytest.fixture
def clock():
    from helpers import Clock

    return Clock()


@pytest.fixture
def allow_robots(monkeypatch):
    """robots.txt says 404, which means everything is allowed."""

    def get(url, **kwargs):
        return Response(404, "")

    monkeypatch.setattr("requests.get", get)
