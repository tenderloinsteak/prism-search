"""Operator-configured SearXNG routing and fixed-endpoint HTTP behaviour."""

import httpx
import pytest

from prism_search.contracts import Authority, DiscoveryMode, PrismError, Temporality
from prism_search.providers import ProviderQuery, build_providers, select_providers_for_axes
from prism_search.regions import load_region_pack
from prism_search.security import MAX_RESPONSE_BYTES


def test_optional_registration_and_explicit_source_selection(monkeypatch):
    monkeypatch.delenv("PRISM_SEARXNG_URL", raising=False)
    registry = build_providers()
    assert len(registry) == 17 and "searxng" not in registry
    monkeypatch.setenv("PRISM_SEARXNG_URL", "http://localhost:8080")
    registry = build_providers()
    assert len(registry) == 18
    args = dict(
        temporality=Temporality.LIVE_WINDOW,
        authority=Authority.BALANCED,
        discovery_mode=DiscoveryMode.KNOWN_VOCAB,
        available_names=set(registry),
    )
    assert select_providers_for_axes(load_region_pack("us"), **args)[0] == "searxng"
    assert select_providers_for_axes(
        load_region_pack("us"), explicit_sources=["wikipedia"], **args
    ) == ["wikipedia"]


@pytest.mark.parametrize(
    "base",
    [
        "file:///tmp/fixture",
        "http://u:p@localhost:8080",
        "https://search.example.org/?token=secret",
        "http://",
    ],
)
def test_setting_must_be_a_clean_http_base_url(monkeypatch, base):
    monkeypatch.setenv("PRISM_SEARXNG_URL", base)
    with pytest.raises(PrismError, match="PRISM_SEARXNG_URL") as exc:
        build_providers()
    assert base not in str(exc.value)


@pytest.mark.parametrize("suffix", ["/custom", "/custom/", "/custom/search"])
async def test_query_only_changes_query_parameters(monkeypatch, suffix):
    monkeypatch.setenv("PRISM_SEARXNG_URL", "http://localhost:8888" + suffix)

    def request(req):
        assert req.url.host == "localhost" and req.url.port == 8888
        assert req.url.path == "/custom/search"
        assert req.url.params["q"] == "https://different.example.org/"
        assert req.url.params["format"] == "json" and req.url.params["language"] == "ko"
        return httpx.Response(
            200,
            json={
                "results": [
                    {"url": "https://example.org/a?token=redact", "title": "A", "content": "Text"},
                    {"url": "https://example.org/a"},
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(request)) as client:
        source = build_providers(client)["searxng"]
        pq = ProviderQuery("https://different.example.org/", load_region_pack("kr"), ["ko"])
        result = await source.search(pq)
    assert [(h.url, h.snippet) for h in result.hits] == [("https://example.org/a", "Text")]


@pytest.mark.parametrize("status", [302, 403, 429, 200])
async def test_response_guards(monkeypatch, status):
    monkeypatch.setenv("PRISM_SEARXNG_URL", "https://search.example.org")
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(
            status,
            headers={"Location": "https://other.example.org"},
            content=b"x" * (MAX_RESPONSE_BYTES + 1) if status == 200 else b"",
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handle), follow_redirects=True
    ) as client:
        with pytest.raises(PrismError) as error:
            await build_providers(client)["searxng"].search(
                ProviderQuery("one", load_region_pack("us"), ["en"])
            )
    assert len(requests) == 1
    assert error.value.code.value == ("RATE_LIMITED" if status == 429 else "UPSTREAM_BROKEN")
