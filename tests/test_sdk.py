"""Offline unit tests for Python SDK, chunk prefilter, query compression, wiki/naver/JSON-LD."""

from __future__ import annotations

import datetime as dt
import subprocess
import sys

import httpx
import pytest

from prism_search.contracts import DiscoveryMode, ErrorCode, PrismError, SearchHit
from prism_search.embedder import PrismEmbedder, select_top_chunks_lexical
from prism_search.fetcher import parse_html_to_document
from prism_search.pipelines import frontier
from prism_search.providers.base import ProviderQuery, ProviderResult
from prism_search.providers.naver import NaverWebProvider
from prism_search.providers.wikipedia import WikipediaProvider, encyclopedia_and_query
from prism_search.regions import load_region_pack
from prism_search.store import PrismStore


def test_top_level_import_stays_lightweight():
    code = (
        "import sys, prism_search; "
        "assert 'fastembed' not in sys.modules; "
        "assert hasattr(prism_search, 'PrismClient')"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=10,
    )
    assert proc.returncode == 0, proc.stderr


def test_select_top_chunks_lexical_preserves_lead_and_order():
    chunks = [
        "Introduction notice for municipal program.",
        "Unrelated footer boilerplate navigation items.",
        "Weather forecast sunny skies all week.",
        "Eligibility details: Bloom filter probabilistic set membership test.",
        "Cookie settings and privacy disclosures.",
        "Pricing table for annual subscriptions.",
        "Application deadline and probabilistic false positive bounds.",
        "Contact email address and office hours.",
    ]
    chosen = select_top_chunks_lexical(
        "probabilistic set membership false positive", chunks, top_k=4
    )
    assert len(chosen) == 4
    assert chosen[0] == 0
    assert 3 in chosen and 6 in chosen
    assert chosen == sorted(chosen)


def test_compress_verbose_query_keeps_cities_versions_and_drops_days():
    cases = [
        (
            "2026년 12월 3일 부산의 공공미술관에서 관람할 수 있는 특별전이 있으면 전시 시작일과 종료일이 나오는 공식 안내를 찾아라.",
            ["부산", "공공미술관", "특별전", "2026"],
        ),
        (
            "파이썬 3.14에서 함수의 타입 힌트에 아직 정의하지 않은 클래스를 쓰면 언제 평가되는지 3.13의 기본 동작과 비교해 주세요.",
            ["파이썬", "3.14", "3.13"],
        ),
        (
            "Quelles expositions temporaires des musées municipaux de Paris peut-on visiter le 3 décembre 2026 ? Cherchez une page de musée qui indique les dates de début et de fin.",
            ["expositions", "Paris", "2026"],
        ),
        (
            "Für welche Stipendien der öffentlichen Kulturförderung in Berlin können Künstlerinnen und Künstler am 3. Dezember 2026 einen Antrag einreichen? Gesucht sind Bewerbungszeitraum und Unterlagen.",
            ["Stipendien", "Berlin", "2026"],
        ),
    ]
    for goal, must_have in cases:
        distilled = frontier._compress_verbose_query(goal)
        assert distilled is not None, goal
        for tok in must_have:
            assert tok in distilled, f"expected {tok!r} in {distilled!r}"
        assert (
            "12월" not in distilled and "décembre" not in distilled and "Cherchez" not in distilled
        )


def test_jsonld_event_dates_and_clean_span():
    eu = load_region_pack("eu")
    html = """<!doctype html><html><head><title>Winter\nExposition</title>
    <script type="application/ld+json">
    {"@context":"https://schema.org","@type":"ExhibitionEvent","name":"Lumieres","startDate":"2026-11-15","endDate":"2027-01-31"}
    </script></head><body><article><p>Public gallery open daily.</p></article></body></html>"""
    doc = parse_html_to_document(
        url="https://museum.example.fr/expo",
        final_url="https://museum.example.fr/expo",
        html=html,
        region=eu,
        today=dt.date(2026, 12, 4),
    )
    assert doc.temporal.start_date == "2026-11-15"
    assert doc.temporal.end_date == "2027-01-31"
    assert doc.temporal.temporal_status == "active"
    assert "\n" not in (doc.temporal.observed_deadline_span or "")


def test_wikipedia_cjk_and_first_and_alias_pruning():
    q = "同じ型の値をメモリ上に続けて並べ、先頭からの番号で一つずつ取り出すデータ構造は何ですか。"
    and_q = encyclopedia_and_query(q)
    assert and_q is not None and " OR " not in and_q

    ja = load_region_pack("jp")
    pq = ProviderQuery(
        query=q,
        region=ja,
        langs=["ja", "en"],
        limit=5,
        discovery_mode=DiscoveryMode.FUZZY_VOCAB,
    )
    queries_sent: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        queries_sent.append(request.url.params["gsrsearch"])
        return httpx.Response(
            200,
            json={
                "query": {
                    "pages": {
                        "1": {
                            "index": 1,
                            "title": "配列",
                            "fullurl": "https://ja.wikipedia.org/wiki/配列",
                            "extract": "連続したメモリ領域。",
                            "langlinks": [
                                {"lang": "en", "title": "Array (data structure)"},
                                {"lang": "fr", "title": "Tableau"},
                                {"lang": "de", "title": "Feld"},
                            ],
                        },
                        "2": {
                            "index": 2,
                            "title": "連結リスト",
                            "fullurl": "https://ja.wikipedia.org/wiki/連結リスト",
                            "extract": "データ構造。",
                        },
                    }
                }
            },
        )

    import asyncio

    async def _run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await WikipediaProvider(client=client).search(pq)

    res = asyncio.run(_run())
    assert any(" OR " not in q for q in queries_sent)
    assert res.terms[0].canonical_local == "配列"
    assert "fr" not in str(res.terms[0].aliases) and "de" not in str(res.terms[0].aliases)


