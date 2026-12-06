"""OpenAlex, Crossref, PubMed, and arXiv keyless scholarly discovery."""

from __future__ import annotations

import asyncio
import math
import os
import re
import threading
import time
import xml.etree.ElementTree as ET

import httpx

from prism_search.contracts import DiscoveryMode, ErrorCode, PrismError, SearchHit, TermCandidate
from prism_search.providers._endpoint import (
    EndpointProvider,
    get_bounded,
    json_object,
    records,
    web_url,
)
from prism_search.providers.base import ProviderQuery, ProviderResult

_JATS_TAG_RE = re.compile(r"<[^>]+>")


class OpenAlexProvider(EndpointProvider):
    name = "openalex"
    endpoint = "https://api.openalex.org/works"
    supports_terms = True
    _lock = threading.Lock()
    _last_semantic = -math.inf

    def request_params(self, pq: ProviderQuery) -> dict:
        api_key = os.environ.get("OPENALEX_API_KEY", "").strip()
        search_key = "search"
        if api_key and pq.discovery_mode == DiscoveryMode.FUZZY_VOCAB:
            # OpenAlex semantic search burns anonymous daily quota quickly; enable it with a free key.
            with self._lock:
                now = time.monotonic()
                if now - self._last_semantic >= 1:
                    search_key = "search.semantic"
                    type(self)._last_semantic = now
        params: dict[str, object] = {
            search_key: pq.query[:2000] if search_key == "search.semantic" else pq.query,
            "per_page": min(50 if search_key == "search.semantic" else 100, pq.limit),
            "select": (
                "id,display_name,doi,primary_location,best_oa_location,publication_date,"
                "topics,keywords,language"
            ),
        }
        if api_key:
            params["api_key"] = api_key
        return params

    def parse(self, body: bytes, pq: ProviderQuery) -> ProviderResult:
        hits = []
        terms_by_name = {}
        for row in records(json_object(body), "results"):
            url = ""
            for location in (row.get("best_oa_location"), row.get("primary_location")):
                if isinstance(location, dict):
                    url = web_url(location.get("landing_page_url"))
                    if url and not url.split("?", 1)[0].lower().endswith(".pdf"):
                        break
                    url = ""
            url = url or web_url(row.get("doi")) or web_url(row.get("id"))
            if not url:
                continue
            hits.append(
                SearchHit(
                    url=url,
                    title=row.get("display_name") or row.get("title") or "",
                    published_at=row.get("publication_date"),
                    lang=row.get("language"),
                    provider=self.name,
                    rank=len(hits) + 1,
                )
            )
            for topic in row.get("keywords") or row.get("topics") or []:
                label = topic.get("display_name") if isinstance(topic, dict) else None
                if isinstance(label, str) and label.strip() and label not in terms_by_name:
                    terms_by_name[label] = TermCandidate(
                        canonical_en=label, provider_hits=[self.name]
                    )
            if len(hits) == pq.limit:
                break
        return ProviderResult(self.name, hits, list(terms_by_name.values())[: pq.limit])


_ATOM = "{http://www.w3.org/2005/Atom}"


