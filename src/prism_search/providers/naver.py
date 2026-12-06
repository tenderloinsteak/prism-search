"""Naver Web & View providers: keyless HTML scraping + opt-in free Naver Open API."""

from __future__ import annotations

import asyncio
import html as html_lib
import math
import os
import re
import threading
import time
from typing import Any
from urllib.parse import urlsplit

import httpx
from bs4 import BeautifulSoup, Tag

from prism_search.contracts import ErrorCode, PrismError, SearchHit
from prism_search.providers._endpoint import get_bounded
from prism_search.providers.base import ProviderQuery, ProviderResult

_TAG_RE = re.compile(r"<[^>]+>")
_POSTDATE_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})$")
_NAVER_SR_SUFFIX_RE = re.compile(r"(?: ?새 창 열림)+$")
_NAVER_UI_NOISE = frozenset(
    {"자세히 보기", "Keep에 저장", "Keep에 바로가기", "이미지 보기", "더보기"}
)

_NAVER_SEARCH_URL = "https://search.naver.com/search.naver"
_NAVER_MOBILE_SEARCH_URL = "https://m.search.naver.com/search.naver"
_NAVER_OPENAPI_WEB_URL = "https://openapi.naver.com/v1/search/webkr.json"
_NAVER_OPENAPI_BLOG_URL = "https://openapi.naver.com/v1/search/blog.json"

MIN_INTERVAL_S = 0.85
MAX_QUEUE_WAIT_S = 3.0

_DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
}

_BLOCKED_NAVER_HOSTS = frozenset(
    {
        "adcr.naver.com",
        "ader.naver.com",
        "clip.naver.com",
        "dict.naver.com",
        "help.naver.com",
        "keep.naver.com",
        "m.pay.naver.com",
        "map.naver.com",
        "mkt.naver.com",
        "nid.naver.com",
        "pay.naver.com",
        "policy.naver.com",
        "search.naver.com",
        "search.shopping.naver.com",
        "siape.veta.naver.com",
        "ssl.pstatic.net",
        "veta.naver.com",
        "www.navercorp.com",
    }
)


def _clean_naver_text(text: str) -> str:
    cleaned = _NAVER_SR_SUFFIX_RE.sub("", " ".join(text.split())).strip()
    return cleaned


def _strip_html_tags(raw: str) -> str:
    if not raw:
        return ""
    cleaned = _TAG_RE.sub("", raw)
    cleaned = html_lib.unescape(cleaned)
    return " ".join(cleaned.split())


def _is_valid_result_url(url: str) -> bool:
    if not url:
        return False
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        return False
    host = parts.hostname.lower()
    if host in _BLOCKED_NAVER_HOSTS:
        return False
    if host == "www.naver.com" and (parts.path in {"", "/"} or parts.path.startswith("/more")):
        return False
    return not (host == "kin.naver.com" and "questionForSearch" in parts.path)


def _extract_snippet_from_block(block: Tag, title_text: str) -> str:
    for selector in (
        "div.dsc_txt",
        "a.dsc_link",
        "div.total_dsc",
        "div.dsc_area",
        "div.api_txt_lines.dsc_txt",
        "p.dsc_txt",
        "span.dsc_txt",
    ):
        el = block.select_one(selector)
        if el is not None:
            txt = " ".join(el.get_text(" ", strip=True).split())
            if txt and txt != title_text:
                return txt
    return ""


def _extract_date_from_block(block: Tag) -> str | None:
    for selector in ("span.sub", "span.sub_time", "span.date", "span.txt_date"):
        el = block.select_one(selector)
        if el is not None:
            txt = " ".join(el.get_text(" ", strip=True).split())
            if txt:
                return txt
    return None


def _is_ad_block(block: Tag) -> bool:
    for node in (block, *block.parents):
        if not isinstance(node, Tag):
            continue
        classes = " ".join(node.get("class") or []).lower()
        if "ad_area" in classes or "power_link" in classes or "sp_nadvert" in classes:
            return True
    return False


