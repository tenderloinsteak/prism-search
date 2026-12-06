"""Offline frontier behavior across queries, constraints, retries, and immutable handles."""

import asyncio
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field

import httpx
import pytest

from prism_search.contracts import ErrorCode, PrismError, SearchHit, TermCandidate
from prism_search.embedder import PrismEmbedder
from prism_search.pipelines import frontier
from prism_search.providers import ProviderResult
from prism_search.store import PrismStore


@dataclass
class Provider:
    urls: dict[str, list[str]]
    terms: list[TermCandidate] = field(default_factory=list)
    name: str = "bing_web"
    calls: list[str] = field(default_factory=list)

    async def search(self, pq):
        self.calls.append(pq.query)
        return ProviderResult(
            self.name,
            [SearchHit(url=u, provider=self.name) for u in self.urls.get(pq.query, [])],
            self.terms,
        )


@contextmanager
def setup_runtime(monkeypatch, provider):
    fetched = Counter()
    original = frontier.fetch_safe_document

    async def offline_fetch(url, **kwargs):
        fetched[url] += 1
        return await original(url, resolve_dns=False, **kwargs)

    monkeypatch.setattr(frontier, "fetch_safe_document", offline_fetch)
    with PrismStore(ephemeral=True) as store:
        yield (
            {
                "store": store,
                "embedder": PrismEmbedder(force_lexical=True),
                "providers": {provider.name: provider},
            },
            fetched,
        )


def article(text):
    return (
        "<html><head><title>Source</title></head><body><article><p>"
        + text
        + "</p></article></body></html>"
    )


async def test_progressive_queries_and_immutable_evidence(monkeypatch):
    one = "https://first.example/page"
    two = "https://second.example/other"
    term = TermCandidate(canonical_en="retrieval practice", confidence=0.9)
    provider = Provider(
        {"mnemonic clues": [one, one + "#top"], "retrieval practice": [one, two]}, [term]
    )
    pages = {
        one: "Mnemonic clues and retrieval practice both help recall prior learning.",
        two: "Research contrasts mnemonic clues with retrieval practice in adults learning specific facts.",
    }
    with setup_runtime(monkeypatch, provider) as (deps, fetched):
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(200, text=article(pages[str(r.url)]))
            )
        ) as client:
            first = await frontier.search_frontier(
                "mnemonic clues", target_yield=2, client=client, **deps
            )
            second = await frontier.expand_frontier(
                first.frontier_id, strategy="deepen_terms", client=client, **deps
            )
            repeated = await frontier.expand_frontier(
                first.frontier_id, next_queries=["Retrieval   Practice"], client=client, **deps
            )
        assert provider.calls == ["mnemonic clues", "retrieval practice"]
        assert fetched == {one: 1, two: 1}
        assert first.evidence_id != second.evidence_id
        assert [p.url for p in first.results] == [one]
        assert {p.url for p in second.results} == {one, two}
        assert {p.url for p in repeated.results} == {one, two}
        assert second.saturation_diagnosis.status == "satisfied"
        assert repeated.next_hops["skipped_queries"] == ["Retrieval   Practice"]
        assert len(deps["store"].get_evidence(first.evidence_id)["payload"]["results"]) == 1
        assert len(deps["store"].list_frontier_queries(first.frontier_id)) == 2
        for p in second.results:
            doc = deps["store"].get_cached_document(p.url)
            assert doc.content_text[slice(*p.char_span)] == p.excerpt


