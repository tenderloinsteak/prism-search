"""Opt-in fixed endpoint for an operator's existing SearXNG instance."""

from __future__ import annotations

import httpx

from prism_search.contracts import ErrorCode, PrismError, SearchHit
from prism_search.providers._endpoint import EndpointProvider, json_object, records, web_url
from prism_search.providers.base import ProviderQuery, ProviderResult


class SearxngProvider(EndpointProvider):
    name = "searxng"

    def __init__(self, base_url: str, client: httpx.AsyncClient | None = None) -> None:
        super().__init__(client)
        try:
            url = httpx.URL(base_url)
        except httpx.InvalidURL as exc:
            raise PrismError(ErrorCode.BAD_INPUT, "Invalid PRISM_SEARXNG_URL") from exc
        if (
            url.scheme not in {"http", "https"}
            or not url.host
            or url.userinfo
            or url.query
            or url.fragment
            or any(c.isspace() for c in base_url)
        ):
            raise PrismError(
                ErrorCode.BAD_INPUT,
                "PRISM_SEARXNG_URL must be an HTTP(S) base URL without credentials, query or fragment",
            )
        path = url.path.rstrip("/")
        if not path.endswith("/search"):
            path += "/search"
        self.endpoint = str(url.copy_with(path=path))

    def request_params(self, pq: ProviderQuery) -> dict:
        params = {"q": pq.query, "format": "json"}
        if pq.langs:
            params["language"] = pq.langs[0]
        return params

    def check_status(self, response: httpx.Response) -> None:
        if response.status_code == 403:
            raise PrismError(
                ErrorCode.UPSTREAM_BROKEN,
                "SearXNG denied the JSON search request",
                hint="Check access and enable json in the instance's search.formats.",
            )
        super().check_status(response)

    def parse(self, body: bytes, pq: ProviderQuery) -> ProviderResult:
        hits = []
        seen = set()
        for row in records(json_object(body), "results"):
            url = web_url(row.get("url"))
            if not url or url in seen:
                continue
            seen.add(url)
            hits.append(
                SearchHit(
                    url=url,
                    title=row.get("title") or "",
                    snippet=row.get("content") or "",
                    provider=self.name,
                    rank=len(hits) + 1,
                    published_at=row.get("publishedDate"),
                )
            )
            if len(hits) == pq.limit:
                break
        return ProviderResult(self.name, hits, [])
