"""Bing News RSS keyless direct-publisher search provider."""

from __future__ import annotations

import datetime as dt
import email.utils
import html as html_lib
import re
import warnings
import xml.etree.ElementTree as ET
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning

from prism_search import CLIENT_USER_AGENT
from prism_search.contracts import ErrorCode, PrismError, SearchHit
from prism_search.providers._endpoint import get_bounded, web_url
from prism_search.providers.base import ProviderQuery, ProviderResult

_BING_NEWS_RSS_URL = "https://www.bing.com/news/search"
_HANGUL_RE = re.compile(r"[\uac00-\ud7a3]")
_KANA_RE = re.compile(r"[\u3040-\u30ff]")

_LANG_TO_MKT = {
    "ko": "ko-KR",
    "ja": "ja-JP",
    "de": "de-DE",
    "fr": "fr-FR",
    "zh": "zh-CN",
}

_CC_TO_MKT = {
    "KR": "ko-KR",
    "JP": "ja-JP",
    "DE": "de-DE",
    "FR": "fr-FR",
    "GB": "en-GB",
    "UK": "en-GB",
    "US": "en-US",
}


def _resolve_mkt(pq: ProviderQuery) -> tuple[str, str]:
    """Derive a Bing News market code and base language from query text and RegionPack."""
    if _HANGUL_RE.search(pq.query):
        return "ko-KR", "ko"
    if _KANA_RE.search(pq.query):
        return "ja-JP", "ja"
    cc = str(pq.region.bing_params.get("cc") or "US").upper()
    if pq.langs:
        lang = pq.langs[0].split("-")[0].lower()
        if lang in _LANG_TO_MKT:
            return _LANG_TO_MKT[lang], lang
        if lang == "en":
            return ("en-GB" if cc == "GB" else "en-US"), "en"
    if cc in _CC_TO_MKT:
        mkt = _CC_TO_MKT[cc]
        return mkt, mkt.split("-")[0]
    return "en-US", "en"


def _unwrap_bing_news_url(raw_url: str) -> str | None:
    cleaned = web_url(raw_url)
    if not cleaned:
        return None
    parts = urlsplit(cleaned)
    host = (parts.hostname or "").lower()
    if host == "bing.com" or host.endswith(".bing.com"):
        qs = parse_qs(parts.query)
        target = (qs.get("url") or [""])[0].strip()
        return web_url(target) if target else None
    return cleaned


def _clean_description(raw_desc: str) -> str:
    if not raw_desc:
        return ""
    unescaped = html_lib.unescape(raw_desc)
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)
        text = BeautifulSoup(unescaped, "lxml").get_text(" ", strip=True)
    cleaned = " ".join(text.replace("\xa0", " ").split())
    return re.sub(r"\s+([.,;!?])", r"\1", cleaned)


def _normalize_pub_date(raw_pub: str) -> str | None:
    cleaned = raw_pub.strip()
    if not cleaned:
        return None
    try:
        parsed = email.utils.parsedate_to_datetime(cleaned)
    except (TypeError, ValueError):
        return cleaned
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.UTC)
    return parsed.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_bing_news_rss(xml_text: str, limit: int = 10) -> list[SearchHit]:
    """Parse Bing News RSS XML into SearchHits with unwrapped publisher URLs."""
    if not xml_text or not xml_text.strip() or limit <= 0:
        return []

    try:
        root = ET.fromstring(xml_text.strip())
    except ET.ParseError:
        return []

    hits: list[SearchHit] = []
    seen_urls: set[str] = set()

    for item in root.findall(".//item"):
        if len(hits) >= limit:
            break
        raw_link = (item.findtext("link") or "").strip()
        url = _unwrap_bing_news_url(raw_link)
        if not url or url in seen_urls:
            continue

        title = " ".join(html_lib.unescape(item.findtext("title") or "").split())
        if not title:
            continue
        snippet = _clean_description(item.findtext("description") or "")
        raw_pub = (item.findtext("pubDate") or "").strip()
        published_at = _normalize_pub_date(raw_pub) if raw_pub else None

        extra: dict[str, Any] = {}
        if raw_pub:
            extra["raw_pub_date"] = raw_pub
        for child in item:
            if child.tag.endswith("Source") and child.text:
                extra["source_name"] = " ".join(child.text.split())
                break

        seen_urls.add(url)
        hits.append(
            SearchHit(
                url=url,
                title=title,
                snippet=snippet,
                provider="bing_news_rss",
                rank=len(hits) + 1,
                published_at=published_at,
                extra=extra,
            )
        )

    return hits


class BingNewsRssProvider:
    """Keyless Bing News RSS search provider returning direct publisher URLs."""

    name: str = "bing_news_rss"
    supports_terms: bool = False

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self._client = client

    async def search(self, pq: ProviderQuery) -> ProviderResult:
        if pq.limit <= 0:
            return ProviderResult(self.name, [], [])

        mkt, lang = _resolve_mkt(pq)
        params = {
            "q": pq.query,
            "format": "rss",
            "mkt": mkt,
        }
        headers = {
            "User-Agent": CLIENT_USER_AGENT,
            "Accept": "application/rss+xml,application/xml,text/xml;q=0.9,*/*;q=0.8",
        }

        owns_client = self._client is None
        http = self._client or httpx.AsyncClient(
            headers=headers,
            timeout=httpx.Timeout(6.0, connect=3.5),
        )
        try:
            resp = await get_bounded(http, _BING_NEWS_RSS_URL, params=params, headers=headers)
            if resp.status_code == 429:
                hdr = resp.headers.get("retry-after")
                retry_s = int(hdr) if hdr and hdr.isdigit() else None
                raise PrismError(
                    ErrorCode.RATE_LIMITED,
                    "Bing News RSS rate limited (HTTP 429)",
                    retry_after_s=retry_s,
                )
            if resp.status_code != 200:
                raise PrismError(
                    ErrorCode.UPSTREAM_BROKEN,
                    f"Bing News RSS returned HTTP {resp.status_code}",
                )

            hits = parse_bing_news_rss(resp.text, limit=pq.limit)
            for hit in hits:
                hit.lang = lang
            return ProviderResult(provider=self.name, hits=hits, terms=[])
        except PrismError:
            raise
        except httpx.TimeoutException as exc:
            raise PrismError(ErrorCode.TIMEOUT, f"Bing News RSS timed out: {exc}") from exc
        except httpx.HTTPError as exc:
            raise PrismError(
                ErrorCode.UPSTREAM_BROKEN,
                f"Bing News RSS HTTP error: {exc}",
            ) from exc
        finally:
            if owns_client:
                await http.aclose()