async def test_active_constraints_failure_accounting_and_relax(monkeypatch):
    host = "https://notice.example"
    urls = [host + p for p in ("/open", "/closed", "/unknown", "/js", "/wall", "/limited")]
    provider = Provider({"opportunities": urls})
    pages = {
        "/open": article(
            "Application period: 2025-12-01 ~ 2099-12-20. Browse opportunities and submit an application online."
        ),
        "/closed": article(
            "Public grant application period: 2001-05-01 ~ 2001-05-30. Applications are closed."
        ),
        "/unknown": article(
            "Learn about grant opportunities and flexible grants for historians and support for archives."
        ),
        "/js": '<html><title>Loading</title><div id="root"></div><noscript>Please enable JavaScript</noscript></html>',
    }

    def response(r):
        if r.url.path == "/wall":
            return httpx.Response(403)
        if r.url.path == "/limited":
            return httpx.Response(429)
        return httpx.Response(200, text=pages[r.url.path])

    with setup_runtime(monkeypatch, provider) as (deps, fetched):
        async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
            out = await frontier.search_frontier(
                "opportunities", must_be_active=True, client=client, **deps
            )
            relaxed = await frontier.expand_frontier(
                out.frontier_id,
                next_queries=["opportunities"],
                relax_constraints={"must_be_active": False},
                client=client,
                **deps,
            )
        assert {p.url for p in out.results} == {urls[0]}
        assert out.coverage.pages_js_required == out.coverage.pages_rejected_wall == 1
        assert out.next_hops["rejections"] == {
            "ACTIVE_UNVERIFIED": 1,
            "EXPIRED": 1,
            "LOGIN_WALL": 1,
            "JS_REQUIRED": 1,
            "RATE_LIMITED": 1,
        }
        assert (
            deps["store"].get_evidence(out.evidence_id)["payload"]["expired"][0]["url"] == urls[1]
        )
        assert {p.url for p in relaxed.results} == {urls[0], urls[2]}
        assert all(c == 1 for c in fetched.values())


async def test_live_excerpt_keeps_the_date_window_even_after_a_long_intro(monkeypatch):
    url = "https://notice.example/fair"
    provider = Provider({"book fair": [url]})
    window = "2025-12-01 ~ 2099-12-20"
    intro = "The book fair has author talks and a large collection of independent publishers. " * 5
    page = article(f"Published: November 5, 2025. {intro} Event dates: {window}.")
    with setup_runtime(monkeypatch, provider) as (deps, _):
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _: httpx.Response(200, text=page))
        ) as client:
            result = await frontier.search_frontier(
                "book fair", temporality="live_window", client=client, **deps
            )
        (passage,) = result.results
        assert f"Event dates: {window}" in passage.excerpt[:260]
        doc = deps["store"].get_cached_document(url)
        assert doc is not None
        assert doc.content_text[slice(*passage.char_span)] == passage.excerpt


async def test_auto_expands_hub_and_prefers_authoritative_repost(monkeypatch):
    hub = "https://library.example/index"
    copy = "https://mirror.example/transcript"
    original = "https://press.gov/original"
    links = [original] + [f"https://neighbor.example/{i}" for i in range(4)]
    hubhtml = article(
        "External hydrograph publications listed in a reading room. "
        + " ".join(f'<a href="{u}">Read article</a>' for u in links)
    )
    copied = article(
        "A detailed hydrograph describes river flow in a catchment and its sediment transport."
    )
    provider = Provider({"hydrograph": [hub, copy]})

    def response(req):
        if str(req.url) == hub:
            return httpx.Response(200, text=hubhtml)
        return (
            httpx.Response(200, text=copied)
            if str(req.url) in {original, copy}
            else httpx.Response(404)
        )

    with setup_runtime(monkeypatch, provider) as (deps, _):
        async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
            out = await frontier.search_frontier(
                "hydrograph", target_yield=3, auto_rings=1, client=client, **deps
            )
        assert out.ring == 1
        assert out.emergent_signals.discovered_hubs[0]["url"] == hub
        assert out.saturation_diagnosis.filtered_duplicate_count == 1
        assert {p.url for p in out.results} == {hub, original}


