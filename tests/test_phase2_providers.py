"""Offline response fixtures for the six Phase 2 sources and their circuit breakers."""

import asyncio
import datetime as dt
import math
import time
from collections import deque

import httpx
import pytest

from prism_search.contracts import Authority, DiscoveryMode, ErrorCode, PrismError, Temporality
from prism_search.providers import (
    ArxivProvider,
    GitHubSearchProvider,
    OpenAlexProvider,
    ProviderQuery,
    build_phase1_providers,
    build_providers,
    run_providers_quorum,
    select_providers_for_axes,
)
from prism_search.regions import load_region_pack
from prism_search.store import PrismStore

STORY_URL = "https://example.org/tiny-parser"
THREAD_URL = "https://news.ycombinator.com/item?id=10000001"
HN = {
    "hits": [
        {
            "objectID": "10000001",
            "title": "Show HN: A tiny offline parser",
            "url": STORY_URL,
            "created_at": "2024-01-02T03:04:05Z",
        },
        {"objectID": "10000002", "title": "Ask HN: How do you test parsers?", "url": None},
    ]
}
STACK = {
    "items": [
        {
            "question_id": 90000001,
            "title": "Why does &lt;h1&gt; disappear?",
            "link": "https://stackoverflow.com/questions/90000001/example",
            "creation_date": 1704164645,
        }
    ]
}
GITHUB = {
    "items": [
        {
            "full_name": "example-org/sample-parser",
            "description": None,
            "html_url": "https://github.com/example-org/sample-parser",
        }
    ]
}
OPENALEX = {
    "results": [
        {
            "id": "https://openalex.org/W2000000001",
            "display_name": "A Sample Work on Offline Parsing",
            "doi": None,
            "primary_location": {"landing_page_url": "https://example.org/work/1"},
            "topics": [{"display_name": "Natural language parsing"}],
        }
    ]
}
ARXIV = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry>
  <id>http://arxiv.org/abs/1706.03762v7</id>
  <published>2017-06-12T17:57:34Z</published><title>Attention Is All You Need</title>
  <summary> Sample text with a newline
      and an escaped ampersand &amp; here. </summary>
  <link href="http://arxiv.org/pdf/1706.03762v7" type="application/pdf"/>
