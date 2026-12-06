"""Discover related pages through topic search, editorial outlinks and discussion links."""

from __future__ import annotations

import asyncio
import re
import time
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from itertools import zip_longest
from urllib.parse import urldefrag, urlsplit

import httpx
import numpy as np
from courlan import extract_domain

from prism_search.contracts import (
    Authority,
    CoverageLedger,
    DiscoveryMode,
    ErrorCode,
    FetchedDocument,
    PrismError,
    ProviderAttempt,
    SaturationDiagnosis,
    ScoredPassage,
    SearchHit,
    Temporality,
    ToolEnvelope,
)
from prism_search.embedder import (
    PrismEmbedder,
    _hash_feature_vector,
    cosine_matrix,
)
from prism_search.pipelines.frontier import _run_cpu, retrieve_document, score_document
from prism_search.providers import (
    ProviderQuery,
    SearchProvider,
    build_providers,
    run_providers_quorum,
    select_providers_for_axes,
)
from prism_search.regions import RegionPack, detect_region_from_text
from prism_search.security import scrub_url_credentials, validate_public_url
from prism_search.signals import content_terms
from prism_search.store import PrismStore

_MAX_CANDIDATES = 30
_MAX_SECONDS = 16
_SIGNALS = ("topic_search", "editorial_link", "discussion_link")


def _clean_url(url: str) -> str:
    # Check syntax and IP literals before cache lookup or sending a URL to a provider.
    # The actual fetch also performs DNS validation at every hop.
    safe = validate_public_url(scrub_url_credentials(url), resolve_dns=False)
    return urldefrag(safe).url


def _domain(url: str) -> str:
    return extract_domain(url) or (urlsplit(url).hostname or "").removeprefix("www.")


@dataclass
class _Visits:
    store: PrismStore
    region: RegionPack
    client: httpx.AsyncClient | None
    deadline: float
    docs: dict[str, FetchedDocument | None] = field(default_factory=dict)
    rejected: list[dict[str, str]] = field(default_factory=list)
    fetched: int = 0
    cached: int = 0
    semaphore: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(6))

    async def read(self, hit: SearchHit, *, timeout: float = 5.0) -> FetchedDocument | None:
        if hit.url in self.docs:
            return self.docs[hit.url]
        try:
            async with asyncio.timeout_at(self.deadline), self.semaphore, asyncio.timeout(timeout):
                doc, cached = await retrieve_document(
                    hit, store=self.store, region=self.region, client=self.client
                )
        except (PrismError, TimeoutError, ValueError, UnicodeError) as exc:
            if isinstance(exc, PrismError):
                code = exc.code
            elif isinstance(exc, TimeoutError):
                code = ErrorCode.TIMEOUT
            else:
                code = ErrorCode.UPSTREAM_BROKEN
            self.rejected.append({"url": hit.url, "code": code.value})
            self.docs[hit.url] = None
            return None
        self.docs[hit.url] = self.docs[doc.final_url] = doc
        self.cached += int(cached)
        self.fetched += int(not cached)
        return doc


def _links(doc: FetchedDocument | None, provider: str) -> list[SearchHit]:
    if doc is None:
        return []
    return [
        SearchHit(url=url, provider=provider, rank=index)
        for index, url in enumerate(doc.signals.outbound_links.external_editorial[:30], 1)
    ]


