"""Cross-module offline integration tests for fetcher, quorum runner, router, and store."""

from __future__ import annotations

import asyncio
import datetime as dt

import httpx
import pytest

from prism_search.contracts import (
    Authority,
    DiscoveryMode,
    ErrorCode,
    PrismError,
    SearchHit,
    SourceClass,
    Temporality,
    TemporalStatus,
    TermCandidate,
)
from prism_search.embedder import PrismEmbedder, pack_vector
from prism_search.fetcher import fetch_safe_document, parse_html_to_document
from prism_search.providers import build_phase1_providers
from prism_search.providers.base import (
    ProviderQuery,
    ProviderResult,
    run_providers_quorum,
    select_providers_for_axes,
)
from prism_search.regions import load_region_pack
from prism_search.store import TTL_BY_TEMPORALITY, PrismStore

KR_ACTIVE_SURVEY_HTML = """<!doctype html>
<html lang="ko">
<head><title>2026년 12월 공공기관 이용자 만족도 설문조사 이벤트</title></head>
<body>
<article>
  <h1>2026년 12월 공공기관 이용자 만족도 설문조사 이벤트</h1>
  <p>참여 기간: 2026.12.01 ~ 2026.12.20까지 진행됩니다. 참여하신 분들 중 추첨을 통해 기프티콘(₩10,000 상당)을 드립니다.</p>
  <p>아래 공식 설문 폼 링크를 통해 간편하게 참여하실 수 있으며, 응답 시간은 약 3분 소요됩니다.</p>
  <a href="https://forms.gle/abc123SurveyForm">설문 바로가기</a>
</article>
</body>
</html>
"""

SPA_SHELL_HTML = """<!doctype html>
<html><head><title>Loading...</title></head>
<body><div id="__next"></div><noscript>Please enable JavaScript to view this app.</noscript></body>
</html>
"""

CLOUDFLARE_WALL_HTML = """<!doctype html>
<html><head><title>Just a moment...</title></head>
<body><h1>Checking your browser before accessing the site.</h1></body>
</html>
"""


def test_parse_html_to_document_and_store_roundtrip() -> None:
    kr = load_region_pack("kr")
    doc = parse_html_to_document(
        url="https://www.seoul.go.kr/event/survey?token=secret123",
        final_url="https://www.seoul.go.kr/event/survey",
        html=KR_ACTIVE_SURVEY_HTML,
        region=kr,
        today=dt.date(2026, 12, 3),
    )
    assert "secret123" not in doc.url
    assert doc.signals.source_class == SourceClass.OFFICIAL_OR_GOV
    assert "https://forms.gle/abc123SurveyForm" in doc.signals.outbound_links.forms_and_apply
    assert doc.temporal.temporal_status == TemporalStatus.ACTIVE
    assert doc.temporal.end_date == "2026-12-20"
    assert len(doc.chunks) >= 1

    store = PrismStore(ephemeral=True)
    emb = PrismEmbedder(force_lexical=True)
    vecs = emb.encode([c.text for c in doc.chunks], kind="passage")
    chunk_embs = [pack_vector(vecs[i]) for i in range(len(doc.chunks))]

    store.save_document(
        doc,
        ttl_seconds=TTL_BY_TEMPORALITY[Temporality.LIVE_WINDOW],
        chunk_embeddings=chunk_embs,
    )
    cached = store.get_cached_document(doc.url, now_ts=doc.fetched_at + 60)
    assert cached is not None
    assert cached.title == doc.title
    assert cached.temporal.end_date == "2026-12-20"

    # Expired after 30-min live_window TTL
    assert store.get_cached_document(doc.url, now_ts=doc.fetched_at + 1900) is None

    fts_hits = store.search_chunks_fts("만족도 설문조사")
    assert len(fts_hits) >= 1
    store.close()