class ArxivProvider(EndpointProvider):
    name = "arxiv"
    endpoint = "https://export.arxiv.org/api/query"
    min_interval_s: float = 3.0
    max_queue_wait_s: float = 3.2
    _slot_lock = threading.Lock()
    _next_slot: float = 0.0

    def request_headers(self) -> dict[str, str]:
        return {**super().request_headers(), "Accept": "application/atom+xml"}

    @classmethod
    def _reserve_slot(cls) -> float:
        """Reserve a 3-second arXiv spacing slot without blocking on long queues."""
        with cls._slot_lock:
            now = time.monotonic()
            slot = max(now, cls._next_slot)
            wait = slot - now
            if wait > cls.max_queue_wait_s:
                raise PrismError(
                    ErrorCode.RATE_LIMITED,
                    "arXiv request spacing queue is full",
                    retry_after_s=max(1, math.ceil(wait)),
                )
            cls._next_slot = slot + cls.min_interval_s
            return wait

    def request_params(self, pq: ProviderQuery) -> dict:
        return {
            "search_query": f"all:{pq.query}",
            "max_results": min(100, pq.limit),
            "start": 0,
            "sortBy": "relevance",
        }

    async def search(self, pq: ProviderQuery) -> ProviderResult:
        if pq.limit <= 0:
            return ProviderResult(self.name, [], [])
        wait = self._reserve_slot()
        if wait > 0:
            await asyncio.sleep(wait)
        return await super().search(pq)

    def parse(self, body: bytes, pq: ProviderQuery) -> ProviderResult:
        try:
            feed = ET.fromstring(body)
        except ET.ParseError as exc:
            raise PrismError(ErrorCode.UPSTREAM_BROKEN, "arXiv returned invalid Atom") from exc
        if feed.tag != _ATOM + "feed":
            raise PrismError(ErrorCode.UPSTREAM_BROKEN, "arXiv returned an unexpected document")
        hits = []
        for entry in feed.findall(_ATOM + "entry"):
            url = web_url(entry.findtext(_ATOM + "id"))
            if "arxiv.org/api/errors" in url:
                raise PrismError(ErrorCode.UPSTREAM_BROKEN, "arXiv returned a query error")
            if not url:
                continue
            if url.startswith("http://arxiv.org/"):
                url = url.replace("http://", "https://", 1)
            hits.append(
                SearchHit(
                    url=url,
                    title=" ".join((entry.findtext(_ATOM + "title") or "").split()),
                    snippet=" ".join((entry.findtext(_ATOM + "summary") or "").split()),
                    published_at=entry.findtext(_ATOM + "published"),
                    provider=self.name,
                    rank=len(hits) + 1,
                )
            )
            if len(hits) == pq.limit:
                break
        return ProviderResult(self.name, hits, [])


def _crossref_date(item: dict) -> str | None:
    for key in ("published", "published-online", "published-print", "issued"):
        block = item.get(key)
        if not isinstance(block, dict):
            continue
        parts = block.get("date-parts")
        if isinstance(parts, list) and parts and isinstance(parts[0], list) and parts[0]:
            nums = [int(n) for n in parts[0][:3] if isinstance(n, int)]
            if len(nums) == 3:
                return f"{nums[0]:04d}-{nums[1]:02d}-{nums[2]:02d}"
            if len(nums) == 2:
                return f"{nums[0]:04d}-{nums[1]:02d}-01"
            if len(nums) == 1:
                return f"{nums[0]:04d}-01-01"
    return None


class CrossrefProvider(EndpointProvider):
    """Keyless Crossref Works REST API scholarly metadata provider."""

    name = "crossref"
    endpoint = "https://api.crossref.org/works"
    supports_terms = False

    def request_params(self, pq: ProviderQuery) -> dict:
        return {
            "query": pq.query,
            "rows": min(8, max(1, pq.limit)),
            "select": "DOI,URL,title,issued,container-title",
        }

    def parse(self, body: bytes, pq: ProviderQuery) -> ProviderResult:
        msg = json_object(body).get("message")
        if not isinstance(msg, dict):
            raise PrismError(ErrorCode.UPSTREAM_BROKEN, "Crossref returned invalid message")
        hits: list[SearchHit] = []
        seen_urls: set[str] = set()
        for row in records(msg, "items"):
            doi = str(row.get("DOI") or "").strip()
            url = web_url(row.get("URL")) or (f"https://doi.org/{doi}" if doi else "")
            if not url or url in seen_urls:
                continue
            raw_titles = row.get("title")
            title = ""
            if isinstance(raw_titles, list) and raw_titles:
                title = " ".join(str(raw_titles[0] or "").split())
            elif isinstance(raw_titles, str):
                title = " ".join(raw_titles.split())
            if not title:
                continue
            raw_abs = str(row.get("abstract") or "")
            snippet = " ".join(_JATS_TAG_RE.sub(" ", raw_abs).split())[:500]
            if not snippet:
                containers = row.get("container-title")
                if isinstance(containers, list) and containers:
                    snippet = " ".join(str(containers[0] or "").split())
            seen_urls.add(url)
            hits.append(
                SearchHit(
                    url=url,
                    title=title,
                    snippet=snippet,
                    published_at=_crossref_date(row),
                    provider=self.name,
                    rank=len(hits) + 1,
                )
            )
            if len(hits) >= pq.limit:
                break
        return ProviderResult(self.name, hits, [])