async def _discover(
    seed: FetchedDocument | None,
    topic: str,
    visits: _Visits,
    providers: Mapping[str, SearchProvider],
    budget: int,
) -> tuple[list[list[SearchHit]], list[ProviderAttempt]]:
    region = visits.region
    names = select_providers_for_axes(
        region,
        temporality=Temporality.EVERGREEN,
        authority=Authority.BALANCED,
        discovery_mode=DiscoveryMode.SEED_NEIGHBORHOOD,
        available_names=set(providers),
    )
    topic_sources = [providers[name] for name in names if name != "hn_algolia"][:5]

    async def query(sources: list[SearchProvider], text: str):
        pq = ProviderQuery(
            query=text,
            region=region,
            langs=region.default_langs,
            limit=min(budget, 10),
            discovery_mode=DiscoveryMode.SEED_NEIGHBORHOOD,
        )
        return await run_providers_quorum(
            sources,
            pq,
            health=visits.store,
            hard_ceiling_s=max(0.0, visits.deadline - asyncio.get_running_loop().time()),
        )

    hn = [providers["hn_algolia"]] if "hn_algolia" in providers else []
    (topical, _, attempts), (mentions, _, hn_attempts) = await asyncio.gather(
        query(topic_sources, topic), query(hn, _clean_url(seed.final_url) if seed else topic)
    )
    attempts.extend(hn_attempts)
    query_terms = content_terms(topic)

    def hit_priority(hit: SearchHit) -> tuple[float, int, str]:
        # Verify every selected page. The provider title only decides which URLs get fetch time.
        title_overlap = len(query_terms & content_terms(hit.title)) / max(1, len(query_terms))
        return -(title_overlap + 1 / (hit.rank + 1)), hit.rank, hit.url

    topical.sort(key=hit_priority)
    if seed:
        mentions = [hit for hit in mentions if hit.extra.get("num_comments") != 0]
    mentions.sort(key=lambda hit: -hit.extra.get("num_comments", 0))
    thread_urls = []
    for hit in mentions:
        thread_url = hit.extra.get("discussion_url")
        if (
            hit.extra.get("num_comments") != 0
            and isinstance(thread_url, str)
            and thread_url not in thread_urls
        ):
            thread_urls.append(thread_url)
    graph_roots = []
    for url in thread_urls[:2]:
        try:
            graph_roots.append(SearchHit(url=_clean_url(url), provider="hn_algolia"))
        except PrismError as exc:
            visits.rejected.append({"code": exc.code.value})
    # A text seed has no outlinks. Read one verified topical page to build its link neighborhood.
    anchor = None
    if not seed and topical:
        try:
            anchor = topical[0].model_copy(update={"url": _clean_url(topical[0].url)})
        except PrismError as exc:
            visits.rejected.append({"code": exc.code.value})
    reads = list({hit.url: hit for hit in [*graph_roots, *([anchor] if anchor else [])]}.values())
    await asyncio.gather(*(visits.read(hit, timeout=3.0) for hit in reads))
    anchor_doc = seed or (visits.docs.get(anchor.url) if anchor else None)
    discussion = []
    for root in graph_roots:
        discussion.extend(_links(visits.docs.get(root.url), "hn_algolia"))

    discussion.extend(mentions)
    return [topical, _links(anchor_doc, "editorial_link"), discussion], attempts


@dataclass
class _Candidate:
    hit: SearchHit
    signals: set[str] = field(default_factory=set)


def _merge_candidates(
    pools: list[list[SearchHit]],
    visits: _Visits,
    seed_urls: set[str],
    seed_domains: set[str],
    budget: int,
) -> dict[str, _Candidate]:
    candidates: dict[str, _Candidate] = {}
    for row in zip_longest(*pools):
        for signal, hit in zip(_SIGNALS, row, strict=True):
            if hit is None:
                continue
            try:
                url = _clean_url(visits.region.rewrite_url(hit.url))
            except PrismError as exc:
                visits.rejected.append({"code": exc.code.value})
                continue
            if url in seed_urls or (seed_domains and _domain(url) in seed_domains):
                continue
            if url not in candidates:
                if len(candidates) >= budget:
                    continue
                candidates[url] = _Candidate(hit.model_copy(update={"url": url}))
            candidates[url].signals.add(signal)
    return candidates