def _extract_modern_card(block: Tag) -> tuple[str, str, str, str | None] | None:
    """Extract (href, title, snippet, published_at) from a 2026 sds-comps/fds card."""
    if _is_ad_block(block):
        return None
    href = ""
    title = ""
    snippet = ""
    for a in block.select("a[href]"):
        if a.find_parent(class_="sds-comps-profile"):
            continue
        cand_href = str(a.get("href") or "").strip()
        if not _is_valid_result_url(cand_href):
            continue
        txt = _clean_naver_text(a.get_text(" ", strip=True))
        if not txt or len(txt) < 4 or txt in _NAVER_UI_NOISE:
            continue
        if not href:
            href = cand_href
            title = txt
        elif cand_href == href and not snippet and txt != title:
            snippet = txt
    if not href or not title:
        return None

    pub_date: str | None = None
    sub = block.select_one(".sds-comps-profile-info-subtexts")
    if sub is not None:
        raw_sub = _clean_naver_text(sub.get_text(" ", strip=True))
        if raw_sub and any(ch.isdigit() for ch in raw_sub):
            pub_date = raw_sub

    if not snippet:
        snippet = _extract_snippet_from_block(block, title)
    return href, title, snippet, pub_date


def _extract_flick_card(block: Tag) -> tuple[str, str, str] | None:
    """Extract (href, title, snippet) from a carousel/flicking organic card."""
    if _is_ad_block(block):
        return None
    best_href = ""
    texts: list[str] = []
    for a in block.select("a[href]"):
        cand_href = str(a.get("href") or "").strip()
        if not _is_valid_result_url(cand_href):
            continue
        txt = _clean_naver_text(a.get_text(" ", strip=True))
        if not txt or len(txt) < 2 or txt in _NAVER_UI_NOISE:
            continue
        if not best_href:
            best_href = cand_href
        if cand_href == best_href and txt not in texts:
            texts.append(txt)
    if not best_href or not texts:
        return None
    title = max(texts[:2], key=len) if len(texts) >= 2 and len(texts[0]) < 4 else texts[0]
    if len(title) < 4:
        return None
    snippet = texts[1] if len(texts) > 1 and texts[1] != title else ""
    return best_href, title, snippet


