"""A 401/403 is retried once with the identified project User-Agent."""

from __future__ import annotations

import httpx
import pytest

from prism_search import CLIENT_USER_AGENT
from prism_search.contracts import ErrorCode, PrismError
from prism_search.fetcher import fetch_safe_document
from prism_search.regions import load_region_pack

ARTICLE = (
    "<html><head><title>Frequency illusion</title></head><body><article><p>"
    + "The frequency illusion is a cognitive bias in which a newly noticed thing seems everywhere. "
    * 8
    + "</p></article></body></html>"
)


async def test_retries_forbidden_with_identified_agent() -> None:
    agents: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        agents.append(request.headers["user-agent"])
        if request.headers["user-agent"] != CLIENT_USER_AGENT:
            return httpx.Response(403, text="Please respect our robot policy")
        return httpx.Response(200, text=ARTICLE, headers={"content-type": "text/html"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        doc = await fetch_safe_document(
            "https://en.wikipedia.org/wiki/Frequency_illusion",
            region=load_region_pack("us"),
            client=client,
            resolve_dns=False,
        )
    assert "frequency illusion" in doc.content_text.casefold()
    assert len(agents) == 2 and agents[1] == CLIENT_USER_AGENT


async def test_second_forbidden_is_a_wall() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(403)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(PrismError) as err:
            await fetch_safe_document(
                "https://example.com/private",
                region=load_region_pack("us"),
                client=client,
                resolve_dns=False,
            )
    assert err.value.code == ErrorCode.LOGIN_WALL
    assert calls == 2
