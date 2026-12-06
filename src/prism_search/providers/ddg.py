"""Reserve DuckDuckGo HTML provider. A challenge response immediately opens the breaker."""

from __future__ import annotations

from urllib.parse import parse_qs, urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from prism_search.contracts import ErrorCode, PrismError, SearchHit
from prism_search.providers._endpoint import EndpointProvider, web_url
from prism_search.providers.base import ProviderQuery, ProviderResult


class DuckDuckGoReserveProvider(EndpointProvider):
    name = "ddg_reserve"
    endpoint = "https://html.duckduckgo.com/html/"

    def request_params(self, pq: ProviderQuery) -> dict:
        return {"q": pq.query}

    def request_headers(self) -> dict[str, str]:
        return {**super().request_headers(), "Accept": "text/html"}

    def check_status(self, response: httpx.Response) -> None:
        if response.status_code == 202:
            raise PrismError(
                ErrorCode.RATE_LIMITED, "DuckDuckGo challenge (HTTP 202)", retry_after_s=1800
            )
        super().check_status(response)

    def parse(self, body: bytes, pq: ProviderQuery) -> ProviderResult:
        soup = BeautifulSoup(body, "lxml")
        if soup.select_one("#challenge-form, .anomaly-modal, form[action*='anomaly.js']"):
            raise PrismError(ErrorCode.RATE_LIMITED, "DuckDuckGo challenge", retry_after_s=1800)
        hits = []
        seen = set()
        for item in soup.select(".result"):
            link = item.select_one("a.result__a[href]")
            if link is None:
                continue
            url = web_url(urljoin(self.endpoint, str(link["href"])))
            if not url:
                continue
            parts = urlsplit(url)
            if parts.hostname in {"duckduckgo.com", "html.duckduckgo.com"}:
                url = web_url(parse_qs(parts.query).get("uddg", [""])[0])
            if not url or url in seen:
                continue
            seen.add(url)
            snippet = item.select_one(".result__snippet")
            hits.append(
                SearchHit(
                    url=url,
                    title=link.get_text(" ", strip=True),
                    snippet=snippet.get_text(" ", strip=True) if snippet else "",
                    provider=self.name,
                    rank=len(hits) + 1,
                )
            )
            if len(hits) == pq.limit:
                break
        return ProviderResult(self.name, hits, [])
