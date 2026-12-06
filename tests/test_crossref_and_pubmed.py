"""Offline fixture tests for Crossref, PubMed, and OpenAlex quota protection."""

from __future__ import annotations

import base64

import httpx
import pytest

from prism_search.contracts import DiscoveryMode, ErrorCode, PrismError
from prism_search.providers import (
    CrossrefProvider,
    OpenAlexProvider,
    ProviderQuery,
    PubMedProvider,
)
from prism_search.providers.gnews import try_decode_gnews_url
from prism_search.regions import load_region_pack


def test_crossref_provider_jats_and_date_parts():
    us = load_region_pack("us")
    pq = ProviderQuery(query="bloom filter", region=us, langs=["en"], limit=5)
    payload = {
        "status": "ok",
        "message": {
            "items": [
                {
                    "DOI": "10.1145/362686.362692",
                    "URL": "https://dl.acm.org/doi/10.1145/362686.362692",
                    "title": ["Space/time trade-offs in hash coding with allowable errors"],
                    "published": {"date-parts": [[1970, 7]]},
                    "abstract": "<jats:p>A probabilistic <jats:italic>set</jats:italic> test.</jats:p>",
                    "container-title": ["Communications of the ACM"],
                },
                {
                    "DOI": "10.1000/test-doi",
                    "title": ["DOI fallback only"],
                    "issued": {"date-parts": [[2026]]},
                },
            ]
        },
    }

    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.crossref.org"
        return httpx.Response(200, json=payload)

    import asyncio

    async def _run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await CrossrefProvider(client=client).search(pq)

    res = asyncio.run(_run())
    assert res.provider == "crossref"
    assert len(res.hits) == 2
    assert res.hits[0].url == "https://dl.acm.org/doi/10.1145/362686.362692"
    assert res.hits[0].published_at == "1970-07-01"
    assert res.hits[0].snippet == "A probabilistic set test."
    assert res.hits[1].url == "https://doi.org/10.1000/test-doi"
    assert res.hits[1].published_at == "2026-01-01"


def test_pubmed_provider_two_step_and_empty_short_circuit():
    us = load_region_pack("us")
    pq = ProviderQuery(query="restless legs syndrome", region=us, langs=["en"], limit=3)
    calls: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path.endswith("esearch.fcgi"):
            return httpx.Response(200, json={"esearchresult": {"idlist": ["123456", "789012"]}})
        return httpx.Response(
            200,
            json={
                "result": {
                    "uids": ["123456", "789012"],
                    "123456": {
                        "title": "Restless legs syndrome pathophysiology.",
                        "fulljournalname": "Sleep Medicine",
                        "pubdate": "2026 Jan",
                    },
                    "789012": {
                        "title": "Dopamine dysfunction in RLS.",
                        "source": "Neurology",
                        "pubdate": "2025 Dec",
                    },
                }
            },
        )

    import asyncio

    async def _run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await PubMedProvider(client=client).search(pq)

    res = asyncio.run(_run())
    assert len(calls) == 2
    assert len(res.hits) == 2
    assert res.hits[0].url == "https://pubmed.ncbi.nlm.nih.gov/123456/"
    assert res.hits[0].snippet == "Sleep Medicine"


def test_pubmed_empty_returns_without_esummary():
    us = load_region_pack("us")
    pq = ProviderQuery(query="no_such_medical_topic_xyz", region=us, langs=["en"], limit=3)
    calls: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(200, json={"esearchresult": {"idlist": []}})

    import asyncio

    async def _run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await PubMedProvider(client=client).search(pq)

    res = asyncio.run(_run())
    assert len(calls) == 1
    assert res.hits == []


def test_openalex_anonymous_never_burns_semantic_quota(monkeypatch):
    monkeypatch.delenv("OPENALEX_API_KEY", raising=False)
    us = load_region_pack("us")
    pq = ProviderQuery(
        query="probabilistic data structure",
        region=us,
        langs=["en"],
        limit=3,
        discovery_mode=DiscoveryMode.FUZZY_VOCAB,
    )
    seen_params = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen_params.append(dict(request.url.params))
        return httpx.Response(200, json={"results": []})

    import asyncio

    async def _run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await OpenAlexProvider(client=client).search(pq)

    asyncio.run(_run())
    assert "search" in seen_params[0]
    assert "search.semantic" not in seen_params[0]


def test_try_decode_gnews_url_legacy_vs_encrypted():
    raw_pb = b"\x08\x13\x22\x1bhttps://example.org/post-42\xd2\x01\x00"
    legacy_token = base64.urlsafe_b64encode(raw_pb).decode("ascii").rstrip("=")
    assert (
        try_decode_gnews_url(f"https://news.google.com/rss/articles/{legacy_token}?oc=5")
        == "https://example.org/post-42"
    )
    assert try_decode_gnews_url("https://news.google.com/rss/articles/AU_yqLOpaqueBytes99") is None
    with pytest.raises(PrismError) as exc_info:
        raise PrismError(ErrorCode.BAD_INPUT, "check")
    assert exc_info.value.code == ErrorCode.BAD_INPUT
