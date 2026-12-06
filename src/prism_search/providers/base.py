"""Provider base protocol, dynamic orthogonal-axis router, and quorum/grace runner."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from prism_search.contracts import (
    Authority,
    DiscoveryMode,
    ErrorCode,
    PrismError,
    ProviderAttempt,
    SearchHit,
    Temporality,
    TermCandidate,
)
from prism_search.regions import RegionPack


@dataclass
class ProviderQuery:
    query: str
    region: RegionPack
    langs: list[str]
    limit: int = 10
    temporality: Temporality = Temporality.EVERGREEN
    authority: Authority = Authority.BALANCED
    discovery_mode: DiscoveryMode = DiscoveryMode.KNOWN_VOCAB


@dataclass
class ProviderResult:
    provider: str
    hits: list[SearchHit]
    terms: list[TermCandidate]
    elapsed_ms: int = 0


@runtime_checkable
class SearchProvider(Protocol):
    name: str
    supports_terms: bool

    async def search(self, pq: ProviderQuery) -> ProviderResult: ...


class HealthRecorder(Protocol):
    def is_benched(self, provider: str) -> bool: ...
    def record_success(self, provider: str) -> None: ...
    def record_failure(
        self,
        provider: str,
        error_code: str,
        *,
        bench_until_utc_midnight: bool = False,
        retry_after_s: int | None = None,
    ) -> None: ...


def select_providers_for_axes(
    region: RegionPack,
    *,
    temporality: Temporality,
    authority: Authority,
    discovery_mode: DiscoveryMode,
    available_names: set[str],
    explicit_sources: list[str] | None = None,
) -> list[str]:
    """Select ordered provider names dynamically from RegionPack + 4 orthogonal axes."""
    if explicit_sources:
        return [s for s in explicit_sources if s in available_names]

    ordered: list[str] = []

    def add_pool(pool_key: str) -> None:
        for name in region.providers.get(pool_key, []):
            if name in available_names and name not in ordered:
                ordered.append(name)

    if discovery_mode == DiscoveryMode.FUZZY_VOCAB:
        add_pool("concept")
    if temporality == Temporality.LIVE_WINDOW:
        add_pool("live_window")
    elif temporality == Temporality.VERSIONED:
        # Releases are recorded by registries and changelogs, not papers. Packs without
        # a versioned pool keep the old research-first order.
        add_pool("versioned" if region.providers.get("versioned") else "research")
        add_pool("live_window")
    else:
        add_pool("research")
        add_pool("concept")

    # Reorder only sources already eligible for the selected pools so e.g.
    # live_window searches never pull in academic or encyclopedia providers.
    preferred: tuple[str, ...] = ()
    if authority == Authority.PRIMARY_OFFICIAL:
        preferred = ("wikipedia", "wikidata", "openalex", "arxiv", "gnews_rss")
    elif authority == Authority.COMMUNITY_VOICE:
        preferred = ("naver_view", "hn_algolia", "stackexchange")
    priority = [name for name in preferred if name in ordered]
    ordered = priority + [name for name in ordered if name not in priority]

    if not ordered:
        for fallback in ("bing_web", "gnews_rss", "wikipedia", "wikidata"):
            if fallback in available_names and fallback not in ordered:
                ordered.append(fallback)
    if "searxng" in available_names and "searxng" not in ordered:
        ordered.insert(0, "searxng")
    return ordered


async def run_providers_quorum(
    providers: list[SearchProvider],
    pq: ProviderQuery,
    *,
    health: HealthRecorder | None = None,
    per_provider_timeout_s: float = 4.5,
    quorum_providers: int = 2,
    quorum_hits: int = 12,
    grace_window_s: float = 0.4,
    hard_ceiling_s: float = 8.0,
    await_terms: bool = False,
) -> tuple[list[SearchHit], list[TermCandidate], list[ProviderAttempt]]:
    """Run providers concurrently with circuit breaker, quorum, and grace window.

    With `await_terms`, the quorum grace window waits for providers that yield
    term candidates. Fast page providers then cannot cancel the only sources of
    names. The hard ceiling still applies.
    """
    attempts: list[ProviderAttempt] = []
    active: list[SearchProvider] = []
    for p in providers:
        if health is not None and health.is_benched(p.name):
            attempts.append(
                ProviderAttempt(
                    provider=p.name,
                    status="benched",
                    detail="Temporarily benched by circuit breaker",
                )
            )
            continue
        active.append(p)

    if not active:
        return [], [], attempts

    async def _run_one(p: SearchProvider) -> tuple[str, ProviderResult | None, ProviderAttempt]:
        t0 = time.perf_counter()
        try:
            res = await asyncio.wait_for(p.search(pq), timeout=per_provider_timeout_s)
            elapsed = int((time.perf_counter() - t0) * 1000)
            res.elapsed_ms = elapsed
            if health is not None:
                health.record_success(p.name)
            return (
                p.name,
                res,
                ProviderAttempt(
                    provider=p.name,
                    status="ok",
                    hit_count=len(res.hits),
                    elapsed_ms=elapsed,
                ),
            )
        except TimeoutError:
            elapsed = int((time.perf_counter() - t0) * 1000)
            if health is not None:
                health.record_failure(p.name, ErrorCode.TIMEOUT.value)
            return (
                p.name,
                None,
                ProviderAttempt(
                    provider=p.name,
                    status="failed",
                    elapsed_ms=elapsed,
                    error_code=ErrorCode.TIMEOUT.value,
                    detail="Provider exceeded per-provider timeout",
                ),
            )
        except PrismError as exc:
            elapsed = int((time.perf_counter() - t0) * 1000)
            if health is not None and exc.benchable:
                health.record_failure(
                    p.name,
                    exc.code.value,
                    bench_until_utc_midnight=(
                        p.name == "openalex" and exc.code == ErrorCode.RATE_LIMITED
                    ),
                    retry_after_s=exc.retry_after_s,
                )
            return (
                p.name,
                None,
                ProviderAttempt(
                    provider=p.name,
                    status="failed",
                    elapsed_ms=elapsed,
                    error_code=exc.code.value,
                    detail=exc.message,
                ),
            )
        except Exception as exc:  # noqa: BLE001
            elapsed = int((time.perf_counter() - t0) * 1000)
            if health is not None:
                health.record_failure(p.name, ErrorCode.UPSTREAM_BROKEN.value)
            return (
                p.name,
                None,
                ProviderAttempt(
                    provider=p.name,
                    status="failed",
                    elapsed_ms=elapsed,
                    error_code=ErrorCode.UPSTREAM_BROKEN.value,
                    detail=f"{type(exc).__name__}: {exc}"[:300],
                ),
            )

    tasks: dict[asyncio.Task[tuple[str, ProviderResult | None, ProviderAttempt]], str] = {
        asyncio.create_task(_run_one(p)): p.name for p in active
    }
    pending = set(tasks.keys())
    term_names = {p.name for p in active if await_terms and getattr(p, "supports_terms", False)}
    all_hits: list[SearchHit] = []
    all_terms: list[TermCandidate] = []
    seen_urls: set[str] = set()
    ok_count = 0
    started = time.perf_counter()
    grace_deadline: float | None = None

    try:
        while pending:
            now = time.perf_counter()
            remaining = hard_ceiling_s - (now - started)
            if grace_deadline is not None:
                remaining = min(remaining, grace_deadline - now)
            if remaining <= 0:
                break
            done, pending = await asyncio.wait(
                pending,
                timeout=remaining,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not done:
                break
            for task in done:
                _name, res, att = task.result()
                attempts.append(att)
                if res is not None:
                    ok_count += 1
                    for h in res.hits:
                        all_hits.append(h)
                        seen_urls.add(h.url)
                    all_terms.extend(res.terms)
            if (
                grace_deadline is None
                and ok_count >= quorum_providers
                and len(seen_urls) >= quorum_hits
                and not any(tasks[t] in term_names for t in pending)
            ):
                grace_deadline = time.perf_counter() + grace_window_s
    finally:
        for task in pending:
            pname = tasks[task]
            task.cancel()
            attempts.append(
                ProviderAttempt(
                    provider=pname,
                    status="skipped",
                    detail="Cancelled after quorum grace window or ceiling",
                )
            )
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    return all_hits, all_terms, attempts