</entry></feed>"""
DDG = b"""<div class="result"><h2><a class="result__a"
 href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.org%2Fdocs%2Fparser&amp;rut=123">
 Sample Parser Docs</a></h2><a class="result__snippet">A short <b>sample</b> snippet.</a></div>"""


@pytest.fixture
def query():
    return ProviderQuery("offline parsing", load_region_pack("us"), ["en"])


@pytest.fixture(autouse=True)
def reset_budgets(monkeypatch):
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.setattr(GitHubSearchProvider, "_requests", {False: deque(), True: deque()})
    monkeypatch.setattr(ArxivProvider, "_next_slot", 0.0)
    monkeypatch.setattr(ArxivProvider, "min_interval_s", 0.0)


def test_registry_and_authority(query):
    registry = build_providers()
    assert set(registry) - set(build_phase1_providers()) == {
        "bing_news_rss",
        "crossref",
        "pubmed",
        "hn_algolia",
        "stackexchange",
        "github_search",
        "openalex",
        "arxiv",
        "package_registry",
        "ddg_reserve",
        "yahoo_jp_web",
    }
    args = dict(
        temporality=Temporality.EVERGREEN,
        discovery_mode=DiscoveryMode.KNOWN_VOCAB,
        authority=Authority.COMMUNITY_VOICE,
        available_names=set(registry),
    )
    selected = select_providers_for_axes(query.region, **args)
    assert selected[:2] == ["hn_algolia", "stackexchange"]
    assert "ddg_reserve" not in selected and "naver_view" not in selected
    assert select_providers_for_axes(query.region, **args, explicit_sources=["ddg_reserve"]) == [
        "ddg_reserve"
    ]


@pytest.mark.parametrize(
    ("source", "host", "path", "query_param", "response", "url", "title"),
    [
        (
            "hn_algolia",
            "hn.algolia.com",
            "/api/v1/search",
            "query",
            HN,
            STORY_URL,
            "Show HN: A tiny offline parser",
        ),
        (
            "stackexchange",
            "api.stackexchange.com",
            "/2.3/search/advanced",
            "q",
            STACK,
            "https://stackoverflow.com/questions/90000001/example",
            "Why does <h1> disappear?",
        ),
        (
            "github_search",
            "api.github.com",
            "/search/repositories",
            "q",
            GITHUB,
            "https://github.com/example-org/sample-parser",
            "example-org/sample-parser",
        ),
        (
            "openalex",
            "api.openalex.org",
            "/works",
            "search",
            OPENALEX,
            "https://example.org/work/1",
            "A Sample Work on Offline Parsing",
        ),
        (
            "arxiv",
            "export.arxiv.org",
            "/api/query",
            "search_query",
            ARXIV,
            "https://arxiv.org/abs/1706.03762v7",
            "Attention Is All You Need",
        ),
        (
            "ddg_reserve",
            "html.duckduckgo.com",
            "/html/",
            "q",
            DDG,
            "https://example.org/docs/parser",
            "Sample Parser Docs",
        ),
    ],
)
async def test_wire_shapes(source, host, path, query_param, response, url, title, query):
    def handler(request):
        assert request.url.host == host and request.url.path == path
        assert query.query in request.url.params[query_param]
        assert "Authorization" not in request.headers
        if isinstance(response, dict):
            return httpx.Response(200, json=response)
        return httpx.Response(200, content=response)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await build_providers(client)[source].search(query)
    first = result.hits[0]
    assert (first.url, first.title, first.provider, first.rank) == (url, title, source, 1)
    if source == "openalex":
        assert result.terms[0].canonical_en == "Natural language parsing"
    if source == "hn_algolia":
        assert first.extra["discussion_url"] == THREAD_URL
        assert result.hits[1].url.endswith("item?id=10000002")


async def test_hn_url_mining_only_returns_matching_threads(query):
    def handler(request):
        assert request.url.params["restrictSearchableAttributes"] == "url"
        assert request.url.params["query"] == "example.org/tiny-parser"
        return httpx.Response(200, json=HN)

    query.query = STORY_URL
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await build_providers(client)["hn_algolia"].search(query)
    assert [(h.url, h.extra["story_url"]) for h in result.hits] == [(THREAD_URL, STORY_URL)]


@pytest.mark.parametrize(("source", "status"), [("ddg_reserve", 202), ("openalex", 429)])
async def test_first_throttle_benches_without_second_request(query, source, status):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(status)

    store = PrismStore(ephemeral=True)
    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            provider = build_providers(client)[source]
            _, _, first = await run_providers_quorum([provider], query, health=store)
            _, _, second = await run_providers_quorum([provider], query, health=store)
        assert len(requests) == 1
        assert first[0].error_code == "RATE_LIMITED"
        assert second[0].status == "benched"
        if source == "openalex":
            midnight = dt.datetime.combine(
                dt.datetime.now(dt.UTC).date() + dt.timedelta(days=1), dt.time(), tzinfo=dt.UTC
            )
            assert store.is_benched(source, now_ts=int(midnight.timestamp()) - 1)
            assert not store.is_benched(source, now_ts=int(midnight.timestamp()))
    finally:
        store.close()


async def test_github_budget_and_token_isolation(query, monkeypatch):
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.host == "api.github.com":
            return httpx.Response(200, json=GITHUB)
        return httpx.Response(200, json=HN)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        registry = build_providers(client)
        for _ in range(10):
            await registry["github_search"].search(query)
        with pytest.raises(PrismError) as exc:
            await registry["github_search"].search(query)
        assert exc.value.code == ErrorCode.RATE_LIMITED and exc.value.retry_after_s > 0
        assert len(requests) == 10
        monkeypatch.setenv("GH_TOKEN", "synthetic-token")
        await registry["github_search"].search(query)
        await registry["hn_algolia"].search(query)
    assert requests[-2].headers["Authorization"] == "Bearer synthetic-token"
    assert "Authorization" not in requests[-1].headers


async def test_github_server_rate_limit(query):
    reset = str(int(time.time()) + 30)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda req: httpx.Response(
                403,
                headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": reset},
            )
        )
    ) as client:
        with pytest.raises(PrismError) as exc:
            await build_providers(client)["github_search"].search(query)
        assert exc.value.code == ErrorCode.RATE_LIMITED
        assert 1 <= exc.value.retry_after_s <= 30


async def test_malformed_api_and_no_cross_host_redirect(query):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                json={"error": "transient failure"},
            )
        )
    ) as client:
        with pytest.raises(PrismError, match="missing results"):
            await build_providers(client)["openalex"].search(query)
    requests = []

    def redirect(request):
        requests.append(request)
        return httpx.Response(302, headers={"location": "https://other.example.org/"})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(redirect), follow_redirects=True
    ) as client:
        with pytest.raises(PrismError):
            await build_providers(client)["github_search"].search(query)
    assert len(requests) == 1


async def test_quorum_cancellation_cleans_up_children(query):
    started, stopped = asyncio.Event(), asyncio.Event()

    async def handler(request):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        task = asyncio.create_task(
            run_providers_quorum([build_providers(client)["openalex"]], query)
        )
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert stopped.is_set()


async def test_wikipedia_language_stays_on_api_origin(query):
    query.langs = ["invalid/language"]
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={"query": {"pages": []}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        await build_providers(client)["wikipedia"].search(query)
    assert requests[0].url.host == "en.wikipedia.org"


async def test_naver_credentials_remain_on_official_origin(query, monkeypatch):
    monkeypatch.setenv("NAVER_CLIENT_ID", "fixture-id")
    monkeypatch.setenv("NAVER_CLIENT_SECRET", "fixture-secret")
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(302, headers={"location": "https://other.example.org/"})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond), follow_redirects=True
    ) as client:
        with pytest.raises(PrismError):
            await build_providers(client)["naver_web"].search(query)
    assert len(requests) == 1
    assert requests[0].url.host == "openapi.naver.com"


@pytest.mark.parametrize("provider", ["gnews_rss", "hn_algolia"])
async def test_bounded_provider_response(query, provider):
    from prism_search.security import MAX_RESPONSE_BYTES

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda req: httpx.Response(200, content=b" " * (MAX_RESPONSE_BYTES + 1))
        )
    ) as client:
        with pytest.raises(PrismError, match="too large"):
            await build_providers(client)[provider].search(query)


async def test_descriptive_openalex_search_and_keyword_candidates(query, monkeypatch):
    monkeypatch.setenv("OPENALEX_API_KEY", "test-oa-key")
    monkeypatch.setattr(OpenAlexProvider, "_last_semantic", -math.inf)
    query.discovery_mode = DiscoveryMode.FUZZY_VOCAB
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "results": [
                    {**OPENALEX["results"][0], "keywords": [{"display_name": "mental lexicon"}]}
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        source = build_providers(client)["openalex"]
        result = await source.search(query)
        await source.search(query)
    assert requests[0].url.params["search.semantic"] == query.query
    assert requests[1].url.params["search"] == query.query
    assert [t.canonical_en for t in result.terms] == ["mental lexicon"]


async def test_arxiv_spacing_reserves_slots_and_guards_queue(query, monkeypatch):
    from prism_search.providers import research

    clock = {"now": 50.0}
    monkeypatch.setattr(research.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(research.ArxivProvider, "min_interval_s", 3.0)
    monkeypatch.setattr(research.ArxivProvider, "max_queue_wait_s", 3.2)
    monkeypatch.setattr(research.ArxivProvider, "_next_slot", 0.0)

    assert research.ArxivProvider._reserve_slot() == 0.0
    assert research.ArxivProvider._reserve_slot() == pytest.approx(3.0)
    with pytest.raises(PrismError) as exc:
        research.ArxivProvider._reserve_slot()
    assert exc.value.code == ErrorCode.RATE_LIMITED
    assert exc.value.retry_after_s == 6


def test_naver_2026_sds_dom_and_chrome_exclusion():
    from prism_search.providers.naver import parse_naver_html

    html = """<!doctype html><html><body>
    <header>
      <a href="https://search.shopping.naver.com/search/all?query=test">쇼핑 새 창 열림</a>
      <a href="https://dict.naver.com/dict.search?query=test">어학사전 새 창 열림</a>
      <a href="https://map.naver.com/v5/search/test">지도 새 창 열림</a>
      <a href="https://www.naver.com/more.html">더보기</a>
      <a href="https://www.navercorp.com/">NAVER Corp.</a>
    </header>
    <div id="main_pack">
      <div class="sp_nadvert">
        <div class="fds-web-doc-root">
          <a href="https://ad.example/sponsored">스폰서 광고 링크</a>
        </div>
      </div>
      <div class="fds-web-doc-root">
        <div class="sds-comps-profile">
          <a href="https://housing.seoul.go.kr/">서울주거포털 새 창 열림</a>
          <span class="sds-comps-profile-info-subtexts">2026.11.20.</span>
        </div>
        <a href="https://housing.seoul.go.kr/site/main/content/sh01_060513">사업개요 | 청년월세지원 새 창 열림</a>
        <a href="https://housing.seoul.go.kr/site/main/content/sh01_060513">서울 주거포털 청년월세지원 신청 기간 안내 요약입니다.</a>
      </div>
      <div class="flick_bx">
        <a href="https://blog.naver.com/haechiseoul/224383096951">서울시 공식 블로그 안내</a>
      </div>
    </div>
    </body></html>"""
    hits = parse_naver_html(html, "naver_web", limit=10)
    assert [h.url for h in hits] == [
        "https://housing.seoul.go.kr/site/main/content/sh01_060513",
        "https://blog.naver.com/haechiseoul/224383096951",
    ]
    assert hits[0].title == "사업개요 | 청년월세지원"
    assert "청년월세지원 신청 기간" in hits[0].snippet
    assert hits[0].published_at == "2026.11.20."


async def test_stackexchange_throttle_violation_is_rate_limited(query):
    def respond(_request):
        return httpx.Response(
            400,
            json={
                "error_id": 502,
                "error_name": "throttle_violation",
                "error_message": "too many requests from this IP, more requests available in 3600 seconds",
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(PrismError) as exc:
            await build_providers(client)["stackexchange"].search(query)
    assert exc.value.code == ErrorCode.RATE_LIMITED
    assert exc.value.retry_after_s == 3600