async def test_budget_keeps_verified_results_and_cancels_slow_fetch(monkeypatch):
    fast, slow = "https://pages.example/fast", "https://pages.example/slow"
    provider = Provider({"pages": [fast, slow]})
    cancelled = False

    async def response(req):
        nonlocal cancelled
        if str(req.url) == slow:
            try:
                await asyncio.sleep(5)
            except asyncio.CancelledError:
                cancelled = True
                raise
        return httpx.Response(200, text=article("A small example page about harvested passages."))

    with setup_runtime(monkeypatch, provider) as (deps, _):
        monkeypatch.setattr(frontier, "WALL_BUDGET_S", 0.25)
        async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
            out = await frontier.search_frontier("pages", client=client, **deps)
        assert cancelled and out.next_hops["deadline_reached"]
        assert out.next_hops["rejections"]["TIMEOUT"] == 1
        assert [p.url for p in out.results] == [fast]


async def test_bad_input_has_no_partial_state(monkeypatch):
    with setup_runtime(monkeypatch, Provider({})) as (deps, _):
        for invalid in (
            {"auto_rings": -1},
            {"queries": [""]},
            {"authority": "other"},
            {"region": "../us"},
            {"langs": ["../en"]},
        ):
            with pytest.raises(PrismError) as err:
                await frontier.search_frontier("topic", **invalid, **deps)
            assert err.value.code == ErrorCode.BAD_INPUT
        with pytest.raises(PrismError) as err:
            await frontier.expand_frontier("fr_missing", **deps)
        assert err.value.code == ErrorCode.NOT_FOUND


async def test_unrelated_tax_articles_do_not_satisfy_fuzzy_goal(monkeypatch):
    goal = "what is it called when you learn a new word and then suddenly see it everywhere"
    urls = ["https://revenue.example/income", "https://property.example/ledger"]
    provider = Provider(
        {goal: urls}, [TermCandidate(canonical_en="personal income tax", confidence=0.98)]
    )
    with setup_runtime(monkeypatch, provider) as (deps, _):
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(
                    200,
                    text=article(
                        "The California tax authority published a new income tax schedule. Read our local property rates."
                    ),
                )
            )
        ) as client:
            out = await frontier.search_frontier(
                goal, target_yield=2, discovery_mode="fuzzy_vocab", client=client, **deps
            )
        assert not out.results
        assert out.saturation_diagnosis.status == "needs_widening"
        assert out.next_hops["rejections"]["LOW_RELEVANCE"] == 2
        assert not out.emergent_signals.discovered_terms


async def test_strict_active_rejects_unlabeled_dates_and_reserve_fills_shortfall(monkeypatch):
    goal = "calendar events"
    single = "https://events.example/some"
    window = "https://city.example/event"
    provider = Provider({goal: [single]})
    reserve = Provider({goal: [window]}, name="ddg_reserve")
    pages = {
        single: article("Calendar events reference an unrelated date in an archive: 2099-12-15."),
        window: article("Calendar events are open for participation from 2025-12-01 ~ 2099-12-15."),
    }
    with setup_runtime(monkeypatch, provider) as (deps, _):
        deps["providers"][reserve.name] = reserve
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda r: httpx.Response(200, text=pages[str(r.url)]))
        ) as client:
            out = await frontier.search_frontier(
                goal, target_yield=1, must_be_active=True, client=client, **deps
            )
        assert [p.url for p in out.results] == [window]
        assert out.next_hops["rejections"]["ACTIVE_UNVERIFIED"] == 1
        assert out.results[0].temporal.date_basis == "range"
        assert provider.calls == reserve.calls == [goal]
        assert len(deps["store"].list_frontier_queries(out.frontier_id)) == 1


