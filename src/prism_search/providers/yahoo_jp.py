"""Yahoo! JAPAN keyless web search provider parsed from `search.yahoo.co.jp` HTML."""

from __future__ import annotations

import asyncio
import threading
import time
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from prism_search.contracts import ErrorCode, PrismError, SearchHit
from prism_search.providers._endpoint import get_bounded
from prism_search.providers.base import ProviderQuery, ProviderResult

_YAHOO_JP_SEARCH_URL = "https://search.yahoo.co.jp/search"

# Yahoo! JAPAN answers sustained bursts with HTTP 429 and no Retry-After header,
# and the block observed in practice outlasted the generic 60 s first backoff.
# Space requests within one process and bench the source for a long period
# when it refuses us.
MIN_INTERVAL_S = 1.5
MAX_QUEUE_WAIT_S = 3.0
DEFAULT_429_BENCH_S = 1800

_DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ja,en;q=0.8",
}


def _is_yahoo_jp_host(host: str) -> bool:
    h = host.lower().rstrip(".")
    return h == "yahoo.co.jp" or h.endswith(".yahoo.co.jp")


def parse_yahoo_jp_html(html: str, limit: int = 10) -> list[SearchHit]:
    """Parse Yahoo! JAPAN search HTML (`div.sw-CardBase`) into normalized SearchHits."""
    if not html or limit <= 0:
        return []

    soup = BeautifulSoup(html, "lxml")
    hits: list[SearchHit] = []
    seen_urls: set[str] = set()

    for card in soup.select("div.sw-CardBase"):
        if len(hits) >= limit:
            break

        link_el = card.select_one("a.sw-Card__titleInner")
        if link_el is None:
            continue

        raw_href = str(link_el.get("href") or "").strip()
        if not raw_href or raw_href.startswith(("#", "javascript:")):
            continue

        url = urljoin(_YAHOO_JP_SEARCH_URL, raw_href)
        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            continue
        # Skip Yahoo's own verticals (video/image/news search, etc.).
        if _is_yahoo_jp_host(parts.hostname):
            continue
        if url in seen_urls:
            continue

        title_el = link_el.select_one("h3")
        title = " ".join((title_el or link_el).get_text(" ", strip=True).split())
        if not title:
            continue

        summary_el = card.select_one(".sw-Card__summary")
        snippet = " ".join(summary_el.get_text(" ", strip=True).split()) if summary_el else ""

        seen_urls.add(url)
        hits.append(
            SearchHit(
                url=url,
                title=title,
                snippet=snippet,
                provider="yahoo_jp_web",
                rank=len(hits) + 1,
            )
        )

    return hits


class YahooJapanWebProvider:
    """Keyless Yahoo! JAPAN web search provider."""

    name: str = "yahoo_jp_web"
    supports_terms: bool = False

    min_interval_s: float = MIN_INTERVAL_S
    max_queue_wait_s: float = MAX_QUEUE_WAIT_S
    # Shared by every instance in the process: the upstream limit is per client IP.
    _slot_lock = threading.Lock()
    _next_slot: float = 0.0

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self._client = client

    @classmethod
    def _reserve_slot(cls) -> float:
        """Reserve the next request slot and return the wait in seconds.

        Reservation is thread-safe and independent of the event loop, so
        separate benchmark loops still share one spacing budget. A caller that
        would queue longer than `max_queue_wait_s` gets RATE_LIMITED instead and
        reserves nothing.
        """
        with cls._slot_lock:
            now = time.monotonic()
            slot = max(now, cls._next_slot)
            wait = slot - now
            if wait > cls.max_queue_wait_s:
                raise PrismError(
                    ErrorCode.RATE_LIMITED,
                    "Yahoo! JAPAN Web local request spacing queue is full",
                    retry_after_s=max(1, int(wait + 0.999)),
                )
            cls._next_slot = slot + cls.min_interval_s
            return wait

    async def search(self, pq: ProviderQuery) -> ProviderResult:
        if pq.limit <= 0:
            return ProviderResult(provider=self.name, hits=[], terms=[])
        params: dict[str, str] = {"p": pq.query, "ei": "UTF-8"}

        wait = self._reserve_slot()
        if wait > 0:
            await asyncio.sleep(wait)

        headers = dict(_DEFAULT_HEADERS)
        if pq.langs:
            headers["Accept-Language"] = f"{pq.langs[0]},ja;q=0.8,en;q=0.7"

        owns_client = self._client is None
        http = self._client or httpx.AsyncClient(
            headers=headers,
            timeout=httpx.Timeout(6.0, connect=3.5),
        )
        try:
            resp = await get_bounded(http, _YAHOO_JP_SEARCH_URL, params=params, headers=headers)
            if resp.status_code == 429:
                hdr = resp.headers.get("retry-after")
                retry_s = int(hdr) if hdr and hdr.isdigit() else DEFAULT_429_BENCH_S
                raise PrismError(
                    ErrorCode.RATE_LIMITED,
                    "Yahoo! JAPAN Web rate limited (HTTP 429)",
                    retry_after_s=retry_s,
                )
            if resp.status_code != 200:
                raise PrismError(
                    ErrorCode.UPSTREAM_BROKEN,
                    f"Yahoo! JAPAN Web returned HTTP {resp.status_code}",
                )

            hits = parse_yahoo_jp_html(resp.text, limit=pq.limit)
            base_lang = pq.langs[0] if pq.langs else None
            if base_lang:
                for hit in hits:
                    hit.lang = base_lang
            return ProviderResult(provider=self.name, hits=hits, terms=[])
        except PrismError:
            raise
        except httpx.TimeoutException as exc:
            raise PrismError(ErrorCode.TIMEOUT, f"Yahoo! JAPAN Web timed out: {exc}") from exc
        except httpx.HTTPError as exc:
            raise PrismError(
                ErrorCode.UPSTREAM_BROKEN, f"Yahoo! JAPAN Web HTTP error: {exc}"
            ) from exc
        finally:
            if owns_client:
                await http.aclose()