def parse_naver_html(html: str, provider_name: str, limit: int = 10) -> list[SearchHit]:
    """Parse Naver search HTML (`where=web` or `where=view`) into normalized SearchHits."""
    if not html or limit <= 0:
        return []

    soup = BeautifulSoup(html, "lxml")
    scope = soup.select_one("#main_pack") or soup
    hits: list[SearchHit] = []
    seen_urls: set[str] = set()

    # Pass 1a: structured legacy result cards used across classic HTML and fixtures
    blocks = scope.select("li.bx, div.total_wrap, div.web_wrap, div.view_wrap, div.detail_box")
    title_selectors = (
        "a.link_tit[href]",
        "a.title_link[href]",
        "a.api_txt_lines.total_tit[href]",
        "div.total_tit a[href]",
        "div.title_area a[href]",
        "a.lnk_tit[href]",
    )

    for block in blocks:
        if len(hits) >= limit:
            break
        if _is_ad_block(block):
            continue

        link_el: Tag | None = None
        for sel in title_selectors:
            candidate = block.select_one(sel)
            if candidate is not None:
                link_el = candidate
                break
        if link_el is None:
            continue

        href = str(link_el.get("href") or "").strip()
        if not _is_valid_result_url(href) or href in seen_urls:
            continue

        title = _clean_naver_text(link_el.get_text(" ", strip=True))
        if not title:
            continue

        snippet = _clean_naver_text(_extract_snippet_from_block(block, title))
        pub_date = _extract_date_from_block(block)

        seen_urls.add(href)
        hits.append(
            SearchHit(
                url=href,
                title=title,
                snippet=snippet,
                provider=provider_name,
                rank=len(hits) + 1,
                published_at=pub_date,
                lang="ko",
                extra={"source": "html"},
            )
        )

    # Pass 1b: 2026 sds-comps / fds web & UGC result cards inside #main_pack
    if len(hits) < limit:
        modern_blocks: list[Tag] = list(scope.select("div.fds-web-doc-root"))
        for prof in scope.select("div.sds-comps-profile"):
            if prof.find_parent(class_="fds-web-doc-root") is not None:
                continue
            card = prof.find_parent(class_="fds-ugc-ur-desk") or prof.parent
            if isinstance(card, Tag):
                modern_blocks.append(card)
        for block in modern_blocks:
            if len(hits) >= limit:
                break
            parsed = _extract_modern_card(block)
            if parsed is None:
                continue
            href, title, snippet, pub_date = parsed
            if href in seen_urls:
                continue
            seen_urls.add(href)
            hits.append(
                SearchHit(
                    url=href,
                    title=title,
                    snippet=snippet,
                    provider=provider_name,
                    rank=len(hits) + 1,
                    published_at=pub_date,
                    lang="ko",
                    extra={"source": "html_sds"},
                )
            )

    # Pass 1c: organic carousel cards (div.flick_bx)
    if len(hits) < limit:
        for block in scope.select("div.flick_bx"):
            if len(hits) >= limit:
                break
            parsed_flick = _extract_flick_card(block)
            if parsed_flick is None:
                continue
            href, title, snippet = parsed_flick
            if href in seen_urls:
                continue
            seen_urls.add(href)
            hits.append(
                SearchHit(
                    url=href,
                    title=title,
                    snippet=snippet,
                    provider=provider_name,
                    rank=len(hits) + 1,
                    lang="ko",
                    extra={"source": "html_flick"},
                )
            )

    # Pass 2: scoped fallback for minimal/compact HTML layouts without card wrappers
    if not hits:
        for link_el in scope.select("a.link_tit[href], a.title_link[href], a[href]"):
            if len(hits) >= limit:
                break
            href = str(link_el.get("href") or "").strip()
            if not _is_valid_result_url(href) or href in seen_urls:
                continue
            title = _clean_naver_text(link_el.get_text(" ", strip=True))
            if len(title) < 4 or title in _NAVER_UI_NOISE:
                continue
            seen_urls.add(href)
            hits.append(
                SearchHit(
                    url=href,
                    title=title,
                    snippet="",
                    provider=provider_name,
                    rank=len(hits) + 1,
                    lang="ko",
                    extra={"source": "html_fallback"},
                )
            )

    return hits


def parse_naver_openapi_json(
    data: dict[str, Any],
    provider_name: str,
    limit: int = 10,
) -> list[SearchHit]:
    """Parse Naver Open API JSON (`webkr.json` or `blog.json`), stripping `<b>` tags cleanly."""
    if not data or limit <= 0:
        return []

    items = data.get("items") or []
    hits: list[SearchHit] = []
    seen_urls: set[str] = set()

    for item in items:
        if len(hits) >= limit:
            break
        if not isinstance(item, dict):
            continue

        url = str(item.get("link") or item.get("originallink") or "").strip()
        if not url:
            continue
        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            continue
        if url in seen_urls:
            continue

        title = _strip_html_tags(str(item.get("title") or ""))
        snippet = _strip_html_tags(str(item.get("description") or ""))

        published_at: str | None = None
        raw_postdate = str(item.get("postdate") or "").strip()
        if raw_postdate:
            m = _POSTDATE_RE.match(raw_postdate)
            published_at = f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else raw_postdate
        elif item.get("pubDate"):
            published_at = str(item["pubDate"]).strip()

        extra: dict[str, Any] = {"source": "openapi"}
        if item.get("bloggername"):
            extra["bloggername"] = str(item["bloggername"]).strip()

        seen_urls.add(url)
        hits.append(
            SearchHit(
                url=url,
                title=title,
                snippet=snippet,
                provider=provider_name,
                rank=len(hits) + 1,
                published_at=published_at,
                lang="ko",
                extra=extra,
            )
        )

    return hits


def _parse_retry_after(resp: httpx.Response) -> int | None:
    hdr = resp.headers.get("retry-after")
    return int(hdr) if hdr and hdr.isdigit() else None


