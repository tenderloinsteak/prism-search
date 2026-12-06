"""Clean synchronous and asynchronous Python SDK for Prism Search."""

from __future__ import annotations

import asyncio
from typing import Any

from prism_search.contracts import ErrorCode, PrismError


def _run_sync(coro):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    coro.close()
    raise PrismError(
        ErrorCode.BAD_INPUT,
        "Synchronous SDK calls cannot run inside an active event loop.",
        hint="Use `async with PrismClient() as c: await c.asearch(...)` in async code.",
    )


class PrismClient:
    """Reusable client managing one local SQLite frontier cache and ONNX/lexical scorer."""

    def __init__(self, *, ephemeral: bool = False, force_lexical: bool = False) -> None:
        from prism_search.embedder import PrismEmbedder
        from prism_search.store import PrismStore

        self.ephemeral = ephemeral
        self.force_lexical = force_lexical
        self.store = PrismStore(ephemeral=ephemeral)
        self.embedder = PrismEmbedder(force_lexical=force_lexical)

    def close(self) -> None:
        self.store.close()

    def __enter__(self) -> PrismClient:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    async def __aenter__(self) -> PrismClient:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        self.close()

    async def asearch(self, goal: str, **kwargs: Any) -> dict[str, Any]:
        """Run an async progressive frontier search and return the serialized ToolEnvelope."""
        from prism_search.pipelines.frontier import search_frontier

        env = await search_frontier(goal, store=self.store, embedder=self.embedder, **kwargs)
        return env.model_dump(mode="json", exclude_none=True)

    async def aexpand(self, frontier_id: str, **kwargs: Any) -> dict[str, Any]:
        """Extend a retained frontier asynchronously."""
        from prism_search.pipelines.frontier import expand_frontier

        env = await expand_frontier(frontier_id, store=self.store, embedder=self.embedder, **kwargs)
        return env.model_dump(mode="json", exclude_none=True)

    async def asimilar(self, target: str, **kwargs: Any) -> dict[str, Any]:
        """Find neighboring pages for a URL or passage asynchronously."""
        from prism_search.pipelines.similar import find_similar

        env = await find_similar(target, store=self.store, embedder=self.embedder, **kwargs)
        return env.model_dump(mode="json", exclude_none=True)

    async def averify(self, urls: list[str], **kwargs: Any) -> dict[str, Any]:
        """Verify, 2-hop expand, and enrich a batch of URLs asynchronously."""
        from prism_search.pipelines.verify import verify_urls

        env = await verify_urls(urls, store=self.store, embedder=self.embedder, **kwargs)
        return env.model_dump(mode="json", exclude_none=True)

    async def ainspect(self, handle_id: str, **kwargs: Any) -> dict[str, Any]:
        """Inspect retained evidence (`fr_` or `ev_`) offline."""
        from prism_search.evidence import inspect_evidence

        return inspect_evidence(handle_id, store=self.store, **kwargs)

    async def aextract(
        self,
        url: str,
        *,
        region: str | None = None,
        freshness_days: int | None = None,
        render: str = "off",
        client: Any = None,
    ) -> dict[str, Any]:
        """Safely fetch and extract a single public webpage or PDF with full metadata."""
        from prism_search.fetcher import fetch_safe_document
        from prism_search.regions import load_region_pack

        if render not in {"off", "auto", "always"}:
            raise PrismError(ErrorCode.BAD_INPUT, "render must be one of: off, auto, always")
        pack = load_region_pack(region)
        if render == "always":
            from prism_search.browser import render_safe_document

            doc = await render_safe_document(
                url,
                region=pack,
                freshness_days=freshness_days,
            )
            return doc.model_dump(mode="json", exclude_none=True)
        try:
            doc = await fetch_safe_document(
                url,
                region=pack,
                client=client,
                freshness_days=freshness_days,
            )
        except PrismError as exc:
            if render == "auto" and exc.code == ErrorCode.JS_REQUIRED:
                from prism_search.browser import render_safe_document

                doc = await render_safe_document(
                    exc.final_url or url,
                    region=pack,
                    freshness_days=freshness_days,
                )
            else:
                raise
        return doc.model_dump(mode="json", exclude_none=True)

    def search(self, goal: str, **kwargs: Any) -> dict[str, Any]:
        return _run_sync(self.asearch(goal, **kwargs))

    def expand(self, frontier_id: str, **kwargs: Any) -> dict[str, Any]:
        return _run_sync(self.aexpand(frontier_id, **kwargs))

    def similar(self, target: str, **kwargs: Any) -> dict[str, Any]:
        return _run_sync(self.asimilar(target, **kwargs))

    def verify(self, urls: list[str], **kwargs: Any) -> dict[str, Any]:
        return _run_sync(self.averify(urls, **kwargs))

    def inspect(self, handle_id: str, **kwargs: Any) -> dict[str, Any]:
        from prism_search.evidence import inspect_evidence

        return inspect_evidence(handle_id, store=self.store, **kwargs)

    def extract(self, url: str, **kwargs: Any) -> dict[str, Any]:
        return _run_sync(self.aextract(url, **kwargs))


def search(
    goal: str,
    *,
    ephemeral: bool = True,
    force_lexical: bool = False,
    **kwargs: Any,
) -> dict[str, Any]:
    """One-call synchronous web search using default zero-key keyless providers."""
    with PrismClient(ephemeral=ephemeral, force_lexical=force_lexical) as client:
        return client.search(goal, **kwargs)


def extract(
    url: str,
    *,
    region: str | None = None,
    freshness_days: int | None = None,
    render: str = "off",
    ephemeral: bool = True,
) -> dict[str, Any]:
    """One-call synchronous safe webpage or PDF extraction."""
    with PrismClient(ephemeral=ephemeral) as client:
        return client.extract(url, region=region, freshness_days=freshness_days, render=render)


def verify(
    urls: list[str],
    *,
    ephemeral: bool = True,
    force_lexical: bool = False,
    **kwargs: Any,
) -> dict[str, Any]:
    """One-call synchronous parallel URL verification, 2-hop hub expansion, and fact enrichment."""
    with PrismClient(ephemeral=ephemeral, force_lexical=force_lexical) as client:
        return client.verify(urls, **kwargs)


__all__ = ["PrismClient", "extract", "search", "verify"]
