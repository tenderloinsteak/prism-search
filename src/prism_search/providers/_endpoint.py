"""Bounded requests to fixed provider endpoints and common result normalization."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlsplit

import httpx

from prism_search import CLIENT_USER_AGENT
from prism_search.contracts import ErrorCode, PrismError
from prism_search.providers.base import ProviderQuery, ProviderResult
from prism_search.security import MAX_RESPONSE_BYTES, scrub_url_credentials


def web_url(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    try:
        parts = urlsplit(value.strip())
        if parts.scheme in {"http", "https"} and parts.hostname:
            return scrub_url_credentials(value.strip())
    except ValueError:
        pass
    return ""


def json_object(body: bytes) -> dict:
    try:
        data = json.loads(body)
    except (ValueError, UnicodeError) as exc:
        raise PrismError(ErrorCode.UPSTREAM_BROKEN, "Provider returned invalid JSON") from exc
    if not isinstance(data, dict):
        raise PrismError(ErrorCode.UPSTREAM_BROKEN, "Provider returned an unexpected JSON type")
    return data


def records(data: dict, key: str):
    rows = data.get(key)
    if not isinstance(rows, list):
        raise PrismError(ErrorCode.UPSTREAM_BROKEN, f"Provider response missing {key} list")
    return (row for row in rows if isinstance(row, dict))


async def get_bounded(
    client: httpx.AsyncClient,
    url: str,
    *,
    params: dict,
    headers: dict,
) -> httpx.Response:
    """Read at most the provider byte budget, without forwarding credentials to redirects."""
    async with client.stream(
        "GET",
        url,
        params=params,
        headers=headers,
        follow_redirects=False,
    ) as response:
        # Error handling only needs status and rate-limit headers (plus small JSON error payloads).
        data = bytearray()
        if response.status_code == 200 or response.status_code in (400, 403, 429):
            limit = MAX_RESPONSE_BYTES if response.status_code == 200 else 65_536
            async for chunk in response.aiter_bytes():
                if len(data) + len(chunk) > limit:
                    if response.status_code == 200:
                        raise PrismError(ErrorCode.UPSTREAM_BROKEN, "Provider response too large")
                    break
                data.extend(chunk)
        # HTTPX already decoded the content; avoid applying content encoding twice.
        decoded_headers = dict(response.headers)
        decoded_headers.pop("content-encoding", None)
        decoded_headers.pop("content-length", None)
        return httpx.Response(response.status_code, headers=decoded_headers, content=bytes(data))


class EndpointProvider:
    """Share a client when supplied. Never follow redirects from fixed API origins."""

    name: str
    endpoint: str
    supports_terms = False

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self._client = client

    def request_params(self, pq: ProviderQuery) -> dict:
        raise NotImplementedError

    def request_headers(self) -> dict[str, str]:
        return {"User-Agent": CLIENT_USER_AGENT, "Accept": "application/json"}

    def check_status(self, response: httpx.Response) -> None:
        status = response.status_code
        if status == 429:
            retry = response.headers.get("retry-after", "")
            raise PrismError(
                ErrorCode.RATE_LIMITED,
                f"{self.name} returned HTTP {status}",
                retry_after_s=int(retry) if retry.isdigit() else None,
            )
        if status != 200:
            raise PrismError(ErrorCode.UPSTREAM_BROKEN, f"{self.name} returned HTTP {status}")

    def parse(self, body: bytes, pq: ProviderQuery) -> ProviderResult:
        raise NotImplementedError

    async def _fetch(self, client: httpx.AsyncClient, pq: ProviderQuery) -> ProviderResult:
        response = await get_bounded(
            client,
            self.endpoint,
            params=self.request_params(pq),
            headers=self.request_headers(),
        )
        self.check_status(response)
        return self.parse(response.content, pq)

    async def search(self, pq: ProviderQuery) -> ProviderResult:
        if pq.limit <= 0:
            return ProviderResult(self.name, [], [])
        try:
            if self._client is not None:
                return await self._fetch(self._client, pq)
            async with httpx.AsyncClient(timeout=6.0) as client:
                return await self._fetch(client, pq)
        except httpx.TimeoutException as exc:
            raise PrismError(ErrorCode.TIMEOUT, f"{self.name} timed out") from exc
        except httpx.HTTPError as exc:
            raise PrismError(ErrorCode.UPSTREAM_BROKEN, f"{self.name} request failed") from exc