class PubMedProvider:
    """Keyless NCBI PubMed E-utilities (`esearch` + `esummary`) biomedical provider."""

    name: str = "pubmed"
    supports_terms: bool = False
    esearch_url: str = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
    esummary_url: str = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi"
    min_interval_s: float = 0.7
    max_queue_wait_s: float = 2.0
    _slot_lock = threading.Lock()
    _next_slot: float = 0.0

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self._client = client

    @classmethod
    def _reserve_slot(cls) -> float:
        with cls._slot_lock:
            now = time.monotonic()
            slot = max(now, cls._next_slot)
            wait = slot - now
            if wait > cls.max_queue_wait_s:
                raise PrismError(
                    ErrorCode.RATE_LIMITED,
                    "PubMed request spacing queue is full",
                    retry_after_s=max(1, math.ceil(wait)),
                )
            cls._next_slot = slot + cls.min_interval_s
            return wait

    def _headers(self) -> dict[str, str]:
        from prism_search import CLIENT_USER_AGENT

        return {"User-Agent": CLIENT_USER_AGENT, "Accept": "application/json"}

    async def _search_with_client(
        self, client: httpx.AsyncClient, pq: ProviderQuery
    ) -> ProviderResult:
        headers = self._headers()
        esearch_params: dict[str, str] = {
            "db": "pubmed",
            "term": pq.query,
            "retmode": "json",
            "retmax": str(min(10, max(1, pq.limit))),
            "sort": "relevance",
        }
        if api_key := os.environ.get("NCBI_API_KEY", "").strip():
            esearch_params["api_key"] = api_key
        r1 = await get_bounded(client, self.esearch_url, params=esearch_params, headers=headers)
        if r1.status_code == 429:
            raise PrismError(
                ErrorCode.RATE_LIMITED, "PubMed rate limited (HTTP 429)", retry_after_s=10
            )
        if r1.status_code != 200:
            raise PrismError(ErrorCode.UPSTREAM_BROKEN, f"PubMed returned HTTP {r1.status_code}")
        data1 = json_object(r1.content)
        id_list = (data1.get("esearchresult") or {}).get("idlist")
        if not isinstance(id_list, list) or not id_list:
            return ProviderResult(self.name, [], [])

        pmids = [str(x).strip() for x in id_list[: min(10, pq.limit)] if str(x).strip().isdecimal()]
        if not pmids:
            return ProviderResult(self.name, [], [])

        esummary_params: dict[str, str] = {
            "db": "pubmed",
            "id": ",".join(pmids),
            "retmode": "json",
        }
        if api_key := os.environ.get("NCBI_API_KEY", "").strip():
            esummary_params["api_key"] = api_key
        r2 = await get_bounded(client, self.esummary_url, params=esummary_params, headers=headers)
        if r2.status_code == 429:
            raise PrismError(
                ErrorCode.RATE_LIMITED, "PubMed rate limited (HTTP 429)", retry_after_s=10
            )
        if r2.status_code != 200:
            raise PrismError(
                ErrorCode.UPSTREAM_BROKEN, f"PubMed summary returned HTTP {r2.status_code}"
            )
        summary = json_object(r2.content).get("result")
        if not isinstance(summary, dict):
            return ProviderResult(self.name, [], [])
        hits: list[SearchHit] = []
        for pmid in pmids:
            row = summary.get(pmid)
            if not isinstance(row, dict):
                continue
            title = " ".join(str(row.get("title") or "").split())
            if not title:
                continue
            source_name = " ".join(
                str(row.get("fulljournalname") or row.get("source") or "").split()
            )
            pubdate = str(row.get("pubdate") or "").strip() or None
            hits.append(
                SearchHit(
                    url=f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
                    title=title,
                    snippet=source_name,
                    published_at=pubdate,
                    provider=self.name,
                    rank=len(hits) + 1,
                )
            )
            if len(hits) >= pq.limit:
                break
        return ProviderResult(self.name, hits, [])

    async def search(self, pq: ProviderQuery) -> ProviderResult:
        if pq.limit <= 0:
            return ProviderResult(self.name, [], [])
        if self._client is None:
            wait = self._reserve_slot()
            if wait > 0:
                await asyncio.sleep(wait)
        try:
            if self._client is not None:
                return await self._search_with_client(self._client, pq)
            async with httpx.AsyncClient(timeout=6.0) as client:
                return await self._search_with_client(client, pq)
        except PrismError:
            raise
        except httpx.TimeoutException as exc:
            raise PrismError(ErrorCode.TIMEOUT, f"PubMed timed out: {exc}") from exc
        except httpx.HTTPError as exc:
            raise PrismError(ErrorCode.UPSTREAM_BROKEN, f"PubMed request failed: {exc}") from exc
