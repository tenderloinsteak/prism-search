"""Offline URL/passage neighborhood searches through the public pipeline."""

import socket

import httpx
import pytest

from prism_search.contracts import ErrorCode, PrismError, SearchHit
from prism_search.embedder import PrismEmbedder
from prism_search.pipelines.similar import find_similar
from prism_search.providers.base import ProviderResult
from prism_search.store import PrismStore

SEED = "https://seed.example.com/atlas"
TOPIC = "https://maps.example.net/coordinate"
COPY = "https://mirror.example.org/copied"
EDITORIAL = "https://docs.project.io/grid"
DISCUSSION = "https://news.ycombinator.com/item?id=42"
RELATED = "https://fieldnotes.example.edu/survey"
SIBLING = "https://www.example.com/team"
SPA = "https://app.example.net/wall"
ALIASED = "https://other.example.net/go"


class Provider:
    def __init__(self, name, urls):
        self.name = name
        self.supports_terms = False
        self.urls = urls
        self.queries = []

    async def search(self, pq):
        self.queries.append(pq.query)
        return ProviderResult(
            provider=self.name,
            terms=[],
            hits=[
                SearchHit(
                    url=url,
                    provider=self.name,
                    rank=i,
                    extra={"discussion_url": url} if self.name == "hn_algolia" else {},
                )
                for i, url in enumerate(self.urls, 1)
            ],
        )


def page(title, body, links=()):
    anchors = " ".join(f'<a href="{url}">Further reading</a>' for url in links)
    return f"<html><head><title>{title}</title></head><body><article><h1>{title}</h1><p>{body}</p>{anchors}</article></body></html>"


@pytest.fixture
def pages(monkeypatch):
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
    )
    topical_page = page(
        "Coordinate transformations",
        "Map projections use a coordinate transform to translate longitude and latitude into planar coordinates. "
        "Navigators compensate for scale, angular distortion and meridian convergence in a projected grid. "
        * 4,
        [RELATED],
    )
    documents = {
        SEED + "/tool": page(
            "Cartonimbus", "An open map projection engine for cartography surveys.", [RELATED]
        ),
        SEED: page(
            "Atlas alternatives",
            "Cartography atlas with terrestrial topography and gridded maps.",
            [EDITORIAL, SIBLING, SPA],
        ),
        EDITORIAL: page(
            "Gridded atlas data",
            "Reproducible national map tiles and coordinate reference systems for an open geospatial atlas.",
        ),
        DISCUSSION: page(
            "A discussion of maps",
            "Which map software can render contour lines at high latitudes and calculate curvature?",
            [RELATED, SEED],
        ),
        RELATED: page(
            "Cartography sampling",
            "Map projection field surveys collect slope measurements and benchmarks to reconstruct the landscape elevation.",
        ),
        TOPIC: topical_page,
        COPY: topical_page,
        SPA: '<html><div id="root"></div><noscript>Enable JavaScript</noscript></html>',
        "https://zoning.example.net/plots": page(
            "Building permits", "Town zoning ordinances regulate setbacks and lot sizes."
        ),
        SIBLING: page("Related site", "A separate team from the same organization."),
    }
    requests = []

    def respond(request):
        url = str(request.url.copy_with(host=request.headers["host"]))
        requests.append(url)
        if url == ALIASED:
            return httpx.Response(302, headers={"location": SIBLING})
        return httpx.Response(
            200, text=documents[url], headers={"content-type": "text/html; charset=utf-8"}
        )

    return httpx.MockTransport(respond), requests