async def test_competing_expansions_cannot_repeat_network_work(tmp_path):
    entered, release = asyncio.Event(), asyncio.Event()

    class SlowProvider(Provider):
        async def search(self, pq):
            if pq.query == "unseen query":
                entered.set()
                await release.wait()
            return await super().search(pq)

    provider = SlowProvider({})
    args = {"providers": {"bing_web": provider}, "embedder": PrismEmbedder(force_lexical=True)}
    path = tmp_path / "shared.sqlite"
    with PrismStore(path) as first, PrismStore(path) as second:
        initial = await frontier.search_frontier("initial topic", store=first, **args)
        task = asyncio.create_task(
            frontier.expand_frontier(
                initial.frontier_id, store=first, next_queries=["unseen query"], **args
            )
        )
        try:
            await asyncio.wait_for(entered.wait(), timeout=1)
            with pytest.raises(PrismError) as exc:
                await frontier.expand_frontier(
                    initial.frontier_id, store=second, next_queries=["unseen query"], **args
                )
            assert exc.value.code == ErrorCode.BAD_INPUT
        finally:
            release.set()
            await task
        assert provider.calls == ["initial topic", "unseen query"]
        assert second.get_frontier(initial.frontier_id)["current_ring"] == 1


@dataclass
class TermsByQuery(Provider):
    by_query: dict[str, list[TermCandidate]] = field(default_factory=dict)

    async def search(self, pq):
        result = await super().search(pq)
        return ProviderResult(self.name, result.hits, self.by_query.get(pq.query, []))


async def test_widening_keeps_earlier_terms_in_the_ranked_pool(monkeypatch):
    one = "https://first.example/page"
    kept = TermCandidate(canonical_en="retrieval practice", confidence=0.2)
    flood = [TermCandidate(canonical_en=f"unrelated label {i}", confidence=0.9) for i in range(70)]
    provider = TermsByQuery(
        {"mnemonic clues": [one]},
        by_query={"mnemonic clues": [kept], "broad follow up": flood},
    )
    page = "Mnemonic clues and retrieval practice both help recall prior learning."
    with setup_runtime(monkeypatch, provider) as (deps, _):
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda r: httpx.Response(200, text=article(page)))
        ) as client:
            first = await frontier.search_frontier(
                "mnemonic clues", target_yield=2, client=client, **deps
            )
            second = await frontier.expand_frontier(
                first.frontier_id, next_queries=["broad follow up"], client=client, **deps
            )
    assert [t.canonical_en for t in first.emergent_signals.discovered_terms] == [
        "retrieval practice"
    ]
    assert "retrieval practice" in [
        t.canonical_en for t in second.emergent_signals.discovered_terms
    ]


async def test_search_frontier_does_not_block_event_loop_during_encoding(monkeypatch):
    import time

    import numpy as np

    class _SlowEmbedder(PrismEmbedder):
        def for_search(self):
            return self

        def encode(self, texts, *, kind="passage"):
            time.sleep(0.08)
            return np.ones((len(texts), 4), dtype=np.float32) / 2.0

    goal = "mnemonic clues"
    one = "https://first.example/page"
    provider = Provider({goal: [one]})
    with setup_runtime(monkeypatch, provider) as (deps, _):
        deps["embedder"] = _SlowEmbedder(force_lexical=False)
        ticks = 0
        done = asyncio.Event()

        async def heartbeat():
            nonlocal ticks
            while not done.is_set():
                ticks += 1
                await asyncio.sleep(0.015)

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(200, text=article("Mnemonic clues help recall."))
            )
        ) as client:
            beat = asyncio.create_task(heartbeat())
            try:
                out = await frontier.search_frontier(goal, target_yield=1, client=client, **deps)
            finally:
                done.set()
                await beat
    assert [p.url for p in out.results] == [one]
    assert ticks >= 5