def _rank(
    candidates: dict[str, _Candidate],
    docs: list[FetchedDocument | None],
    topic: str,
    query: str,
    focus: str,
    embedder: PrismEmbedder,
    seed: FetchedDocument | None,
    seed_urls: set[str],
    seed_domains: set[str],
    limit: int,
) -> tuple[list[ScoredPassage], int, int]:
    if not any(docs):
        return [], 0, 0
    query_texts = [query, focus] if focus else [query]
    query_vec = embedder.encode(query_texts, kind="query").mean(axis=0)
    terms = content_terms(topic)
    required_terms = content_terms(focus) or terms
    seed_terms = content_terms(seed.title) if seed else set()
    seed_context = content_terms(seed.content_text[:1100]) if seed and not focus else set()
    unrelated = 0
    rows: list[ScoredPassage] = []
    final_urls: dict[str, int] = {}
    duplicates = 0
    for candidate, doc in zip(candidates.values(), docs, strict=True):
        if not doc:
            continue
        final_url = _clean_url(doc.final_url)
        if final_url in seed_urls or (seed_domains and _domain(final_url) in seed_domains):
            continue
        if seed and seed.content_sha256 == doc.content_sha256:
            duplicates += 1
            continue
        if final_url in final_urls:
            rep = rows[final_urls[final_url]]
            rep.duplicate_count += 1
            duplicates += 1
            for signal in candidate.signals:
                rep.derived_scores[signal] = 1.0
            continue
        row = score_document(doc, candidate.hit.provider, embedder=embedder, query_vector=query_vec)
        if row:
            # Feature hashing can assign a positive cosine to pages with no shared terms.
            observed_terms = content_terms(row.title + " " + row.excerpt)
            overlap = len(terms & observed_terms) / max(1, len(terms))
            # Related tools can share a purpose without using each other's names.
            corroborated = not required_terms.isdisjoint(observed_terms) or (
                len(seed_context & observed_terms) >= 2
            )
            if embedder.scoring_mode == "lexical_fallback" and required_terms and not corroborated:
                unrelated += 1
                continue
            row.derived_scores["term_coverage"] = overlap
            row.derived_scores["seed_term_coverage"] = (
                len(seed_terms & observed_terms) / len(seed_terms) if seed_terms else overlap
            )
            row.derived_scores.update({s: float(s in candidate.signals) for s in _SIGNALS})
            final_urls[final_url] = len(rows)
            rows.append(row)
    if not rows:
        return [], duplicates, unrelated

    neural_mode = embedder.scoring_mode != "lexical_fallback"
    vectors = embedder.encode([row.excerpt for row in rows], kind="passage")
    if neural_mode and required_terms:
        empty_vec = embedder.encode([""], kind="query")[0]
        empty_sims = cosine_matrix(empty_vec, vectors)
        kept_rows: list[ScoredPassage] = []
        kept_vecs: list[np.ndarray] = []
        for row, vec, empty_sim in zip(rows, vectors, empty_sims, strict=True):
            margin = row.derived_scores["cosine"] - float(empty_sim)
            row.derived_scores["semantic_margin"] = margin
            observed_terms = content_terms(row.title + " " + row.excerpt)
            corroborated = not required_terms.isdisjoint(observed_terms) or (
                len(seed_context & observed_terms) >= 2
            )
            if not corroborated and margin < 0.012:
                unrelated += 1
                continue
            kept_rows.append(row)
            kept_vecs.append(vec)
        rows = kept_rows
        if not rows:
            return [], duplicates, unrelated
        vectors = np.stack(kept_vecs, axis=0)

    relevance = np.asarray(
        [
            0.55 * row.derived_scores["cosine"]
            + 0.20 * row.derived_scores["term_coverage"]
            + 0.10 * row.derived_scores["seed_term_coverage"]
            + 0.15 * sum(row.derived_scores[s] for s in _SIGNALS) / len(_SIGNALS)
            for row in rows
        ]
    )
    order = sorted(range(len(rows)), key=lambda i: (-relevance[i], rows[i].url))
    distinct: list[int] = []
    lex_vecs: list[np.ndarray | None] | None = None
    for i in order:
        if distinct:
            similarity = cosine_matrix(vectors[i], vectors[distinct])
            nearest = int(np.argmax(similarity))
            sim = float(similarity[nearest])
            rep_idx = distinct[nearest]
            if sim > 0.90:
                if neural_mode and sim <= 0.955:
                    if lex_vecs is None:
                        lex_vecs = [None] * len(rows)
                    if lex_vecs[i] is None:
                        lex_vecs[i] = _hash_feature_vector(rows[i].excerpt)
                    if lex_vecs[rep_idx] is None:
                        lex_vecs[rep_idx] = _hash_feature_vector(rows[rep_idx].excerpt)
                if embedder.is_near_duplicate_pair(
                    sim,
                    rows[i].excerpt,
                    rows[rep_idx].excerpt,
                    threshold=0.90,
                    lex_vec_a=lex_vecs[i] if lex_vecs is not None else None,
                    lex_vec_b=lex_vecs[rep_idx] if lex_vecs is not None else None,
                ):
                    rows[rep_idx].duplicate_count += rows[i].duplicate_count + 1
                    duplicates += 1
                    continue
        distinct.append(i)
    ranked: list[ScoredPassage] = []
    redundancy = np.zeros(len(rows))
    while distinct and len(ranked) < limit:
        mmr = 0.75 * relevance - 0.25 * redundancy
        index = max(distinct, key=lambda i: mmr[i])
        distinct.remove(index)
        row = rows[index]
        row.rank = len(ranked) + 1
        row.derived_scores["score"] = float(relevance[index])
        row.derived_scores["mmr"] = float(mmr[index])
        ranked.append(row)
        redundancy = np.maximum(redundancy, cosine_matrix(vectors[index], vectors))
    return ranked, duplicates, unrelated