def test_parse_html_rejects_wall_and_spa() -> None:
    us = load_region_pack("us")
    with pytest.raises(PrismError) as exc_spa:
        parse_html_to_document(
            url="https://app.example.com/events",
            final_url="https://app.example.com/events",
            html=SPA_SHELL_HTML,
            region=us,
            today=dt.date(2026, 12, 3),
        )
    assert exc_spa.value.code == ErrorCode.JS_REQUIRED

    with pytest.raises(PrismError) as exc_wall:
        parse_html_to_document(
            url="https://blocked.example.com/events",
            final_url="https://blocked.example.com/events",
            html=CLOUDFLARE_WALL_HTML,
            region=us,
            today=dt.date(2026, 12, 3),
        )
    assert exc_wall.value.code == ErrorCode.LOGIN_WALL


@pytest.mark.asyncio
async def test_fetch_safe_document_rewrites_naver_and_blocks_ssrf_redirect() -> None:
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        if request.url.host == "m.blog.naver.com":
            return httpx.Response(
                200,
                text=KR_ACTIVE_SURVEY_HTML,
                headers={"content-type": "text/html; charset=utf-8"},
            )
        if request.url.path == "/redirect-ssrf":
            return httpx.Response(
                302, headers={"location": "http://169.254.169.254/latest/meta-data/"}
            )
        if request.url.path == "/file.zip":
            return httpx.Response(
                200, content=b"PK\x03\x04...", headers={"content-type": "application/zip"}
            )
        return httpx.Response(404)

    kr = load_region_pack("kr")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        doc = await fetch_safe_document(
            "https://blog.naver.com/tester/2234567890",
            region=kr,
            client=client,
            resolve_dns=False,
        )
        assert seen_urls[0] == "https://m.blog.naver.com/tester/2234567890"
        assert doc.final_url == "https://m.blog.naver.com/tester/2234567890"

        with pytest.raises(PrismError) as exc_ssrf:
            await fetch_safe_document(
                "https://public.example.com/redirect-ssrf",
                region=kr,
                client=client,
                resolve_dns=False,
            )
        assert exc_ssrf.value.code == ErrorCode.SSRF_BLOCKED

        with pytest.raises(PrismError) as exc_bin:
            await fetch_safe_document(
                "https://public.example.com/file.zip",
                region=kr,
                client=client,
                resolve_dns=False,
            )
        assert exc_bin.value.code == ErrorCode.BAD_INPUT


class _FastFakeProvider:
    def __init__(
        self, name: str, count: int = 8, delay: float = 0.0, fail: ErrorCode | None = None
    ) -> None:
        self.name = name
        self.supports_terms = name == "wikipedia"
        self._count = count
        self._delay = delay
        self._fail = fail

    async def search(self, pq: ProviderQuery) -> ProviderResult:
        if self._delay:
            await asyncio.sleep(self._delay)
        if self._fail is not None:
            raise PrismError(self._fail, f"Simulated {self._fail.value}")
        hits = [
            SearchHit(
                url=f"https://{self.name}.example.com/item/{i}",
                title=f"{self.name} #{i}",
                provider=self.name,
                rank=i + 1,
            )
            for i in range(self._count)
        ]
        terms = (
            [TermCandidate(canonical_en="Spotlight effect", canonical_local="조명 효과")]
            if self.supports_terms
            else []
        )
        return ProviderResult(provider=self.name, hits=hits, terms=terms)