async def test_url_neighborhood_uses_all_signals_and_retains_full_evidence(pages):
    transport, requests = pages
    topical = Provider("bing_web", [TOPIC, COPY, ALIASED, SEED, "https://zoning.example.net/plots"])
    hn = Provider("hn_algolia", [DISCUSSION])
    async with httpx.AsyncClient(transport=transport) as client:
        with PrismStore(ephemeral=True) as store:
            kwargs = dict(
                store=store,
                region="us",
                exclude_same_domain=True,
                max_results=6,
                embedder=PrismEmbedder(force_lexical=True),
                client=client,
                providers={p.name: p for p in (topical, hn)},
            )
            result = await find_similar(
                f"{SEED}?token=hidden#fragment", focus="map atlas", **kwargs
            )
            assert result.ok
            assert hn.queries == [SEED]
            assert "map atlas" in topical.queries[0]
            assert result.coverage.pages_js_required == 1
            assert result.next_hops["filtered_unrelated_count"] == 1
            assert result.saturation_diagnosis.filtered_duplicate_count == 1
            urls = {r.final_url for r in result.results}
            assert {EDITORIAL, RELATED, DISCUSSION} <= urls
            assert len({TOPIC, COPY} & urls) == 1
            assert urls.isdisjoint({SEED, SIBLING, ALIASED, SPA})
            assert requests.count(DISCUSSION) == 1
            assert all("hidden" not in u and "#" not in u for u in requests)
            by_url = {r.final_url: r for r in result.results}
            assert by_url[EDITORIAL].derived_scores["editorial_link"] == 1
            assert by_url[RELATED].derived_scores["discussion_link"] == 1
            assert result.evidence_id.startswith("ev_")
            bundle = store.get_evidence(result.evidence_id)["payload"]
            assert bundle["rejected"] == [{"url": SPA, "code": "JS_REQUIRED"}]
            retained = max(bundle["results"], key=lambda row: len(row["excerpt"]))
            assert len(retained["excerpt"]) > len(by_url[retained["final_url"]].excerpt)
            for row in result.results:
                doc = store.get_cached_document(row.url)
                start, end = row.char_span
                assert doc.content_text[start:end] == row.excerpt
                assert row.content_sha256 == doc.content_sha256
                assert "mmr" in row.derived_scores
            again = await find_similar(SEED, focus="map atlas", **kwargs)
            assert again.coverage.cache_hits >= 5
            assert again.coverage.pages_fetched == 0


async def test_text_neighborhood_mines_verified_topical_outlinks(pages):
    transport, requests = pages
    topical = Provider("bing_web", [TOPIC])
    hn = Provider("hn_algolia", [])
    async with httpx.AsyncClient(transport=transport) as client:
        with PrismStore(ephemeral=True) as store:
            result = await find_similar(
                "mapping survey grid",
                focus="projection",
                region="us",
                max_results=2,
                providers={p.name: p for p in (topical, hn)},
                embedder=PrismEmbedder(force_lexical=True),
                store=store,
                client=client,
            )
    assert result.saturation_diagnosis.status == "satisfied"
    assert set(requests) == {TOPIC, RELATED}
    assert requests.count(TOPIC) == 1
    assert topical.queries == hn.queries
    assert {r.final_url for r in result.results} == {TOPIC, RELATED}
    assert result.coverage.scoring_mode == "lexical_fallback"


async def test_unreadable_seed_is_reported_with_no_provider_queries(pages):
    transport, requests = pages
    topical = Provider("bing_web", [])
    async with httpx.AsyncClient(transport=transport) as client:
        with PrismStore(ephemeral=True) as store:
            result = await find_similar(
                SPA, store=store, providers={"bing_web": topical}, client=client
            )
            assert result.error["code"] == ErrorCode.JS_REQUIRED.value
            assert not result.ok
            assert result.coverage.pages_js_required == 1
            assert store.get_evidence(result.evidence_id)["payload"]["results"] == []
            assert requests == [SPA] and topical.queries == []


@pytest.mark.parametrize("target", ["file:///tmp/private", "http://127.0.0.1/private", ""])
async def test_invalid_seed_never_reaches_provider(target):
    topical = Provider("bing_web", [])
    with PrismStore(ephemeral=True) as store, pytest.raises(PrismError):
        await find_similar(target, store=store, providers={"bing_web": topical})
    assert topical.queries == []


