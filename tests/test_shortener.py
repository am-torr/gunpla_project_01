"""Offline checks for the shortener chain; never load real dotenv or reach a network."""
import asyncio
import importlib.util
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
from urllib.parse import parse_qs

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
LONG = "https://www.hlj.com/item-x?aff=1&name=a%20b"
DOMAIN = "https://go.example.test"
SHORT = DOMAIN + "/abc"
TINY = "https://tinyurl.com/xyz"
SECRET = "test-only-signature"


@pytest.fixture
def run(monkeypatch):
    def _run(handler, **overrides):
        values = dict(ENABLE_SHORTENER=True, YOURLS_DOMAIN_URL=DOMAIN, YOURLS_API_URL="",
                      YOURLS_SIGNATURE=SECRET)
        values.update(overrides)
        package = ModuleType("shortener_under_test")
        package.__path__ = []
        config = ModuleType("shortener_under_test.config")
        config.settings = SimpleNamespace(**values)
        monkeypatch.setitem(sys.modules, "shortener_under_test", package)
        monkeypatch.setitem(sys.modules, "shortener_under_test.config", config)
        spec = importlib.util.spec_from_file_location(
            "shortener_under_test.shortener", ROOT / "scripts/lowstock_agent/shortener.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        seen = []

        def record(request):
            seen.append(request)
            return handler(request)

        real_client = httpx.AsyncClient
        monkeypatch.setattr(module.httpx, "AsyncClient",
                            lambda **kw: real_client(transport=httpx.MockTransport(record), **kw))
        try:
            return asyncio.run(module.shorten(LONG)), seen
        finally:
            monkeypatch.setattr(module.httpx, "AsyncClient", real_client)
    return _run


def respond(api=None, public=None, tiny=None):
    def handler(request):
        if request.url.host == "tinyurl.com":
            return tiny or httpx.Response(200, text=TINY)
        if request.url.path == "/yourls-api.php":
            return api or httpx.Response(200, json={"shorturl": SHORT})
        return public or httpx.Response(301, headers={"location": LONG})
    return handler


def test_yourls_is_first_and_signature_stays_out_of_the_url(run):
    link, seen = run(respond())
    assert link == SHORT
    assert [r.url.host for r in seen] == ["go.example.test", "go.example.test"]
    assert parse_qs(seen[0].content.decode())["signature"] == [SECRET]
    assert all(SECRET not in str(r.url) for r in seen)


def test_existing_link_returned_with_http_400_is_reused(run):
    api = httpx.Response(400, json={"status": "fail", "code": "error:url", "shorturl": SHORT})
    assert run(respond(api=api))[0] == SHORT


@pytest.mark.parametrize("public", [
    httpx.Response(530),
    httpx.Response(200, text="parked"),
    httpx.Response(301, headers={"location": "https://elsewhere.test/"}),
])
def test_link_that_does_not_open_publicly_is_never_used(run, public):
    assert run(respond(public=public))[0] == TINY


@pytest.mark.parametrize("api", [
    httpx.Response(403, json={"message": "Please log in"}),
    httpx.Response(502, text="not json"),
    httpx.Response(200, json={"shorturl": "http://localhost/abc"}),
])
def test_bad_api_answer_falls_back(run, api):
    assert run(respond(api=api))[0] == TINY


def test_unconfigured_yourls_is_skipped(run):
    link, seen = run(respond(), YOURLS_SIGNATURE="")
    assert link == TINY and [r.url.host for r in seen] == ["tinyurl.com"]


def test_internal_api_address_still_checks_the_public_link(run):
    link, seen = run(respond(), YOURLS_API_URL="http://yourls:8080/yourls-api.php")
    assert link == SHORT and [r.url.host for r in seen] == ["yourls", "go.example.test"]


def test_everything_down_returns_the_original_and_hides_the_signature(run, capsys):
    def down(request):
        raise httpx.ConnectError(f"refused {SECRET}")
    assert run(down)[0] == LONG
    assert SECRET not in capsys.readouterr().out


def test_disabled_makes_no_request(run):
    link, seen = run(respond(), ENABLE_SHORTENER=False)
    assert link == LONG and seen == []


def test_bitly_is_gone():
    for name in ("shortener.py", "config.py"):
        assert "bitly" not in (ROOT / "scripts/lowstock_agent" / name).read_text("utf-8").lower()
