"""Offline tests for the keyless Yahoo! JAPAN web search provider."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from prism_search.contracts import ErrorCode, PrismError
from prism_search.providers import yahoo_jp
from prism_search.providers.base import ProviderQuery
from prism_search.providers.yahoo_jp import (
    DEFAULT_429_BENCH_S,
    YahooJapanWebProvider,
    parse_yahoo_jp_html,
)
from prism_search.regions import load_region_pack

FIXTURE = Path(__file__).parent / "fixtures" / "yahoo_jp_search.html"

SYNTHETIC_HTML = """
<div class="sw-CardBase">
  <a class="sw-Card__titleInner" href="https://search.yahoo.co.jp/video/search?p=x">
    <h3><span>Video search</span></h3>
  </a>
  <p class="sw-Card__summary">internal vertical</p>
</div>
<div class="sw-CardBase">
  <a class="sw-Card__titleInner" href="https://example.org/a">
    <h3><span>Example A</span></h3>
  </a>
  <p class="sw-Card__summary">first summary</p>
</div>
<div class="sw-CardBase">
  <a class="sw-Card__titleInner" href="https://example.org/a">
    <h3><span>Example A duplicate</span></h3>
  </a>
</div>
<div class="sw-CardBase">
  <a class="sw-Card__titleInner" href="https://example.net/b">
    <h3><span>Example B</span></h3>
  </a>
</div>
"""


@pytest.fixture(autouse=True)
def no_request_spacing(monkeypatch):
    monkeypatch.setattr(YahooJapanWebProvider, "min_interval_s", 0.0)
    monkeypatch.setattr(YahooJapanWebProvider, "_next_slot", 0.0)


@pytest.fixture
def query():
    return ProviderQuery("temps composés", load_region_pack("jp"), ["fr"])


@pytest.fixture(scope="module")
def captured_html() -> str:
    return FIXTURE.read_text(encoding="utf-8")


def test_parse_captured_page(captured_html):
    hits = parse_yahoo_jp_html(captured_html)
    assert len(hits) == 5
    assert hits[0].url == "https://site1.example.org/result-1"
    assert all(hit.title for hit in hits)
    assert [hit.rank for hit in hits] == [1, 2, 3, 4, 5]
    assert all("yahoo.co.jp" not in hit.url for hit in hits)
    assert all(hit.provider == "yahoo_jp_web" for hit in hits)
    assert hits[0].snippet
    assert hits[1].url == "https://video.example.com/result-2?v=demo"
    assert len(parse_yahoo_jp_html(captured_html, limit=2)) == 2


def test_synthetic_skips_internal_dedupes_and_allows_missing_summary():
    hits = parse_yahoo_jp_html(SYNTHETIC_HTML)
    assert [hit.url for hit in hits] == [
        "https://example.org/a",
        "https://example.net/b",
    ]
    assert [hit.rank for hit in hits] == [1, 2]
    assert hits[0].title == "Example A"
    assert hits[0].snippet == "first summary"
    assert hits[1].snippet == ""
    assert all("yahoo.co.jp" not in hit.url for hit in hits)


def test_provider_metadata():
    assert YahooJapanWebProvider.name == "yahoo_jp_web"
    assert YahooJapanWebProvider.supports_terms is False


async def test_provider_returns_hits_with_wire_params(query):
    seen: dict[str, str] = {}
    page = (
        '<div class="sw-CardBase">'
        '<a class="sw-Card__titleInner" href="https://example.jp/answer">'
        "<h3><span>答え</span></h3></a>"
        '<p class="sw-Card__summary">概要</p>'
        "</div>"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        seen["host"] = request.url.host
        seen["path"] = request.url.path
        seen["p"] = request.url.params["p"]
        seen["ei"] = request.url.params["ei"]
        seen["lang"] = request.headers.get("accept-language", "")
        return httpx.Response(200, text=page)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await YahooJapanWebProvider(client=client).search(query)

    assert seen == {
        "host": "search.yahoo.co.jp",
        "path": "/search",
        "p": "temps composés",
        "ei": "UTF-8",
        "lang": "fr,ja;q=0.8,en;q=0.7",
    }
    assert result.provider == "yahoo_jp_web"
    assert result.hits[0].provider == "yahoo_jp_web"
    assert result.hits[0].lang == "fr"


async def test_provider_rate_limited(query):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"retry-after": "30"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(PrismError) as err:
            await YahooJapanWebProvider(client=client).search(query)
    assert err.value.code == ErrorCode.RATE_LIMITED
    assert err.value.retry_after_s == 30


async def test_provider_upstream_broken(query):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(PrismError) as err:
            await YahooJapanWebProvider(client=client).search(query)
    assert err.value.code == ErrorCode.UPSTREAM_BROKEN


async def test_provider_rate_limited_without_retry_after_benches_long(query):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(PrismError) as err:
            await YahooJapanWebProvider(client=client).search(query)
    assert err.value.code == ErrorCode.RATE_LIMITED
    assert err.value.retry_after_s == DEFAULT_429_BENCH_S


def test_request_spacing_reserves_sequential_slots(monkeypatch):
    clock = {"now": 100.0}
    monkeypatch.setattr(yahoo_jp.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(YahooJapanWebProvider, "min_interval_s", 1.5)
    monkeypatch.setattr(YahooJapanWebProvider, "max_queue_wait_s", 3.0)

    assert YahooJapanWebProvider._reserve_slot() == 0.0
    assert YahooJapanWebProvider._reserve_slot() == pytest.approx(1.5)
    assert YahooJapanWebProvider._reserve_slot() == pytest.approx(3.0)
    # A fourth request would queue 4.5 s: refused without reserving a slot.
    with pytest.raises(PrismError) as err:
        YahooJapanWebProvider._reserve_slot()
    assert err.value.code == ErrorCode.RATE_LIMITED
    assert err.value.retry_after_s == 5
    clock["now"] = 103.0
    assert YahooJapanWebProvider._reserve_slot() == pytest.approx(1.5)


async def test_zero_limit_skips_network(query):
    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
        raise AssertionError("no request expected")

    query.limit = 0
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await YahooJapanWebProvider(client=client).search(query)
    assert result.hits == []