@pytest.mark.asyncio
async def test_router_and_quorum_with_circuit_breaker() -> None:
    providers = build_phase1_providers()
    avail = set(providers.keys())
    kr = load_region_pack("kr")
    us = load_region_pack("us")

    kr_live = select_providers_for_axes(
        kr,
        temporality=Temporality.LIVE_WINDOW,
        authority=Authority.BALANCED,
        discovery_mode=DiscoveryMode.KNOWN_VOCAB,
        available_names=avail,
    )
    assert kr_live[0] == "naver_web"
    assert "naver_view" in kr_live and "gnews_rss" in kr_live

    us_concept = select_providers_for_axes(
        us,
        temporality=Temporality.EVERGREEN,
        authority=Authority.BALANCED,
        discovery_mode=DiscoveryMode.FUZZY_VOCAB,
        available_names=avail,
    )
    assert "wikipedia" in us_concept and "wikidata" in us_concept
    assert "naver_web" not in us_concept

    store = PrismStore(ephemeral=True)
    # Trigger circuit breaker on a flaky provider
    store.record_failure("flaky", ErrorCode.RATE_LIMITED.value, retry_after_s=300)
    store.record_failure("flaky", ErrorCode.RATE_LIMITED.value, retry_after_s=300)

    pq = ProviderQuery(query="test", region=us, langs=["en"])
    hits, terms, attempts = await run_providers_quorum(
        [
            _FastFakeProvider("bing_web", count=8, delay=0.01),
            _FastFakeProvider("wikipedia", count=6, delay=0.02),
            _FastFakeProvider("slow_one", count=5, delay=3.0),
            _FastFakeProvider("flaky", count=5, delay=0.01),
        ],
        pq,
        health=store,
        quorum_providers=2,
        quorum_hits=10,
        grace_window_s=0.05,
        hard_ceiling_s=1.0,
    )
    assert len(hits) == 14
    assert len(terms) == 1
    by_name = {a.provider: a for a in attempts}
    assert by_name["flaky"].status == "benched"
    assert by_name["slow_one"].status == "skipped"
    assert by_name["bing_web"].status == "ok"
    store.close()


async def test_quorum_waits_for_term_providers_only_when_asked() -> None:
    from prism_search.providers.base import ProviderQuery, ProviderResult
    from prism_search.regions import load_region_pack

    class Fake:
        def __init__(self, name, delay, urls, terms=False):
            self.name, self.delay, self.urls, self.supports_terms = name, delay, urls, terms

        async def search(self, pq):
            await asyncio.sleep(self.delay)
            hits = [
                SearchHit(url=u, title=u, snippet="", provider=self.name, rank=i + 1)
                for i, u in enumerate(self.urls)
            ]
            terms = (
                [TermCandidate(canonical_en="Name", confidence=0.9)] if self.supports_terms else []
            )
            return ProviderResult(provider=self.name, hits=hits, terms=terms)

    def providers():
        return [
            Fake("fast_a", 0.0, [f"https://a.example/{i}" for i in range(8)]),
            Fake("fast_b", 0.0, [f"https://b.example/{i}" for i in range(8)]),
            Fake("encyclopedia", 0.6, ["https://kb.example/name"], terms=True),
        ]

    pq = ProviderQuery(query="described concept", region=load_region_pack("global"), langs=["en"])
    _, terms, attempts = await run_providers_quorum(providers(), pq, grace_window_s=0.05)
    assert terms == []
    assert any(a.provider == "encyclopedia" and a.status == "skipped" for a in attempts)
    _, terms, attempts = await run_providers_quorum(
        providers(), pq, grace_window_s=0.05, await_terms=True
    )
    assert [t.canonical_en for t in terms] == ["Name"]


def test_live_window_primary_official_never_pulls_academic_pools() -> None:
    avail = set(build_phase1_providers().keys()) | {
        "arxiv",
        "openalex",
        "hn_algolia",
        "stackexchange",
        "github_search",
        "yahoo_jp_web",
    }
    for code in ("kr", "us", "eu", "jp"):
        selected = select_providers_for_axes(
            load_region_pack(code),
            temporality=Temporality.LIVE_WINDOW,
            authority=Authority.PRIMARY_OFFICIAL,
            discovery_mode=DiscoveryMode.KNOWN_VOCAB,
            available_names=avail,
        )
        assert not ({"arxiv", "openalex", "wikipedia", "wikidata"} & set(selected))
        assert "gnews_rss" in selected
