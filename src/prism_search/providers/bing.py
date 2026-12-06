"""Bing Web keyless search provider with safe `bing.com/ck/a` Base64 URL unwrapping."""

from __future__ import annotations

import base64
import binascii
from urllib.parse import parse_qs, urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup, Tag

from prism_search.contracts import ErrorCode, PrismError, SearchHit
from prism_search.providers._endpoint import get_bounded
from prism_search.providers.base import ProviderQuery, ProviderResult
from prism_search.signals import content_terms

_BING_SEARCH_URL = "https://www.bing.com/search"

_DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


def _is_bing_host(host: str) -> bool:
    h = host.lower().rstrip(".")
    return h == "bing.com" or h.endswith(".bing.com")


def unwrap_bing_url(url: str) -> str:
    """Safely decode `bing.com/ck/a?...&u=a1<base64>` click-redirect URLs."""
    if not url:
        return url
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return url

    host = (parts.hostname or "").lower()
    if not _is_bing_host(host) or not parts.path.startswith("/ck/"):
        return url

    params = parse_qs(parts.query, keep_blank_values=False)
    u_values = params.get("u")
    if not u_values:
        return url

    raw_u = u_values[0].strip()
    if raw_u.startswith(("http://", "https://")):
        decoded_parts = urlsplit(raw_u)
        return raw_u if decoded_parts.hostname else url

    if not raw_u.startswith("a1") or len(raw_u) <= 2:
        return url

    payload = raw_u[2:]
    padded = payload + "=" * (-len(payload) % 4)
    try:
        decoded_bytes = base64.urlsafe_b64decode(padded.encode("ascii"))
        decoded = decoded_bytes.decode("utf-8").strip()
    except (UnicodeEncodeError, UnicodeDecodeError, binascii.Error, ValueError):
        return url

    decoded_parts = urlsplit(decoded)
    if decoded_parts.scheme in {"http", "https"} and decoded_parts.hostname:
        return decoded
    return url


def _extract_bing_snippet(item: Tag) -> tuple[str, str | None]:
    published_at: str | None = None
    dt_el = item.select_one("span.news_dt")
    if dt_el is not None:
        dt_txt = " ".join(dt_el.get_text(" ", strip=True).split())
        if dt_txt:
            published_at = dt_txt

    for selector in (
        "div.b_caption p",
        "p.b_lineclamp2",
        "p.b_lineclamp3",
        "p.b_lineclamp4",
        "p.b_paractl",
    ):
        el = item.select_one(selector)
        if el is not None:
            txt = " ".join(el.get_text(" ", strip=True).split())
            if txt:
                return txt, published_at

    caption = item.select_one("div.b_caption")
    if caption is not None:
        parts: list[str] = []
        for child in caption.children:
            if isinstance(child, Tag):
                cls = " ".join(child.get("class") or [])
                if child.name == "cite" or "b_attribution" in cls:
                    continue
                txt = " ".join(child.get_text(" ", strip=True).split())
                if txt:
                    parts.append(txt)
            else:
                txt = " ".join(str(child).split())
                if txt:
                    parts.append(txt)
        if parts:
            return " ".join(parts), published_at

    return "", published_at


def _market(pq: ProviderQuery) -> tuple[str, str]:
    """Return Bing's market (e.g. "ja-jp") and UI language for the region and query languages."""
    lang = (pq.langs[0] if pq.langs else pq.region.bing_params.get("setlang") or "en").split("-")[0]
    cc = pq.region.bing_params.get("cc") or "US"
    return f"{lang}-{cc}".lower(), lang.lower()


def _coherent(query_terms: set[str], hit: SearchHit) -> bool:
    """True when a hit shares enough surface terms with the query to be a plausible answer."""
    overlap = query_terms & content_terms(f"{hit.title} {hit.snippet}")
    return len(overlap) >= min(2, len(query_terms))


def drop_incoherent_hits(query: str, hits: list[SearchHit]) -> list[SearchHit]:
    """Remove results unrelated to the query.

    Anonymous Bing requests sometimes receive results recycled from unrelated
    queries. Those pages share no vocabulary with the query. Raise when every
    hit is unrelated, so the frontier records an upstream failure instead of
    fetching noise.
    """
    query_terms = content_terms(query)
    if not query_terms or not hits:
        return hits
    kept = [h for h in hits if _coherent(query_terms, h)]
    if not kept:
        raise PrismError(
            ErrorCode.UPSTREAM_BROKEN,
            f"Bing Web returned {len(hits)} results unrelated to the query",
            benchable=False,
        )
    for rank, hit in enumerate(kept, 1):
        hit.rank = rank
    return kept


