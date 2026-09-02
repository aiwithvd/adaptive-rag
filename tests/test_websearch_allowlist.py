"""Allowlist enforcement in the web fetch path.

The allowlist is a safety property (see CONTEXT.md), so the redirect check is
tested directly: an allowlisted URL that 302s to an off-list host must be
dropped, and a same-host redirect must be kept with the final URL recorded.
"""

from __future__ import annotations

import sys
import types

import httpx
import pytest

# trafilatura is heavy and not needed to exercise the host check; stub it so
# these tests run without the full ingestion stack installed.
if "trafilatura" not in sys.modules:
    stub = types.ModuleType("trafilatura")
    stub.extract = lambda html, **_: html  # return the body verbatim
    sys.modules["trafilatura"] = stub

from app.services.websearch import WebSearchService  # noqa: E402

DOMAINS = ["regulator.example", "legislation.example"]


def _service_with_transport(handler) -> WebSearchService:
    """Build a cache-less service whose HTTP calls go through ``handler``."""
    svc = WebSearchService(cache=None)
    transport = httpx.MockTransport(handler)

    real_client = httpx.AsyncClient

    def patched_client(**kwargs):
        kwargs["transport"] = transport
        return real_client(**kwargs)

    httpx.AsyncClient = patched_client  # type: ignore[assignment]
    return svc


@pytest.fixture(autouse=True)
def _restore_httpx_client():
    original = httpx.AsyncClient
    yield
    httpx.AsyncClient = original  # type: ignore[assignment]


@pytest.mark.asyncio
async def test_redirect_to_off_allowlist_host_is_dropped():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "www.regulator.example":
            return httpx.Response(302, headers={"location": "https://evil.example/page"})
        return httpx.Response(200, text="<p>attacker content</p>")

    svc = _service_with_transport(handler)
    result = await svc._fetch_and_extract("https://www.regulator.example/start", DOMAINS)

    assert result is None


@pytest.mark.asyncio
async def test_same_host_redirect_is_kept_with_final_url():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/old":
            return httpx.Response(301, headers={"location": "https://www.regulator.example/new"})
        return httpx.Response(200, text="<p>real content</p>")

    svc = _service_with_transport(handler)
    result = await svc._fetch_and_extract("https://www.regulator.example/old", DOMAINS)

    assert result is not None
    final_url, text = result
    assert final_url == "https://www.regulator.example/new"
    assert "real content" in text


@pytest.mark.asyncio
async def test_subdomain_of_allowlisted_host_is_allowed():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<p>ok</p>")

    svc = _service_with_transport(handler)
    result = await svc._fetch_and_extract("https://www.legislation.example/x", DOMAINS)

    assert result is not None
    assert result[0] == "https://www.legislation.example/x"


def test_host_allowed_rejects_lookalike_domains():
    svc = WebSearchService(cache=None)
    assert svc._host_allowed("https://www.regulator.example/a", DOMAINS)
    assert not svc._host_allowed("https://regulator.example.evil.test/a", DOMAINS)
    assert not svc._host_allowed("https://notregulator.example/a", DOMAINS)