async def test_verbose_query_compression_and_direct_url_priority(monkeypatch):
    goal = (
        "2026년 12월 3일 서울시에서 청년이 월세 지원을 신청할 수 있는 사업이 있으면 "
        "접수 기간과 마감일을 찾아라."
    )
    gnews_urls = [f"https://news.google.com/rss/articles/CBMiTest{i}" for i in range(30)]
    direct = "https://housing.seoul.go.kr/rent-2026"
    seen_queries: list[str] = []
    fetched: list[str] = []

    class CaptureProvider:
        name = "naver_web"
        supports_terms = False

        async def search(self, pq):
            seen_queries.append(pq.query)
            from prism_search.providers.base import ProviderResult

            if pq.query == goal:
                return ProviderResult(
                    self.name,
                    [
                        SearchHit(url=u, title="Google News", provider="gnews_rss")
                        for u in gnews_urls
                    ],
                    [],
                )
            return ProviderResult(
                self.name,
                [SearchHit(url=direct, title="서울시 청년 월세 지원", provider=self.name)],
                [],
            )

    monkeypatch.setattr(frontier, "MAX_PAGE_CANDIDATES", 5)
    with setup_runtime(monkeypatch, CaptureProvider()) as (deps, _):
        deps["providers"] = {"naver_web": CaptureProvider()}
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda r: (
                    fetched.append(str(r.url)),
                    httpx.Response(
                        200,
                        text=article(
                            "서울시 청년 월세 지원 접수 기간: 2026.12.01 ~ 2026.12.31 마감일 안내"
                        ),
                    ),
                )[1]
            )
        ) as client:
            out = await frontier.search_frontier(
                goal,
                region="kr",
                queries=[goal],
                must_be_active=True,
                target_yield=1,
                client=client,
                **deps,
            )
    assert len(seen_queries) == 2
    assert seen_queries[1] != goal and len(seen_queries[1]) < len(goal)
    assert fetched[0] == direct
    assert [p.url for p in out.results] == [direct]


async def test_zero_hit_prior_query_does_not_block_shortened_expansion_in_neural_mode(monkeypatch):
    import math

    import numpy as np

    long_goal = "long verbose zero hit query wording"
    short_q = "short keyword"
    hit_url = "https://official.example/notice"

    class _E5LikeEmbedder(PrismEmbedder):
        scoring_mode = "fake-onnx"

        def for_search(self):
            return self

        def encode(self, texts, *, kind="passage"):
            vecs = []
            for t in texts:
                if "short" in t or "official" in t:
                    # cos with [1, 0, 0] is 0.92 (> 0.88 threshold, < 0.965 direct cap)
                    vecs.append([0.92, math.sqrt(1 - 0.92**2), 0.0])
                else:
                    vecs.append([1.0, 0.0, 0.0])
            return np.asarray(vecs, dtype=np.float32)

    provider = Provider({long_goal: [], short_q: [hit_url]})
    with setup_runtime(monkeypatch, provider) as (deps, _):
        deps["embedder"] = _E5LikeEmbedder(force_lexical=False)
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(200, text=article("Official short keyword announcement."))
            )
        ) as client:
            first = await frontier.search_frontier(
                long_goal, queries=[long_goal], client=client, **deps
            )
            assert first.results == []
            second = await frontier.expand_frontier(
                first.frontier_id, next_queries=[short_q], client=client, **deps
            )
    assert short_q not in second.next_hops["skipped_queries"]
    assert [p.url for p in second.results] == [hit_url]


async def test_expand_frontier_relax_constraints_preserves_include_domains(monkeypatch):
    goal = "release changelog"
    provider = Provider({goal: ["https://docs.example.org/changelog"]})
    with setup_runtime(monkeypatch, provider) as (deps, _):
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(200, text=article("No matching dates on this page."))
            )
        ) as client:
            first = await frontier.search_frontier(
                goal,
                must_be_active=True,
                include_domains=["docs.example.org"],
                client=client,
                **deps,
            )
            await frontier.expand_frontier(
                first.frontier_id,
                next_queries=["latest release changelog"],
                relax_constraints={"must_be_active": False},
                client=client,
                **deps,
            )
            saved = deps["store"].get_frontier(first.frontier_id)
    assert saved is not None
    assert saved["constraints"]["include_domains"] == ["docs.example.org"]
    assert saved["constraints"]["must_be_active"] is False