class _NaverBaseProvider:
    name: str
    supports_terms: bool = False
    _where: str
    _openapi_url: str
    _slot_lock = threading.Lock()
    _next_slot: float = 0.0

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self._client = client

    @classmethod
    def _reserve_slot(cls) -> float:
        """Reserve a sequential slot across Naver web/view to avoid burst 403 blocks."""
        with cls._slot_lock:
            now = time.monotonic()
            slot = max(now, cls._next_slot)
            wait = slot - now
            if wait > MAX_QUEUE_WAIT_S:
                raise PrismError(
                    ErrorCode.RATE_LIMITED,
                    "Naver request spacing queue is full",
                    retry_after_s=max(1, math.ceil(wait)),
                )
            cls._next_slot = slot + MIN_INTERVAL_S
            return wait

    async def search(self, pq: ProviderQuery) -> ProviderResult:
        client_id = os.environ.get("NAVER_CLIENT_ID", "").strip()
        client_secret = os.environ.get("NAVER_CLIENT_SECRET", "").strip()
        use_openapi = bool(client_id and client_secret)

        if not use_openapi and self._client is None:
            wait = self._reserve_slot()
            if wait > 0:
                await asyncio.sleep(wait)

        owns_client = self._client is None
        http = self._client or httpx.AsyncClient(
            headers=_DEFAULT_HEADERS,
            timeout=httpx.Timeout(6.0, connect=3.5),
        )
        try:
            if use_openapi:
                resp = await get_bounded(
                    http,
                    self._openapi_url,
                    params={
                        "query": pq.query,
                        "display": min(max(pq.limit, 1), 100),
                        "start": 1,
                    },
                    headers={
                        "X-Naver-Client-Id": client_id,
                        "X-Naver-Client-Secret": client_secret,
                    },
                )
            else:
                resp = await get_bounded(
                    http,
                    _NAVER_SEARCH_URL,
                    params={
                        "where": self._where,
                        "query": pq.query,
                    },
                    headers=_DEFAULT_HEADERS,
                )
                if resp.status_code == 403:
                    resp = await get_bounded(
                        http,
                        _NAVER_MOBILE_SEARCH_URL,
                        params={
                            "where": f"m_{self._where}",
                            "query": pq.query,
                        },
                        headers=_DEFAULT_HEADERS,
                    )

            if resp.status_code == 429:
                raise PrismError(
                    ErrorCode.RATE_LIMITED,
                    f"Naver ({self.name}) rate limited (HTTP 429)",
                    retry_after_s=_parse_retry_after(resp),
                )
            if resp.status_code == 403:
                raise PrismError(
                    ErrorCode.RATE_LIMITED,
                    f"Naver ({self.name}) throttled (HTTP 403)",
                    retry_after_s=_parse_retry_after(resp) or 30,
                )
            if resp.status_code != 200:
                raise PrismError(
                    ErrorCode.UPSTREAM_BROKEN,
                    f"Naver ({self.name}) returned HTTP {resp.status_code}",
                )

            if use_openapi:
                hits = parse_naver_openapi_json(resp.json(), self.name, limit=pq.limit)
            else:
                hits = parse_naver_html(resp.text, self.name, limit=pq.limit)

            return ProviderResult(provider=self.name, hits=hits, terms=[])
        except PrismError:
            raise
        except httpx.TimeoutException as exc:
            raise PrismError(ErrorCode.TIMEOUT, f"Naver ({self.name}) timed out: {exc}") from exc
        except httpx.HTTPError as exc:
            raise PrismError(
                ErrorCode.UPSTREAM_BROKEN,
                f"Naver ({self.name}) HTTP error: {exc}",
            ) from exc
        finally:
            if owns_client:
                await http.aclose()


class NaverWebProvider(_NaverBaseProvider):
    """Naver Web search provider (`webkr.json` Open API or keyless `where=web`)."""

    name: str = "naver_web"
    supports_terms: bool = False
    _where: str = "web"
    _openapi_url: str = _NAVER_OPENAPI_WEB_URL


class NaverViewProvider(_NaverBaseProvider):
    """Naver View/Blog search provider (`blog.json` Open API or keyless `where=view`)."""

    name: str = "naver_view"
    supports_terms: bool = False
    _where: str = "view"
    _openapi_url: str = _NAVER_OPENAPI_BLOG_URL