async def find_similar(
    target: str,
    *,
    store: PrismStore,
    focus: str | None = None,
    region: str | None = None,
    exclude_same_domain: bool = False,
    max_results: int = 5,
    embedder: PrismEmbedder | None = None,
    client: httpx.AsyncClient | None = None,
    providers: Mapping[str, SearchProvider] | None = None,
) -> ToolEnvelope:
    """Find verified URL or passage neighbors; retain full evidence and return short excerpts."""
    target = target.strip()
    if not target or len(target) > 12000 or not 1 <= max_results <= 20:
        raise PrismError(
            ErrorCode.BAD_INPUT, "Provide a target of 1–12000 characters and 1–20 results."
        )
    focus = (focus or "").strip()
    if len(focus) > 1000:
        raise PrismError(ErrorCode.BAD_INPUT, "Focus must be at most 1000 characters.")
    url_target = bool(
        re.match(r"^[a-z][a-z0-9+.-]*://|^(?:https?|file|data|javascript):", target, re.I)
    )
    if url_target:
        target = _clean_url(target)
    started = time.perf_counter()
    pack = detect_region_from_text(f"{focus} {target}", region)
    model = (embedder or PrismEmbedder()).for_search()
    visits = _Visits(store, pack, client, asyncio.get_running_loop().time() + _MAX_SECONDS)
    seed = await visits.read(SearchHit(url=target, provider="seed")) if url_target else None
    budget = min(_MAX_CANDIDATES, max(12, max_results * 4))
    rows: list[ScoredPassage] = []
    attempts: list[ProviderAttempt] = []
    duplicates = 0
    unrelated = 0
    topic = ""
    if seed or not url_target:
        seed_text = (seed.title or seed.content_text) if seed else target
        topic = " ".join(f"{focus} {seed_text}".split())[:180]
        query = f"{topic} {(seed.content_text if seed else target)[:1100]}"
        pools, attempts = await _discover(
            seed,
            topic,
            visits,
            providers if providers is not None else build_providers(client),
            budget,
        )
        seed_urls = {target, _clean_url(seed.final_url)} if seed else set()
        seed_domains = {_domain(u) for u in seed_urls} if exclude_same_domain else set()
        candidates = _merge_candidates(pools, visits, seed_urls, seed_domains, budget)
        docs = await asyncio.gather(*(visits.read(c.hit) for c in candidates.values()))
        rows, duplicates, unrelated = await _run_cpu(
            _rank,
            candidates,
            docs,
            topic,
            query,
            focus,
            model,
            seed,
            seed_urls,
            seed_domains,
            max_results,
        )
    counts = Counter(item["code"] for item in visits.rejected)
    satisfied = len(rows) >= max_results
    wall_count = counts[ErrorCode.LOGIN_WALL]
    js_count = counts[ErrorCode.JS_REQUIRED]
    error = None
    if url_target and seed is None:
        error = {"code": visits.rejected[0]["code"], "message": "Could not read the seed URL."}
    envelope = ToolEnvelope(
        ok=error is None,
        error=error,
        tool="find_similar",
        now_context=pack.now_context(),
        results=rows,
        coverage=CoverageLedger(
            scoring_mode=model.scoring_mode,
            pages_fetched=visits.fetched,
            cache_hits=visits.cached,
            pages_rejected_wall=wall_count,
            pages_js_required=js_count,
            providers_ok=sorted({a.provider for a in attempts if a.status == "ok"}),
            providers_failed=sorted({a.provider for a in attempts if a.status == "failed"}),
            providers_degraded=sorted(
                {a.provider for a in attempts if a.status in {"benched", "skipped", "degraded"}}
            ),
            attempts=attempts,
            elapsed_ms=int((time.perf_counter() - started) * 1000),
        ),
        saturation_diagnosis=SaturationDiagnosis(
            status="satisfied" if satisfied else "needs_widening",
            valid_count=len(rows),
            target_yield=max_results,
            filtered_duplicate_count=duplicates,
            filtered_wall_count=wall_count,
            filtered_js_required_count=js_count,
            bottleneck_reason="NONE"
            if satisfied
            else (
                "JS_WALL_HEAVY"
                if js_count + wall_count > len(rows)
                else "DUPLICATE_SPAM"
                if duplicates > len(rows)
                else "LOW_YIELD"
            ),
        ),
        next_hops={"rejected_by_code": dict(counts), "filtered_unrelated_count": unrelated},
    )
    payload = envelope.model_dump(mode="json")
    payload["rejected"] = visits.rejected
    envelope.evidence_id = store.save_evidence(tool_name=envelope.tool, payload=payload)
    # The inspector can return the full passage and all outbound links from its evidence bundle.
    envelope.results = [row.model_copy(deep=True) for row in rows]
    for row in envelope.results:
        row.title = row.title[:200]
        # Prefer an observed sentence containing the user's terms within the retained passage.
        starts = [0, *(m.end() for m in re.finditer(r"(?<=[.!?。])\s+|\n+", row.excerpt))]
        query_terms = content_terms(topic)
        offset = max(
            starts, key=lambda i: len(query_terms & content_terms(row.excerpt[i : i + 260]))
        )
        row.excerpt = row.excerpt[offset : offset + 260]
        start = row.char_span[0] + offset
        row.char_span = (start, start + len(row.excerpt))
        for name in type(row.signals.outbound_links).model_fields:
            links = getattr(row.signals.outbound_links, name)
            del links[3:]
    store.prune_if_needed()
    return envelope
