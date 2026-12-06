"""Bing anti-bot poisoning guard and market cookies."""

from __future__ import annotations

import httpx
import pytest

from prism_search.contracts import ErrorCode, PrismError, SearchHit
from prism_search.providers.base import ProviderQuery
from prism_search.providers.bing import BingWebProvider, drop_incoherent_hits
from prism_search.regions import load_region_pack


def _hit(title: str, snippet: str = "") -> SearchHit:
    return SearchHit(
        url=f"https://example.com/{abs(hash(title))}",
        title=title,
        snippet=snippet,
        provider="bing_web",
    )


def test_keeps_related_hits_and_reranks() -> None:
    hits = [
        _hit("Payment plans for individuals - IRS"),
        _hit("Smithsonian exhibitions in December", "Visit special exhibitions"),
        _hit("Exhibitions | Smithsonian Institution"),
    ]
    kept = drop_incoherent_hits("Smithsonian special exhibitions December 2026", hits)
    assert [h.title for h in kept] == [hits[1].title, hits[2].title]
    assert [h.rank for h in kept] == [1, 2]


def test_raises_when_every_hit_is_unrelated() -> None:
    hits = [_hit("Looker Studio の使い方"), _hit("高市内閣 主要政策")]
    with pytest.raises(PrismError) as err:
        drop_incoherent_hits("ドップラー効果 救急車", hits)
    assert err.value.code == ErrorCode.UPSTREAM_BROKEN


def test_cjk_single_shared_word_is_not_enough() -> None:
    hits = [_hit("서울시 Seoul City 공식 계정")]
    with pytest.raises(PrismError):
        drop_incoherent_hits("서울 청년 월세 지원 신청", hits)
    assert drop_incoherent_hits("서울 청년 월세 지원 신청", [_hit("서울시 청년월세지원 신청 안내")])


async def test_sends_market_cookies() -> None:
    seen: dict[str, str] = {}

    def router(request: httpx.Request) -> httpx.Response:
        seen["cookie"] = request.headers.get("cookie", "")
        seen["lang"] = request.headers.get("accept-language", "")
        return httpx.Response(
            200,
            text='<li class="b_algo"><h2><a href="https://example.jp/a">ドップラー効果とは 救急車</a></h2></li>',
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(router)) as client:
        pq = ProviderQuery(
            query="ドップラー効果 救急車", region=load_region_pack("jp"), langs=["ja"]
        )
        res = await BingWebProvider(client=client).search(pq)
    assert len(res.hits) == 1
    assert "_EDGE_CD=m=ja-jp&u=ja" in seen["cookie"]
    assert "_EDGE_S=mkt=ja-jp&ui=ja" in seen["cookie"]
    assert seen["lang"].startswith("ja-jp")


async def test_incoherent_bing_hits_do_not_trip_circuit_breaker() -> None:
    from prism_search.contracts import ErrorCode
    from prism_search.providers.base import run_providers_quorum
    from prism_search.store import PrismStore

    decoy_html = '<li class="b_algo"><h2><a href="https://example.com/stock">Albemarle Earnings Report</a></h2></li>'
    with PrismStore(ephemeral=True) as store:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _r: httpx.Response(200, text=decoy_html))
        ) as client:
            bing = BingWebProvider(client=client)
            pq = ProviderQuery(
                query="PostgreSQL 15 schema CREATE",
                region=load_region_pack("eu"),
                langs=["de", "en"],
            )
            for _ in range(4):
                _hits, _terms, attempts = await run_providers_quorum([bing], pq, health=store)
                assert attempts[0].error_code == ErrorCode.UPSTREAM_BROKEN.value
                assert not store.is_benched("bing_web")