async def test_short_brand_title_with_no_focus_can_find_another_brand(pages):
    transport, _ = pages
    async with httpx.AsyncClient(transport=transport) as client:
        with PrismStore(ephemeral=True) as store:
            result = await find_similar(
                SEED + "/tool",
                store=store,
                client=client,
                providers={},
                max_results=1,
                embedder=PrismEmbedder(force_lexical=True),
            )
    assert [row.final_url for row in result.results] == [RELATED]
    assert "cartonimbus" not in result.results[0].excerpt.casefold()


async def test_find_similar_neural_preserves_distinct_pages_with_high_e5_sim(monkeypatch):
    import math

    import numpy as np

    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
    )
    a = "https://events.example.org/roppongi"
    b = "https://events.example.org/marunouchi"
    c = "https://mirror.example.org/roppongi-repost"
    d = "https://spam.example.org/offtopic"
    long_title = "Very long title " + ("X" * 350)
    docs = {
        a: page(
            long_title,
            "Roppongi Hills Keyakizaka illumination runs November 7 to December 25 in Minato Tokyo.",
        ),
        b: page(
            "Marunouchi winter lights",
            "Champagne gold street display along Nakadori avenue in Chiyoda district opens November 13.",
        ),
        c: page(
            "Minato seasonal display",
            "Annual evening lights along Keyakizaka street open November seventh until December twenty fifth.",
        ),
        d: page(
            "Chocolate cookie recipe",
            "Bake butter, sugar, and flour in a preheated oven for twelve minutes until golden.",
        ),
    }

    class _NeuralSimilarEmbedder(PrismEmbedder):
        @property
        def scoring_mode(self) -> str:
            return "fake-onnx"

        def for_search(self):
            return self

        def encode(self, texts, *, kind="passage"):
            rows = []
            for text in texts:
                if text == "":
                    rows.append([0.10, 0.0, 0.995])
                elif "cookie" in text or "Bake butter" in text:
                    rows.append([0.05, 0.0, 0.998])  # negative semantic margin, no term match
                elif "Marunouchi" in text or "Nakadori" in text:
                    rows.append([0.915, math.sqrt(1 - 0.915**2), 0.0])
                elif "Annual evening lights" in text or "Minato seasonal" in text:
                    rows.append([0.965, 0.0, math.sqrt(1 - 0.965**2)])
                else:
                    rows.append([1.0, 0.0, 0.0])
            return np.asarray(rows, dtype=np.float32)

    transport = httpx.MockTransport(
        lambda req: httpx.Response(
            200,
            text=docs[str(req.url.copy_with(host=req.headers["host"]))],
            headers={"content-type": "text/html; charset=utf-8"},
        )
    )
    provider = Provider("bing_web", [a, b, c, d])
    async with httpx.AsyncClient(transport=transport) as client:
        with PrismStore(ephemeral=True) as store:
            result = await find_similar(
                "winter illumination tokyo",
                store=store,
                client=client,
                providers={"bing_web": provider},
                embedder=_NeuralSimilarEmbedder(force_lexical=False),
                max_results=5,
            )
    urls = {r.final_url for r in result.results}
    assert urls == {a, b}
    assert result.saturation_diagnosis.filtered_duplicate_count == 1
    assert result.next_hops["filtered_unrelated_count"] == 1
    assert all(len(r.title) <= 200 for r in result.results)


async def test_find_similar_records_value_error_from_retrieve_document(monkeypatch) -> None:
    from prism_search.pipelines import similar

    async def broken_retrieve(*_args, **_kwargs):
        raise ValueError("malformed iso date in cache")

    monkeypatch.setattr(similar, "retrieve_document", broken_retrieve)
    with PrismStore(ephemeral=True) as store:
        env = await find_similar(
            "https://example.org/broken-seed",
            store=store,
            embedder=PrismEmbedder(force_lexical=True),
            providers={},
        )
    assert env.ok is False
    assert env.error["code"] == "UPSTREAM_BROKEN"
    assert env.results == []