def parse_bing_html(html: str, limit: int = 10) -> list[SearchHit]:
    """Parse Bing web search HTML (`li.b_algo`) into normalized SearchHits with unwrapped URLs."""
    if not html or limit <= 0:
        return []

    soup = BeautifulSoup(html, "lxml")
    hits: list[SearchHit] = []
    seen_urls: set[str] = set()

    for item in soup.select("li.b_algo"):
        if len(hits) >= limit:
            break

        link_el = item.select_one("h2 a[href]") or item.select_one("a[href]")
        if link_el is None:
            continue

        raw_href = str(link_el.get("href") or "").strip()
        if not raw_href or raw_href.startswith(("#", "javascript:")):
            continue

        resolved = urljoin(_BING_SEARCH_URL, raw_href)
        url = unwrap_bing_url(resolved)
        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            continue
        if _is_bing_host(parts.hostname) and parts.path.startswith("/search"):
            continue
        if url in seen_urls:
            continue

        title = " ".join(link_el.get_text(" ", strip=True).split())
        if not title:
            h2 = item.select_one("h2")
            if h2 is not None:
                title = " ".join(h2.get_text(" ", strip=True).split())
        if not title:
            continue

        snippet, published_at = _extract_bing_snippet(item)
        extra = {"wrapped": resolved != url} if resolved != url else {}

        seen_urls.add(url)
        hits.append(
            SearchHit(
                url=url,
                title=title,
                snippet=snippet,
                provider="bing_web",
                rank=len(hits) + 1,
                published_at=published_at,
                extra=extra,
            )
        )

    return hits


class BingWebProvider:
    """Keyless Bing Web search provider configured via `pq.region.bing_params`."""

    name: str = "bing_web"
    supports_terms: bool = False

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self._client = client

    async def search(self, pq: ProviderQuery) -> ProviderResult:
        params: dict[str, str] = {
            "q": pq.query,
            "count": str(min(max(pq.limit, 1), 20)),
        }
        params.update(pq.region.bing_params)

        headers = dict(_DEFAULT_HEADERS)
        market, lang_hint = _market(pq)
        headers["Accept-Language"] = f"{market},{lang_hint};q=0.9,en;q=0.5"
        # Without market cookies, anonymous requests often receive unrelated results.
        headers["Cookie"] = (
            f"_EDGE_CD=m={market}&u={lang_hint}; _EDGE_S=mkt={market}&ui={lang_hint}"
        )

        owns_client = self._client is None
        http = self._client or httpx.AsyncClient(
            headers=headers,
            timeout=httpx.Timeout(6.0, connect=3.5),
        )
        try:
            resp = await get_bounded(http, _BING_SEARCH_URL, params=params, headers=headers)
            if resp.status_code == 429:
                hdr = resp.headers.get("retry-after")
                retry_s = int(hdr) if hdr and hdr.isdigit() else None
                raise PrismError(
                    ErrorCode.RATE_LIMITED,
                    "Bing Web rate limited (HTTP 429)",
                    retry_after_s=retry_s,
                )
            if resp.status_code != 200:
                raise PrismError(
                    ErrorCode.UPSTREAM_BROKEN,
                    f"Bing Web returned HTTP {resp.status_code}",
                )

            hits = drop_incoherent_hits(pq.query, parse_bing_html(resp.text, limit=pq.limit))
            base_lang = lang_hint.split("-")[0].lower() if lang_hint else None
            if base_lang:
                for hit in hits:
                    hit.lang = base_lang
            return ProviderResult(provider=self.name, hits=hits, terms=[])
        except PrismError:
            raise
        except httpx.TimeoutException as exc:
            raise PrismError(ErrorCode.TIMEOUT, f"Bing Web timed out: {exc}") from exc
        except httpx.HTTPError as exc:
            raise PrismError(ErrorCode.UPSTREAM_BROKEN, f"Bing Web HTTP error: {exc}") from exc
        finally:
            if owns_client:
                await http.aclose()
