"""Offline tests for Bing News RSS keyless provider."""

from __future__ import annotations

import httpx
import pytest

from prism_search.contracts import ErrorCode, PrismError
from prism_search.providers.base import ProviderQuery
from prism_search.providers.bing_news import BingNewsRssProvider, _resolve_mkt, parse_bing_news_rss
from prism_search.regions import load_region_pack

SAMPLE_RSS = """<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0" xmlns:News="http://www.bing.com/news">
  <channel>
    <item>
      <title>Seoul Winter Light Festival Opens &amp; Welcomes Visitors</title>
      <link>http://www.bing.com/news/apiclick.aspx?ref=FexRss&amp;aid=&amp;tid=abc&amp;url=https%3A%2F%2Fwww.example.org%2Fnews%2Ffestival&amp;c=123</link>
      <description>&lt;p&gt;Runs through &lt;b&gt;Dec 31, 2026&lt;/b&gt;.&lt;/p&gt;</description>
      <pubDate>Thu, 03 Dec 2026 09:30:00 GMT</pubDate>
      <News:Source>Example Times</News:Source>
    </item>
    <item>
      <title>Duplicate URL should collapse</title>
      <link>http://www.bing.com/news/apiclick.aspx?ref=FexRss&amp;url=https%3A%2F%2Fwww.example.org%2Fnews%2Ffestival</link>
      <description>Dup</description>
    </item>
    <item>
      <title>Direct publisher item</title>
      <link>https://museum.example.com/exhibitions/december</link>
      <description>Free entry this month.</description>
    </item>
    <item>
      <title>Missing unwrapped url param</title>
      <link>https://www.bing.com/news/apiclick.aspx?ref=FexRss</link>
      <description>Skip wrapper without target url.</description>
    </item>
  </channel>
</rss>"""


def test_parse_bing_news_rss_unwraps_publisher_urls() -> None:
    hits = parse_bing_news_rss(SAMPLE_RSS, limit=10)
    assert [h.url for h in hits] == [
        "https://www.example.org/news/festival",
        "https://museum.example.com/exhibitions/december",
    ]
    assert hits[0].title == "Seoul Winter Light Festival Opens & Welcomes Visitors"
    assert hits[0].snippet == "Runs through Dec 31, 2026."
    assert hits[0].published_at == "2026-12-03T09:30:00Z"
    assert hits[0].extra["source_name"] == "Example Times"
    assert hits[0].provider == "bing_news_rss"
    assert [h.rank for h in hits] == [1, 2]
    assert parse_bing_news_rss("not xml at all") == []


def test_resolve_mkt_follows_script_lang_and_region() -> None:
    kr = load_region_pack("kr")
    jp = load_region_pack("jp")
    eu = load_region_pack("eu")
    us = load_region_pack("us")
    assert _resolve_mkt(ProviderQuery("서울 축제", kr, ["ko"])) == ("ko-KR", "ko")
    assert _resolve_mkt(ProviderQuery("東京 特別展", jp, ["ja"])) == ("ja-JP", "ja")
    assert _resolve_mkt(ProviderQuery("Paris expo", eu, ["fr", "en"])) == ("fr-FR", "fr")
    assert _resolve_mkt(ProviderQuery("Berlin Kultur", eu, ["de", "en"])) == ("de-DE", "de")
    assert _resolve_mkt(ProviderQuery("Smithsonian", us, ["en"])) == ("en-US", "en")


async def test_bing_news_provider_http_and_error_handling() -> None:
    us = load_region_pack("us")
    pq = ProviderQuery("Smithsonian exhibition", us, ["en"], limit=5)

    def ok_router(request: httpx.Request) -> httpx.Response:
        assert request.url.params["format"] == "rss"
        assert request.url.params["mkt"] == "en-US"
        return httpx.Response(200, text=SAMPLE_RSS)

    async with httpx.AsyncClient(transport=httpx.MockTransport(ok_router)) as client:
        res = await BingNewsRssProvider(client=client).search(pq)
    assert len(res.hits) == 2
    assert res.hits[0].lang == "en"

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(429, headers={"retry-after": "60"}))
    ) as client:
        with pytest.raises(PrismError) as exc:
            await BingNewsRssProvider(client=client).search(pq)
    assert exc.value.code == ErrorCode.RATE_LIMITED
    assert exc.value.retry_after_s == 60
