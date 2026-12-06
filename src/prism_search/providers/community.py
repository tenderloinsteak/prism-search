"""Keyless Hacker News, Stack Exchange and GitHub repository discovery."""

from __future__ import annotations

import datetime as dt
import html
import math
import os
import re
import threading
import time
from collections import deque
from urllib.parse import urlsplit

import httpx

from prism_search.contracts import ErrorCode, PrismError, SearchHit
from prism_search.providers._endpoint import EndpointProvider, json_object, records, web_url
from prism_search.providers.base import ProviderQuery, ProviderResult

_SE_RETRY_RE = re.compile(r"available in (\d+) seconds", re.IGNORECASE)


class HackerNewsProvider(EndpointProvider):
    name = "hn_algolia"
    endpoint = "https://hn.algolia.com/api/v1/search"

    def request_params(self, pq: ProviderQuery) -> dict:
        params = {"query": pq.query, "tags": "story", "hitsPerPage": min(100, pq.limit)}
        seed = web_url(pq.query)
        if seed:
            params.update(query=seed.split("://", 1)[1], restrictSearchableAttributes="url")
        return params

    def parse(self, body: bytes, pq: ProviderQuery) -> ProviderResult:
        hits = []
        seed = web_url(pq.query)
        for row in records(json_object(body), "hits"):
            story_id = str(row.get("objectID") or "")
            if not story_id.isdecimal():
                continue
            thread = f"https://news.ycombinator.com/item?id={story_id}"
            link = web_url(row.get("url"))
            if seed and (not link or _article_key(seed) != _article_key(link)):
                continue
            extra = {"discussion_url": thread, "story_url": link}
            num_comments = row.get("num_comments")
            if isinstance(num_comments, int) and num_comments >= 0:
                extra["num_comments"] = num_comments
            hits.append(
                SearchHit(
                    url=thread if seed else (link or thread),
                    title=row.get("title") or "",
                    provider=self.name,
                    rank=len(hits) + 1,
                    snippet=html.unescape(row.get("story_text") or ""),
                    published_at=row.get("created_at"),
                    extra=extra,
                )
            )
            if len(hits) == pq.limit:
                break
        return ProviderResult(self.name, hits, [])


def _article_key(url: str) -> tuple[str, str, str]:
    parts = urlsplit(url)
    return parts.netloc.lower(), parts.path.rstrip("/"), parts.query


class StackExchangeProvider(EndpointProvider):
    name = "stackexchange"
    endpoint = "https://api.stackexchange.com/2.3/search/advanced"

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        super().__init__(client)
        self._retry_at = 0.0

    def check_status(self, response: httpx.Response) -> None:
        if response.status_code in (400, 429):
            try:
                payload = response.json()
            except ValueError:
                payload = None
            if isinstance(payload, dict) and (
                payload.get("error_id") == 502 or payload.get("error_name") == "throttle_violation"
            ):
                msg = str(payload.get("error_message") or "")
                m = _SE_RETRY_RE.search(msg)
                wait = int(m.group(1)) if m else 1800
                raise PrismError(
                    ErrorCode.RATE_LIMITED,
                    msg or "Stack Exchange throttle violation",
                    retry_after_s=max(1, wait),
                )
        super().check_status(response)

    def request_params(self, pq: ProviderQuery) -> dict:
        wait = math.ceil(self._retry_at - time.monotonic())
        if wait > 0:
            raise PrismError(
                ErrorCode.RATE_LIMITED, "Stack Exchange requested backoff", retry_after_s=wait
            )
        return {
            "q": pq.query,
            "site": "stackoverflow",
            "sort": "relevance",
            "pagesize": min(100, pq.limit),
        }

    def parse(self, body: bytes, pq: ProviderQuery) -> ProviderResult:
        data = json_object(body)
        delay = data.get("backoff", 0)
        if isinstance(delay, int) and delay > 0:
            self._retry_at = max(self._retry_at, time.monotonic() + delay)
        hits = []
        for row in records(data, "items"):
            url = web_url(row.get("link"))
            if not url:
                continue
            timestamp = row.get("creation_date")
            try:
                published = dt.datetime.fromtimestamp(timestamp, dt.UTC).isoformat()
            except (TypeError, ValueError, OSError, OverflowError):
                published = None
            hits.append(
                SearchHit(
                    url=url,
                    provider=self.name,
                    title=html.unescape(row.get("title") or ""),
                    published_at=published,
                    rank=len(hits) + 1,
                )
            )
            if len(hits) == pq.limit:
                break
        return ProviderResult(self.name, hits, [])


class GitHubSearchProvider(EndpointProvider):
    name = "github_search"
    endpoint = "https://api.github.com/search/repositories"
    # A process can serve multiple concurrent frontiers. Reserve a search slot before I/O.
    _lock = threading.Lock()
    _requests: dict[bool, deque[float]] = {False: deque(), True: deque()}

    def request_params(self, pq: ProviderQuery) -> dict:
        authenticated = bool(os.environ.get("GH_TOKEN"))
        with self._lock:
            window = self._requests[authenticated]
            now = time.monotonic()
            while window and now - window[0] >= 60:
                window.popleft()
            if len(window) >= (30 if authenticated else 10):
                raise PrismError(
                    ErrorCode.RATE_LIMITED,
                    "GitHub search request budget exhausted",
                    retry_after_s=math.ceil(window[0] + 60 - now),
                )
            window.append(now)
        return {"q": f"{pq.query} is:public", "per_page": min(100, pq.limit)}

    def request_headers(self) -> dict[str, str]:
        headers = super().request_headers()
        headers["Accept"] = "application/vnd.github+json"
        if token := os.environ.get("GH_TOKEN"):
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def check_status(self, response: httpx.Response) -> None:
        if response.status_code in (403, 429):
            retry = response.headers.get("retry-after", "")
            reset = response.headers.get("x-ratelimit-reset", "")
            if retry.isdigit() or response.headers.get("x-ratelimit-remaining") == "0":
                wait = int(retry) if retry.isdigit() else None
                if wait is None and reset.isdigit():
                    wait = max(1, math.ceil(int(reset) - time.time()))
                raise PrismError(
                    ErrorCode.RATE_LIMITED, "GitHub search rate limited", retry_after_s=wait
                )
        super().check_status(response)

    def parse(self, body: bytes, pq: ProviderQuery) -> ProviderResult:
        hits = []
        for row in records(json_object(body), "items"):
            if row.get("private") is True or row.get("visibility") not in (None, "public"):
                continue
            url = web_url(row.get("html_url"))
            if not url:
                continue
            facts: dict[str, str | int] = {}
            if isinstance(row.get("stargazers_count"), int):
                facts["stars"] = row["stargazers_count"]
            if isinstance(row.get("pushed_at"), str):
                facts["last_push"] = row["pushed_at"][:10]
            if isinstance(row.get("license"), dict) and row["license"].get("spdx_id"):
                facts["license"] = str(row["license"]["spdx_id"])
            if row.get("archived") is True:
                facts["archived"] = "yes"
            hits.append(
                SearchHit(
                    url=url,
                    title=row.get("full_name") or row.get("name") or "",
                    snippet=row.get("description") or "",
                    provider=self.name,
                    published_at=row.get("created_at"),
                    rank=len(hits) + 1,
                    extra={"facts": facts} if facts else {},
                )
            )
            if len(hits) == pq.limit:
                break
        return ProviderResult(self.name, hits, [])