async def test_naver_mobile_fallback_and_rate_limit(monkeypatch):
    monkeypatch.delenv("NAVER_CLIENT_ID", raising=False)
    monkeypatch.delenv("NAVER_CLIENT_SECRET", raising=False)
    kr = load_region_pack("kr")
    pq = ProviderQuery(query="서울 축제", region=kr, langs=["ko"])
    hosts: list[str] = []

    async def handler_ok(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        if request.url.host == "search.naver.com":
            return httpx.Response(403)
        return httpx.Response(
            200,
            text='<div id="main_pack"><div class="fds-web-doc-root">'
            '<a href="https://example.kr/f">서울 겨울 축제 안내</a></div></div>',
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler_ok)) as client:
        res = await NaverWebProvider(client=client).search(pq)
    assert hosts == ["search.naver.com", "m.search.naver.com"]
    assert len(res.hits) == 1

    async def handler_403(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(403)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler_403)) as client:
        with pytest.raises(PrismError) as exc_info:
            await NaverWebProvider(client=client).search(pq)
    assert exc_info.value.code == ErrorCode.RATE_LIMITED


async def test_gnews_wrapper_skip_include_domains_and_sdk(monkeypatch):
    from prism_search.sdk import PrismClient

    fetched: list[str] = []

    async def fake_fetch(url, **_kwargs):
        fetched.append(url)
        from prism_search.regions import load_region_pack

        return parse_html_to_document(
            url=url,
            final_url=url,
            html="<html><head><title>SQLite Query</title></head><body>"
            "<article>SQLite embedded relational engine documentation for offline storage.</article>"
            "</body></html>",
            region=load_region_pack("us"),
            today=dt.date(2026, 12, 4),
        )

    class MixedProvider:
        name = "bing_web"
        supports_terms = False

        async def search(self, _pq):
            return ProviderResult(
                self.name,
                [
                    SearchHit(
                        url="https://news.google.com/rss/articles/AU_yqLOpaqueShell",
                        title="Wrapped news",
                        provider="gnews_rss",
                    ),
                    SearchHit(
                        url="https://unrelated.example.net/other",
                        title="SQLite other",
                        provider="bing_web",
                    ),
                    SearchHit(
                        url="https://docs.sqlite.org/guide",
                        title="SQLite docs",
                        provider="bing_web",
                    ),
                ],
                [],
            )

    monkeypatch.setattr(frontier, "retrieve_document", lambda hit, **kw: _ret(fake_fetch, hit, kw))
    monkeypatch.setattr(frontier, "_registry", lambda _c, _p: {"bing_web": MixedProvider()})

    with PrismStore(ephemeral=True) as store:
        env = await frontier.search_frontier(
            "SQLite embedded engine",
            store=store,
            embedder=PrismEmbedder(force_lexical=True),
            include_domains=["sqlite.org"],
            time_budget_s=5.0,
            region="us",
        )
    assert fetched == ["https://docs.sqlite.org/guide"]
    assert [r.url for r in env.results] == ["https://docs.sqlite.org/guide"]

    fetched.clear()
    with PrismStore(ephemeral=True) as store:
        env_wrap = await frontier.search_frontier(
            "SQLite embedded engine",
            store=store,
            embedder=PrismEmbedder(force_lexical=True),
            region="us",
        )
    assert "news.google.com" not in str(fetched)
    assert env_wrap.coverage.pages_js_required == 1

    # Async SDK extract + sync wrapper outside event loop
    monkeypatch.setattr("prism_search.fetcher.fetch_safe_document", fake_fetch)
    async with PrismClient(ephemeral=True, force_lexical=True) as client:
        doc = await client.aextract("https://docs.sqlite.org/guide", region="us")
    assert doc["title"] == "SQLite Query"


def test_sdk_sync_wrappers(monkeypatch):
    from prism_search.sdk import PrismClient

    async def fake_fetch(url, **_kwargs):
        return parse_html_to_document(
            url=url,
            final_url=url,
            html="<html><head><title>Sync Doc</title></head><body><article>Body text.</article></body></html>",
            region=load_region_pack("us"),
            today=dt.date(2026, 12, 4),
        )

    monkeypatch.setattr("prism_search.fetcher.fetch_safe_document", fake_fetch)
    with PrismClient(ephemeral=True, force_lexical=True) as client:
        doc = client.extract("https://docs.sqlite.org/sync", region="us")
    assert doc["title"] == "Sync Doc"


async def _ret(fn, hit, kw):
    return await fn(hit.url, **kw), False
