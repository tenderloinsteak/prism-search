"""Google News RSS keyless search provider using declarative Region Pack parameters."""

from __future__ import annotations

import base64
import binascii
import datetime as dt
import email.utils
import html as html_lib
import re
import warnings
import xml.etree.ElementTree as ET
from typing import Any
from urllib.parse import urlsplit

import httpx
from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning

from prism_search.contracts import ErrorCode, PrismError, SearchHit
from prism_search.providers._endpoint import get_bounded
from prism_search.providers.base import ProviderQuery, ProviderResult

_GNEWS_RSS_URL = "https://news.google.com/rss/search"
_GNEWS_ARTICLE_RE = re.compile(r"^https?://news\.google\.com/rss/articles/([A-Za-z0-9_-]+)")
_ASCII_URL_RE = re.compile(rb"https?://[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]+")


def try_decode_gnews_url(url: str) -> str | None:
    """Decode legacy unencrypted Google News RSS protobuf URLs offline (no external RPC)."""
    m = _GNEWS_ARTICLE_RE.match((url or "").strip())
    if not m:
        return None
    token = m.group(1)
    padded = token + "=" * (-len(token) % 4)
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
    except (UnicodeEncodeError, binascii.Error, ValueError):
        return None
    for match in _ASCII_URL_RE.finditer(raw):
        try:
            candidate = match.group(0).decode("ascii")
        except UnicodeDecodeError:
            continue
        parts = urlsplit(candidate)
        host = (parts.hostname or "").lower()
        if (
            parts.scheme in {"http", "https"}
            and "." in host
            and host != "news.google.com"
            and not host.endswith(".news.google.com")
        ):
            return candidate
    return None


_DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/rss+xml,application/xml,text/xml;q=0.9,*/*;q=0.8",
}


def _clean_description(raw_desc: str) -> str:
    if not raw_desc:
        return ""
    unescaped = html_lib.unescape(raw_desc)
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)
        text = BeautifulSoup(unescaped, "lxml").get_text(" ", strip=True)
    text = text.replace("\xa0", " ")
    return " ".join(text.split())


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


def parse_gnews_rss(xml_text: str, limit: int = 10) -> list[SearchHit]:
    """Parse Google News RSS XML into normalized SearchHits."""
    if not xml_text or not xml_text.strip() or limit <= 0:
        return []

    hits: list[SearchHit] = []
    seen_urls: set[str] = set()

    try:
        root = ET.fromstring(xml_text.strip())
    except ET.ParseError:
        return []

    for item in root.findall(".//item"):
        if len(hits) >= limit:
            break

        raw_link = (item.findtext("link") or "").strip()
        if not raw_link:
            continue
        link = try_decode_gnews_url(raw_link) or raw_link
        parts = urlsplit(link)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            continue
        if link in seen_urls:
            continue

        raw_title = item.findtext("title") or ""
        title = " ".join(html_lib.unescape(raw_title).split())

        raw_desc = item.findtext("description") or ""
        snippet = _clean_description(raw_desc)

        raw_pub = (item.findtext("pubDate") or "").strip()
        published_at = _normalize_pub_date(raw_pub) if raw_pub else None

        extra: dict[str, Any] = {}
        if link != raw_link:
            extra["gnews_wrapper"] = raw_link
        if raw_pub:
            extra["raw_pub_date"] = raw_pub
        source_el = item.find("source")
        if source_el is not None:
            source_name = " ".join((source_el.text or "").split())
            if source_name:
                extra["source_name"] = source_name
            source_url = (source_el.attrib.get("url") or "").strip()
            if source_url:
                extra["source_url"] = source_url

        seen_urls.add(link)
        hits.append(
            SearchHit(
                url=link,
                title=title,
                snippet=snippet,
                provider="gnews_rss",
                rank=len(hits) + 1,
                published_at=published_at,
                extra=extra,
            )
        )

    return hits


class GoogleNewsRssProvider:
    """Keyless Google News RSS search provider configured via `pq.region.gnews_params`."""

    name: str = "gnews_rss"
    supports_terms: bool = False

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self._client = client

    async def search(self, pq: ProviderQuery) -> ProviderResult:
        params: dict[str, str] = {"hl": "en-US", "gl": "US", "ceid": "US:en"}
        params.update(pq.region.gnews_params)
        params["q"] = pq.query

        owns_client = self._client is None
        http = self._client or httpx.AsyncClient(
            headers=_DEFAULT_HEADERS,
            timeout=httpx.Timeout(6.0, connect=3.5),
        )
        try:
            resp = await get_bounded(http, _GNEWS_RSS_URL, params=params, headers=_DEFAULT_HEADERS)
            if resp.status_code == 429:
                hdr = resp.headers.get("retry-after")
                retry_s = int(hdr) if hdr and hdr.isdigit() else None
                raise PrismError(
                    ErrorCode.RATE_LIMITED,
                    "Google News RSS rate limited (HTTP 429)",
                    retry_after_s=retry_s,
                )
            if resp.status_code != 200:
                raise PrismError(
                    ErrorCode.UPSTREAM_BROKEN,
                    f"Google News RSS returned HTTP {resp.status_code}",
                )

            hits = parse_gnews_rss(resp.text, limit=pq.limit)
            hl = params.get("hl", "")
            lang = hl.split("-")[0].lower() if hl else (pq.langs[0] if pq.langs else None)
            if lang:
                for hit in hits:
                    hit.lang = lang
            return ProviderResult(provider=self.name, hits=hits, terms=[])
        except PrismError:
            raise
        except httpx.TimeoutException as exc:
            raise PrismError(ErrorCode.TIMEOUT, f"Google News RSS timed out: {exc}") from exc
        except httpx.HTTPError as exc:
            raise PrismError(
                ErrorCode.UPSTREAM_BROKEN,
                f"Google News RSS HTTP error: {exc}",
            ) from exc
        finally:
            if owns_client:
                await http.aclose()
