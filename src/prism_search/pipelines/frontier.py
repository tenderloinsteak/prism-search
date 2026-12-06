"""Progressive search over verified pages, with immutable evidence for each ring."""

from __future__ import annotations

import asyncio
import datetime as dt
import re
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from itertools import pairwise
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx
import numpy as np

from prism_search.contracts import (
    HANDLE_HINT,
    Authority,
    CoverageLedger,
    DiscoveryMode,
    EmergentSignals,
    ErrorCode,
    FetchedDocument,
    PrismError,
    SaturationDiagnosis,
    ScoredPassage,
    SearchHit,
    SourceClass,
    Temporality,
    TemporalStatus,
    TermCandidate,
    ToolEnvelope,
)
from prism_search.embedder import PrismEmbedder, cosine_matrix, select_top_chunks_lexical
from prism_search.fetcher import fetch_safe_document
from prism_search.providers import (
    ProviderQuery,
    SearchProvider,
    run_providers_quorum,
    select_providers_for_axes,
)
from prism_search.providers.registry import code_terms, trace_first_version
from prism_search.regions import RegionPack, detect_region_from_text, load_region_pack
from prism_search.security import scrub_url_credentials, validate_public_url
from prism_search.signals import content_terms, extract_emergent_phrases, extract_title_terms
from prism_search.store import TTL_BY_TEMPORALITY, PrismStore
from prism_search.temporal import classify_temporal_status, extract_temporal_facts

WALL_BUDGET_S = 9.0
MAX_RING = 5
MAX_PAGE_CANDIDATES = 30
MAX_FETCH_CONCURRENCY = 6
_SUMMARY_EXCERPT_CHARS = 260
_STRATEGIES = {"widen_adjacent", "mine_hubs", "bridge_language", "deepen_terms"}
_PRIMARY = {SourceClass.OFFICIAL_OR_GOV, SourceClass.ACADEMIC, SourceClass.DOCS_OR_WIKI}
_COMMUNITY = {SourceClass.COMMUNITY_OR_FORUM, SourceClass.PERSONAL_BLOG}
_KO_PARTICLE_TRIM_RE = re.compile(
    r"^([가-힣]{2,}?)(?:에서|으로|에게|까지|부터|이나|이|가|을|를|은|는|과|와|의|에|도|만|로)$"
)
_KO_POSTPOSITIONS = frozenset({"에서", "으로", "에게", "까지", "부터", "이나", "의", "에"})
_JP_LEAD_HIRAGANA_RE = re.compile(r"^[\u3040-\u309f]{1,3}(?=[\u4e00-\u9fff\u30a0-\u30ff])")
_KO_CLAUSE_TAIL_RE = re.compile(
    r"^[가-힣]*(?:하면|하여|되어|되는|해야|찾아라?|주세요|세요|나요|까요|있으면|나오는|나오|비교해|정의하지|평가되는지?|신청할|지원할|관람할|열리는)$"
)
_JP_PARTICLE_SPLIT_RE = re.compile(
    r"(?:について|から|まで|では|での|への|とは|として|[はがをにでへとものや、。？！])+"
)
_JP_VERB_NOISE_RE = re.compile(r"(?:できる|きる|確認したい|と呼ばれますか|聞こえます|説明する)$")
_UNSEGMENTED_RUN_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]{10,}")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[?？。!！])\s*|(?<=[A-Za-z])\.\s+")
_DAY_MONTH_STRIP_RE = re.compile(
    r"(?<!\d)\d{1,2}\s*[월月]\s*\d{1,2}\s*[일日](?:[에의까지まで])?|"
    r"\b(?:Jan(?:uary|uar|vier)?|Feb(?:ruary|ruar)?|F[ée]vr(?:ier)?|März|Mar(?:ch|s)?|"
    r"Apr(?:il)?|Avr(?:il)?|Ma[iy]|Jun[ei]|Juin|Jul[iy]|Juil(?:let)?|Aug(?:ust)?|Ao[ûu]t|"
    r"Sep(?:t(?:ember|embre)?)?|Oct(?:ober|obre)?|Okt(?:ober)?|Nov(?:ember|embre)?|"
    r"Dec(?:ember)?|Dez(?:ember)?|D[ée]c(?:embre)?)\.?\s+\d{1,2}(?:st|nd|rd|th)?\b|"
    r"\b\d{1,2}(?:st|nd|rd|th|er|\.)?\s+(?:Jan(?:uary|uar|vier)?|Feb(?:ruary|ruar)?|"
    r"F[ée]vr(?:ier)?|März|Mar(?:ch|s)?|Apr(?:il)?|Avr(?:il)?|Ma[iy]|Jun[ei]|Juin|"
    r"Jul[iy]|Juil(?:let)?|Aug(?:ust)?|Ao[ûu]t|Sep(?:t(?:ember|embre)?)?|Oct(?:ober|obre)?|"
    r"Okt(?:ober)?|Nov(?:ember|embre)?|Dec(?:ember)?|Dez(?:ember)?|D[ée]c(?:embre)?)\.?\b",
    re.IGNORECASE,
)
_QUERY_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_.])v?\d+(?:\.\d+)+(?![0-9.])|[^\W_]+")
_YEAR_SUFFIX_RE = re.compile(r"^((?:19|20)\d{2})[년年]$")
_VERSION_TOKEN_RE = re.compile(r"^v?\d+(?:\.\d+)+$")


def _is_gnews_wrapper(url: str) -> bool:
    parts = urlsplit(url)
    return parts.hostname == "news.google.com" and parts.path.startswith("/rss/articles/")


def _term_salience(token: str, *, position: int = 1) -> tuple[int, int]:
    """Score query term informativeness while keeping versions, years, CJK nouns, and city names."""
    if _VERSION_TOKEN_RE.match(token) or re.match(r"^(?:19|20)\d{2}$", token):
        return (3, 8)
    if re.search(r"[가-힣\u4e00-\u9fff]", token):
        return (1, min(len(token) * 3, 9) + (1 if len(token) == 2 else 0))
    if re.search(r"[\u30a0-\u30ff]", token):
        return (1, min(len(token) * 2, 8))
    is_mid_proper = position > 0 and token[:1].isupper()
    return (2 if is_mid_proper else 1 if len(token) >= 6 else 0, len(token))


def _compress_verbose_query(text: str) -> str | None:
    """Distill a verbose natural-language sentence into a concise search-box query."""
    work = _DAY_MONTH_STRIP_RE.sub(" ", text.strip())
    sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(work) if s.strip()]
    if len(sentences) > 1:
        first_tokens = _QUERY_TOKEN_RE.findall(sentences[0])
        if sum(1 for t in first_tokens if content_terms(t)) >= 4:
            work = sentences[0]

    if _UNSEGMENTED_RUN_RE.search(work):
        pieces: list[str] = []
        for raw_tok in _QUERY_TOKEN_RE.findall(work):
            if _UNSEGMENTED_RUN_RE.search(raw_tok):
                for sub in _JP_PARTICLE_SPLIT_RE.split(raw_tok):
                    cleaned = _JP_VERB_NOISE_RE.sub("", sub.strip()).strip()
                    cleaned = _JP_LEAD_HIRAGANA_RE.sub("", cleaned)
                    if (
                        len(cleaned) >= 2
                        and content_terms(cleaned)
                        and not re.fullmatch(r"[\u3040-\u309f]+", cleaned)
                    ):
                        pieces.append(cleaned)
            else:
                yr = _YEAR_SUFFIX_RE.match(raw_tok)
                tok = yr.group(1) if yr else raw_tok
                if content_terms(tok):
                    pieces.append(tok)
        unique_jp = list(dict.fromkeys(pieces))
        if len(unique_jp) >= 4:
            filtered = [w for w in unique_jp if not re.fullmatch(r"\d{1,2}日", w)]
            cand = " ".join((filtered or unique_jp)[:6])
            return cand if cand.casefold() != text.casefold() else None

    raw_tokens = _QUERY_TOKEN_RE.findall(work)
    cleaned_words: list[str] = []
    token_positions: list[int] = []
    for pos, raw_tok in enumerate(raw_tokens):
        if _VERSION_TOKEN_RE.match(raw_tok):
            if raw_tok not in cleaned_words:
                cleaned_words.append(raw_tok)
                token_positions.append(pos)
            continue
        yr = _YEAR_SUFFIX_RE.match(raw_tok)
        tok = yr.group(1) if yr else raw_tok
        if (
            not content_terms(tok)
            or tok in _KO_POSTPOSITIONS
            or re.fullmatch(r"\d{1,2}[월일]", tok)
            or _KO_CLAUSE_TAIL_RE.match(tok)
        ):
            continue
        m = _KO_PARTICLE_TRIM_RE.match(tok)
        stem = m.group(1) if m else tok
        if content_terms(stem) and not _KO_CLAUSE_TAIL_RE.match(stem) and stem not in cleaned_words:
            cleaned_words.append(stem)
            token_positions.append(pos)
    if len(cleaned_words) <= 2 or (len(sentences) == 1 and len(raw_tokens) < 7):
        return None
    if len(cleaned_words) <= 6:
        cand = " ".join(cleaned_words)
        return cand if cand.casefold() != text.casefold() else None
    keep_idx = set(
        sorted(
            range(len(cleaned_words)),
            key=lambda i: (*_term_salience(cleaned_words[i], position=token_positions[i]), -i),
            reverse=True,
        )[:6]
    )
    cand = " ".join(cleaned_words[i] for i in sorted(keep_idx))
    return cand if cand.casefold() != text.casefold() else None


async def _run_cpu(fn, /, *args, **kwargs):
    """Run synchronous ONNX/numpy work off the asyncio loop without leaving orphan tasks."""
    task = asyncio.create_task(asyncio.to_thread(fn, *args, **kwargs))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.gather(task, return_exceptions=True)
        raise


def _bad(message: str) -> PrismError:
    return PrismError(ErrorCode.BAD_INPUT, message)


def _texts(values: list[str] | None, name: str, limit: int, length: int) -> list[str]:
    if values is None:
        return []
    if not isinstance(values, list) or len(values) > limit:
        raise _bad(f"{name} must be an array of at most {limit} strings")
    if any(not isinstance(v, str) or not v.strip() or len(v) > length for v in values):
        raise _bad(f"{name} contains an empty, invalid, or oversized value")
    return list(dict.fromkeys(v.strip() for v in values))


def _check_int(value: int, name: str, low: int, high: int) -> None:
    if type(value) is not int or not low <= value <= high:
        raise _bad(f"{name} must be an integer from {low} to {high}")


def _check_budget(value: float | int | None) -> float:
    if value is None:
        return WALL_BUDGET_S
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not (2.0 <= float(value) <= 30.0)
    ):
        raise _bad("time_budget_s must be a number from 2.0 to 30.0")
    return float(value)


def _domain_list(values: list[str] | None, name: str) -> list[str]:
    domains = [d.casefold().rstrip(".") for d in _texts(values, name, 50, 253)]
    if any(not re.fullmatch(r"[\w-]+(?:\.[\w-]+)*", d) for d in domains):
        raise _bad(f"{name} must contain hostnames")
    return domains


def _constraints(
    active: bool,
    days: int | None,
    domains: list[str] | None,
    include_domains: list[str] | None = None,
) -> dict:
    if type(active) is not bool:
        raise _bad("must_be_active must be boolean")
    if days is not None:
        _check_int(days, "freshness_days", 1, 3650)
    return {
        "must_be_active": active,
        "freshness_days": days,
        "exclude_domains": _domain_list(domains, "exclude_domains"),
        "include_domains": _domain_list(include_domains, "include_domains"),
    }


def _canonical_url(url: str, region: RegionPack) -> str:
    parts = urlsplit(validate_public_url(region.rewrite_url(url), resolve_dns=False))
    parts = parts._replace(netloc=parts.netloc.lower(), path=parts.path or "/", fragment="")
    return scrub_url_credentials(urlunsplit(parts))


def _excluded(url: str, domains: list[str]) -> bool:
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    return any(host == d or host.endswith("." + d) for d in domains)


def _included(url: str, domains: list[str]) -> bool:
    if not domains:
        return True
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    return any(host == d or host.endswith("." + d) for d in domains)


async def retrieve_document(
    hit: SearchHit,
    *,
    store: PrismStore,
    region: RegionPack,
    client: httpx.AsyncClient | None = None,
    temporality: Temporality = Temporality.EVERGREEN,
    freshness_days: int | None = None,
) -> tuple[FetchedDocument, bool]:
    """Use the stricter of the stored and requested TTL, and re-evaluate dates on cache hits."""
    url = _canonical_url(hit.url, region)
    ttl = TTL_BY_TEMPORALITY[temporality]
    doc = store.get_cached_document(url)
    if doc is not None and time.time() - doc.fetched_at < ttl:
        doc.temporal = extract_temporal_facts(
            f"{doc.title}\n{doc.content_text}",
            region=region,
            published_at=doc.temporal.published_at or hit.published_at,
            freshness_days=freshness_days,
            structured_ranges=doc.signals.structured_date_ranges,
        )
        return doc, True
    doc = await fetch_safe_document(
        url,
        region=region,
        client=client,
        published_hint=hit.published_at,
        freshness_days=freshness_days,
    )
    store.save_document(doc, ttl_seconds=ttl)
    return doc, False


def score_document(
    doc: FetchedDocument,
    provider: str,
    *,
    embedder: PrismEmbedder,
    query_vector: np.ndarray,
    authority: Authority = Authority.BALANCED,
    query_text: str | None = None,
    prefer_window: bool = False,
) -> ScoredPassage | None:
    if not doc.chunks:
        return None
    chunks = doc.chunks
    encode_texts = [c.text for c in chunks]
    if embedder.scoring_mode != "lexical_fallback" and len(chunks) > 6:
        # Prefilter long pages lexically before ONNX inference, keeping chunk 0 for lead context.
        chosen_idx = select_top_chunks_lexical(query_text or "", encode_texts, top_k=6)
        chunks = [chunks[i] for i in chosen_idx]
        encode_texts = [c.text[:512] for c in chunks]
    vecs = embedder.encode(encode_texts, kind="passage")
    scores = cosine_matrix(query_vector, vecs)
    idx = int(np.argmax(scores))
    chunk = chunks[idx]
    # Chunk text may have leading/trailing whitespace trimmed by the extractor.
    start = doc.content_text.find(chunk.text, chunk.char_start, chunk.char_end)
    if start < 0:
        start = chunk.char_start
    # Keep a verbatim date window visible even in the compact MCP excerpt.
    date_span = doc.temporal.observed_deadline_span if prefer_window else None
    if date_span:
        date_at = doc.content_text.find(date_span, start, chunk.char_end)
        if date_at >= 0 and date_at + len(date_span) > start + _SUMMARY_EXCERPT_CHARS:
            start = max(start, date_at - 90)
    excerpt = doc.content_text[start : min(start + 600, chunk.char_end)]
    if not excerpt.strip():
        return None
    bonus = 0.0
    if authority == Authority.PRIMARY_OFFICIAL and doc.signals.source_class in _PRIMARY:
        bonus = 0.12
    if authority == Authority.COMMUNITY_VOICE and doc.signals.source_class in _COMMUNITY:
        bonus = 0.12
    cosine = float(scores[idx])
    return ScoredPassage(
        rank=0,
        url=doc.url,
        final_url=doc.final_url,
        title=doc.title,
        provider=provider,
        source_class=doc.signals.source_class,
        fetched_at=doc.fetched_at,
        content_sha256=doc.content_sha256,
        char_span=(start, start + len(excerpt)),
        excerpt=excerpt,
        temporal=doc.temporal,
        signals=doc.signals,
        derived_scores={"cosine": cosine, "authority_bonus": bonus, "score": cosine + bonus},
    )


@dataclass
class _Ring:
    store: PrismStore
    frontier: dict
    client: httpx.AsyncClient | None
    providers: dict[str, SearchProvider]
    embedder: PrismEmbedder
    deadline: float
    number: int
    evidence: dict
    region: RegionPack = field(init=False)
    seen: set[str] = field(init=False)
    coverage: CoverageLedger = field(init=False)
    records: list[dict] = field(default_factory=list)
    skipped_queries: list[str] = field(default_factory=list)
    rejected: list[dict] = field(init=False)
    passages: list[ScoredPassage] = field(init=False)
    terms: list[TermCandidate] = field(init=False)
    carried_terms: int = field(init=False)
    document_samples: dict[str, str] = field(init=False)

    def __post_init__(self):
        self.region = load_region_pack(self.frontier["axes"]["region"])
        self.seen = set(self.frontier["seen_urls"])
        self.coverage = CoverageLedger.model_validate(
            self.evidence.get("coverage") or {"scoring_mode": self.embedder.scoring_mode}
        )
        self.rejected = list(self.evidence.get("rejected", []))
        self.document_samples = dict(self.evidence.get("document_samples", {}))
        self.passages = [
            ScoredPassage.model_validate(p) for p in self.evidence.get("candidates", [])
        ]
        self.terms = EmergentSignals.model_validate(
            self.frontier.get("emergent_signals") or {}
        ).discovered_terms
        # Earlier rings already ranked these against the request. New ones are appended.
        self.carried_terms = len(self.terms)

    @property
    def trace_terms(self) -> list[str]:
        return code_terms(self.frontier["goal"], *self.rules.get("seed_queries", []))

    @property
    def axes(self):
        return self.frontier["axes"]

    @property
    def rules(self):
        return self.frontier["constraints"]

    def time_left(self):
        return max(0.0, self.deadline - time.monotonic())

    async def gather_hits(self, queries: list[str], extra_sources: list[str]) -> list[SearchHit]:
        selected = select_providers_for_axes(
            self.region,
            temporality=self.axes["temporality"],
            authority=self.axes["authority"],
            discovery_mode=self.axes["discovery_mode"],
            available_names=set(self.providers),
        )
        names = list(dict.fromkeys([*extra_sources, *selected]))
        history = self.store.list_frontier_queries(self.frontier["frontier_id"])
        prior = [r["query_text"] for r in history]
        prior_norm = {" ".join(q.casefold().split()) for q in prior}
        prior_semantic = [r["query_text"] for r in history if r.get("hit_count", 1) > 0]

        def _select_queries() -> tuple[list[tuple[str, np.ndarray]], list[str]]:
            prior_texts = list(prior_semantic)
            prior_vectors = (
                list(self.embedder.encode(prior_texts, kind="query")) if prior_texts else []
            )
            chosen = []
            skipped = []
            for q in queries:
                normalized = " ".join(q.casefold().split())
                if (
                    normalized in prior_norm
                    or self.embedder.is_duplicate_query(q, prior_vectors, prior_texts=prior_texts)[
                        0
                    ]
                ):
                    skipped.append(q)
                    continue
                vec = self.embedder.encode([q], kind="query")[0]
                chosen.append((q, vec))
                prior_norm.add(normalized)
                prior_texts.append(q)
                prior_vectors.append(vec)
                if len(chosen) == 5:
                    break
            return chosen, skipped

        scheduled, skipped = await _run_cpu(_select_queries)
        self.skipped_queries.extend(skipped)

        gate = asyncio.Semaphore(2)

        async def run(q, vec):
            async with gate:
                left = self.time_left()
                if left < 0.05:
                    self.skipped_queries.append(q)
                    return []
                pq = ProviderQuery(
                    query=q,
                    region=self.region,
                    langs=self.axes["langs"],
                    temporality=self.axes["temporality"],
                    authority=self.axes["authority"],
                    discovery_mode=self.axes["discovery_mode"],
                )
                hits, terms, attempts = await run_providers_quorum(
                    [self.providers[n] for n in names],
                    pq,
                    health=self.store,
                    hard_ceiling_s=min(3.8, left),
                    per_provider_timeout_s=min(3.5, left),
                    await_terms=self.axes["discovery_mode"] == DiscoveryMode.FUZZY_VOCAB,
                )
                self.records.append(
                    {
                        "query_text": q,
                        "query_embedding": vec,
                        "providers": names,
                        "hit_count": len(hits),
                    }
                )
                self.terms.extend(terms)
                self.coverage.attempts.extend(attempts)
                return hits

        groups = await asyncio.gather(*(run(q, v) for q, v in scheduled))
        anchors = self.anchors()
        return sorted(
            (h for group in groups for h in group),
            key=lambda h: (
                -_overlap(h.title + " " + h.snippet, anchors),
                h.rank,
                names.index(h.provider) if h.provider in names else len(names),
                h.url,
            ),
        )

    async def verify(self, hits: list[SearchHit], *, reserve_time: float = 0) -> list[dict]:
        pending: dict[str, SearchHit] = {}
        include_domains = self.rules.get("include_domains", [])
        for hit in hits:
            try:
                url = _canonical_url(hit.url, self.region)
            except (PrismError, ValueError) as exc:
                code = exc.code if isinstance(exc, PrismError) else ErrorCode.BAD_INPUT
                self.rejected.append({"provider": hit.provider, "code": str(code)})
                continue
            facts = hit.extra.get("facts") if isinstance(hit.extra, dict) else None
            if url in pending and facts and not pending[url].extra.get("facts"):
                pending[url] = pending[url].model_copy(update={"extra": {"facts": facts}})
            if (
                url in self.seen
                or url in pending
                or _excluded(url, self.rules["exclude_domains"])
                or not _included(url, include_domains)
            ):
                continue
            if _is_gnews_wrapper(url):
                # Encrypted Google News RSS wrapper pages serve a 611 KB JS shell with zero body text.
                self.seen.add(url)
                self.rejected.append(
                    {"url": url, "provider": hit.provider, "code": str(ErrorCode.JS_REQUIRED)}
                )
                self.coverage.pages_js_required += 1
                continue
            pending[url] = SearchHit(
                url=url,
                provider=hit.provider,
                published_at=hit.published_at,
                extra={"facts": facts} if facts else {},
            )

        query = self.rules.get("hyde") or self.frontier["goal"]
        qvec = (await _run_cpu(self.embedder.encode, [query], kind="query"))[0]
        semaphore = asyncio.Semaphore(MAX_FETCH_CONCURRENCY)

        async def fetch(hit):
            async with semaphore:
                left = self.time_left() - reserve_time
                if left <= 0 or hit.url in self.seen:
                    return
                self.seen.add(hit.url)
                try:
                    async with asyncio.timeout(left):
                        doc, cached = await retrieve_document(
                            hit,
                            store=self.store,
                            region=self.region,
                            client=self.client,
                            temporality=self.axes["temporality"],
                            freshness_days=self.rules["freshness_days"],
                        )
                    self.coverage.cache_hits += int(cached)
                    self.coverage.pages_fetched += int(not cached)
                    self.seen.add(_canonical_url(doc.final_url, self.region))
                    if _excluded(doc.final_url, self.rules["exclude_domains"]) or not _included(
                        doc.final_url, include_domains
                    ):
                        self.rejected.append({"url": hit.url, "code": "EXCLUDED_DOMAIN"})
                        return
                    if self.time_left() - reserve_time < 0.15:
                        self.rejected.append({"url": hit.url, "code": str(ErrorCode.TIMEOUT)})
                        return
                    scored = await _run_cpu(
                        score_document,
                        doc,
                        hit.provider,
                        embedder=self.embedder,
                        query_vector=qvec,
                        authority=self.axes["authority"],
                        query_text=query,
                        prefer_window=(
                            self.axes["temporality"] == Temporality.LIVE_WINDOW
                            or self.rules["must_be_active"]
                        ),
                    )
                    if scored and self.axes["temporality"] == Temporality.VERSIONED:
                        trace = trace_first_version(doc.content_text, self.trace_terms)
                        if trace:
                            scored = scored.model_copy(update={"version_trace": trace})
                    if scored and hit.extra.get("facts"):
                        scored = scored.model_copy(
                            update={"source_facts": dict(hit.extra["facts"])}
                        )
                    if scored:
                        body = doc.content_text
                        if len(body) > 2400:
                            middle = len(body) // 2
                            body = " ".join(
                                (body[:800], body[middle - 400 : middle + 400], body[-800:])
                            )
                        self.document_samples[doc.content_sha256] = body
                        self.passages.append(scored)
                    else:
                        self.rejected.append({"url": hit.url, "code": "EMPTY_DOCUMENT"})
                except (TimeoutError, PrismError, ValueError, UnicodeError) as exc:
                    if isinstance(exc, PrismError):
                        code = exc.code
                    elif isinstance(exc, TimeoutError):
                        code = ErrorCode.TIMEOUT
                    else:
                        code = ErrorCode.UPSTREAM_BROKEN
                    self.rejected.append(
                        {"url": hit.url, "provider": hit.provider, "code": str(code)}
                    )
                    self.coverage.pages_js_required += int(code == ErrorCode.JS_REQUIRED)
                    self.coverage.pages_rejected_wall += int(code == ErrorCode.LOGIN_WALL)

        ordered_pending = sorted(
            pending.values(),
            key=lambda hit: _is_gnews_wrapper(hit.url),
        )
        await asyncio.gather(*(fetch(hit) for hit in ordered_pending[:MAX_PAGE_CANDIDATES]))
        return [
            h.model_dump(exclude_defaults=True) for u, h in pending.items() if u not in self.seen
        ][:80]

    def anchors(self) -> list[set[str]]:
        return [
            content_terms(q)
            for q in (
                self.frontier["goal"],
                *self.rules.get("seed_queries", []),
                self.rules.get("hyde") or "",
            )
            if q
        ]

    async def try_reserve(self, pending: list[dict], queries: list[str]) -> list[dict]:
        reserve = self.providers.get("ddg_reserve")
        if not reserve or not self.records or self.time_left() < 0.4:
            return pending
        if any(reserve.name in r["providers"] for r in self.records):
            return pending
        today = dt.date.fromisoformat(self.region.now_context().iso_date)
        anchors = self.anchors()
        valid = {
            p.content_sha256
            for p in self.passages
            if not self.eligibility(p, today)
            and _overlap(p.title + " " + p.excerpt, anchors) >= 0.35
        }
        if len(valid) >= self.rules["target_yield"]:
            return pending
        by_query = {r["query_text"]: r for r in self.records}
        record = next((by_query[q] for q in queries if q in by_query), self.records[0])
        pq = ProviderQuery(
            query=record["query_text"],
            region=self.region,
            langs=self.axes["langs"],
            temporality=self.axes["temporality"],
            authority=self.axes["authority"],
            discovery_mode=self.axes["discovery_mode"],
        )
        left = min(self.time_left(), 3.0)
        hits, terms, attempts = await run_providers_quorum(
            [reserve],
            pq,
            health=self.store,
            per_provider_timeout_s=left,
            hard_ceiling_s=left,
            quorum_providers=1,
        )
        record["providers"] = [*record["providers"], reserve.name]
        record["hit_count"] += len(hits)
        self.coverage.attempts.extend(attempts)
        self.terms.extend(terms)
        if not hits:
            return pending
        return await self.verify([*hits, *(SearchHit.model_validate(h) for h in pending)])

    def rescore(
        self, texts: list[str], *, goal_only: bool = False
    ) -> dict[str, tuple[float, float]]:
        """Recompute retained and new evidence in the request's current vector space."""
        if not texts:
            return {}
        raw_queries = (
            (self.frontier["goal"], self.rules.get("hyde"))
            if goal_only
            else (
                self.frontier["goal"],
                self.rules.get("hyde"),
                *self.rules.get("seed_queries", []),
            )
        )
        queries = list(dict.fromkeys(q for q in raw_queries if q))
        queries = self.embedder.encode([*queries, ""], kind="query")
        unique = list(dict.fromkeys(texts))
        passages = self.embedder.encode(unique, kind="passage")
        # E5 vectors are unit-normalized. Compare to the empty query to discount
        # passages that score highly for almost any input, including across languages.
        scores = np.max(queries[:-1] @ passages.T, axis=0)
        margins = scores - (passages @ queries[-1])
        return {
            t: (float(score), float(margin))
            for t, score, margin in zip(unique, scores, margins, strict=True)
        }

    def eligibility(self, p: ScoredPassage, today: dt.date) -> str | None:
        include_domains = self.rules.get("include_domains", [])
        if (
            _excluded(p.url, self.rules["exclude_domains"])
            or _excluded(p.final_url, self.rules["exclude_domains"])
            or (
                not _included(p.url, include_domains)
                and not _included(p.final_url, include_domains)
            )
        ):
            return "EXCLUDED_DOMAIN"
        temporal = p.temporal
        if temporal.date_basis == "standalone" and temporal.end_date is not None:
            # A retained frontier may contain a legacy standalone date scored as a deadline.
            temporal.observed_date = temporal.end_date
            temporal.observed_date_span = temporal.observed_deadline_span
            temporal.observed_deadline_span = None
            temporal.end_date = None
        try:
            published = dt.date.fromisoformat((temporal.published_at or "")[:10])
        except ValueError:
            published = None
        temporal.temporal_status = classify_temporal_status(
            today,
            start_date=dt.date.fromisoformat(temporal.start_date) if temporal.start_date else None,
            end_date=dt.date.fromisoformat(temporal.end_date) if temporal.end_date else None,
            published=published,
            closed=bool(temporal.closure_markers),
            freshness_days=self.rules["freshness_days"],
        )
        live = self.axes["temporality"] == Temporality.LIVE_WINDOW or self.rules["must_be_active"]
        if live and (
            temporal.temporal_status == TemporalStatus.EXPIRED
            or (temporal.end_date and temporal.end_date < today.isoformat())
        ):
            return "EXPIRED"
        if self.rules["must_be_active"] and (
            temporal.date_basis not in {"range", "deadline"}
            or temporal.temporal_status not in {TemporalStatus.ACTIVE, TemporalStatus.CLOSING_SOON}
        ):
            return "ACTIVE_UNVERIFIED"
        days = self.rules["freshness_days"]
        if days is not None:
            if not published:
                return "FRESHNESS_UNVERIFIED"
            age = (today - published).days
            if not 0 <= age <= days:
                return "OUTSIDE_FRESHNESS"
        return None

    async def snapshot(self, tool: str, pending: list[dict], started: float) -> ToolEnvelope:
        fid = self.frontier["frontier_id"]
        ctx = self.region.now_context()
        today = dt.date.fromisoformat(ctx.iso_date)
        eligible, filtered, relevant = [], [], []
        anchors = self.anchors()
        lexical = self.embedder.scoring_mode == "lexical_fallback"
        fts = (
            self.store.search_chunks_fts(
                self.frontier["goal"],
                urls=[p.url for p in self.passages],
                limit=100,
            )
            if lexical and self.passages
            else []
        )
        fts_urls = list(dict.fromkeys(row["url"] for row in fts))
        # A widening ring can return many new names. Deduplicate fresh candidates first
        # and keep the earlier ranked names in the pool so duplicates do not crowd them out.
        carried = self.terms[: self.carried_terms]
        fresh_terms = _distinct_terms(
            t
            for t in sorted(self.terms[self.carried_terms :], key=lambda t: -t.confidence)
            if _is_name(t)
        )
        term_candidates = carried + fresh_terms[: max(0, 32 - len(carried))]
        term_text = [_term_profile(t) for t in term_candidates]
        texts = [p.title + " " + p.excerpt for p in self.passages]
        if not lexical:
            warm_passages = list(
                dict.fromkeys([*texts, *term_text, *(_names(t) for t in term_candidates)])
            )
            if warm_passages:
                await _run_cpu(self.embedder.encode, warm_passages, kind="passage")
        scores_by_text = await _run_cpu(self.rescore, texts)
        term_scores_by_text = (
            {}
            if lexical or not term_text
            else await _run_cpu(self.rescore, term_text, goal_only=True)
        )
        for p, text in zip(self.passages, texts, strict=True):
            cosine, margin = scores_by_text[text]
            p.derived_scores["cosine"] = cosine
            p.derived_scores.pop("semantic_margin", None)
            if not lexical:
                p.derived_scores["semantic_margin"] = margin
            reason = self.eligibility(p, today)
            overlap = _overlap(f"{p.title} {p.excerpt}", anchors)
            if overlap < 0.35 and (lexical or margin < 0.008):
                reason = reason or "LOW_RELEVANCE"
            else:
                relevant.append(p)
            if reason:
                filtered.append(
                    {
                        "url": p.url,
                        "final_url": p.final_url,
                        "code": reason,
                        "content_sha256": p.content_sha256,
                        "temporal": p.temporal.model_dump(mode="json"),
                    }
                )
                continue
            scores = p.derived_scores
            fts_bonus = 0.06 / (1 + fts_urls.index(p.url)) if p.url in fts_urls else 0
            recency = 0.0
            if self.axes["temporality"] != Temporality.EVERGREEN and p.temporal.published_at:
                try:
                    age = (today - dt.date.fromisoformat(p.temporal.published_at[:10])).days
                    recency = 0.08 / (1 + age / 30) if age >= 0 else 0.0
                except ValueError:
                    pass
            # A registry's own record of a release outranks pages that only mention it.
            # A page whose own version list mentions the requested identifier is direct
            # evidence for "since which version".
            record = 0.0
            if self.axes["temporality"] == Temporality.VERSIONED:
                record = 0.08 * bool(p.source_facts.get("latest_version")) + 0.1 * bool(
                    p.version_trace
                )
            # Dated items (events, calls, postings) live on their own pages. A site's
            # front page is a lead to them, not one of them.
            front = (
                -0.12
                if self.axes["temporality"] == Temporality.LIVE_WINDOW
                and _is_front_page(p.final_url)
                else 0.0
            )
            scores.update(
                lexical_coverage=overlap,
                fts_bonus=fts_bonus,
                recency_bonus=recency,
                record_bonus=record,
                front_page_penalty=front,
                score=scores["cosine"]
                + scores["authority_bonus"]
                + fts_bonus
                + recency
                + record
                + front
                + 0.15 * overlap,
            )
            eligible.append(p)
        # Use a compact head+tail body sample (<= 900 chars) rather than full chunks for repost dedup.
        dedup_samples: list[str] = []
        for p in eligible:
            sample = self.document_samples.get(p.content_sha256, p.excerpt)
            if len(sample) > 900:
                sample = sample[:450] + " " + sample[-450:]
            dedup_samples.append(sample)
        kept = await _run_cpu(
            self.embedder.collapse_near_duplicates,
            dedup_samples,
            priority_scores=[
                (2 if p.source_class in _PRIMARY else 0) + p.derived_scores["score"]
                for p in eligible
            ],
        )
        results = sorted(
            (eligible[i].model_copy(update={"duplicate_count": count}) for i, count in kept),
            key=lambda p: (-p.derived_scores["score"], p.final_url),
        )
        for i, p in enumerate(results, 1):
            p.rank = i
        target = self.rules["target_yield"]
        hosts = {urlsplit(p.final_url).hostname for p in results}
        satisfied = len(results) >= target and len(hosts) >= min(target, 2)
        expired = [r for r in filtered if r["code"] == "EXPIRED"]
        duplicates = len(eligible) - len(results)
        bottlenecks = {
            "EXPIRED_HEAVY": len(expired),
            "DUPLICATE_SPAM": duplicates,
            "JS_WALL_HEAVY": self.coverage.pages_js_required + self.coverage.pages_rejected_wall,
        }
        reason = max(bottlenecks, key=bottlenecks.get)
        if not bottlenecks[reason]:
            reason = (
                "VOCAB_MISMATCH"
                if self.axes["discovery_mode"] == DiscoveryMode.FUZZY_VOCAB and not self.terms
                else "LOW_YIELD"
            )
        diagnosis = SaturationDiagnosis(
            status="satisfied" if satisfied else "needs_widening",
            valid_count=len(results),
            target_yield=target,
            filtered_expired_count=len(expired),
            filtered_duplicate_count=duplicates,
            filtered_wall_count=self.coverage.pages_rejected_wall,
            filtered_js_required_count=self.coverage.pages_js_required,
            bottleneck_reason="NONE" if satisfied else reason,
        )
        queries = [r["query_text"] for r in self.store.list_frontier_queries(fid) + self.records]
        terms: dict[str, TermCandidate] = {}
        verified_keys: set[str] = set()
        for term, text in zip(term_candidates, term_text, strict=True):
            key = term.wikidata_qid or term.canonical_en or term.canonical_local
            labels = [
                v
                for v in (term.canonical_en, term.canonical_local, *term.aliases)
                if v and len(v) >= 2
            ]
            verified_label = any(
                label.casefold() in (p.title + " " + p.excerpt).casefold()
                for label in labels
                for p in relevant
            )
            if key and (
                (not lexical and term_scores_by_text[text][1] >= 0.008)
                or verified_label
                or _overlap(" ".join([*labels, term.definition_snippet]), anchors) >= 0.35
            ):
                terms.setdefault(key, term)
                if verified_label:
                    verified_keys.add(key)
        # Descriptive goals rarely match an encyclopedia entry. Names that verified
        # pages on two or more hosts put in their titles become inferred candidates.
        known = {
            label.casefold()
            for term in terms.values()
            for label in (term.canonical_en, term.canonical_local, *term.aliases)
            if label
        }
        titles = [(urlsplit(p.final_url).hostname or "", p.title, p.excerpt) for p in relevant]
        mined = [
            TermCandidate(
                canonical_en=surface if surface.isascii() else None,
                canonical_local=None if surface.isascii() else surface,
                definition_snippet=f"Shared by page titles on {host_count} hosts.",
                confidence=round(min(0.85, 0.4 + 0.15 * host_count), 3),
                provider_hits=["page_titles"],
            )
            for surface, host_count in extract_title_terms(titles, queries)
            if surface.casefold() not in known
        ]
        all_candidates = [*terms.values(), *mined]
        is_fuzzy = self.axes["discovery_mode"] == DiscoveryMode.FUZZY_VOCAB
        goal_text = self.frontier["goal"]
        anchor_keys = (
            {
                t.wikidata_qid or t.canonical_en or t.canonical_local
                for t in carried[:5]
                if "wikipedia" in t.provider_hits or "wikidata" in t.provider_hits
            }
            if self.number > 0
            else set()
        )

        def _is_verified(term: TermCandidate) -> bool:
            if "page_titles" in term.provider_hits:
                return True
            k = term.wikidata_qid or term.canonical_en or term.canonical_local
            return bool(k and k in verified_keys)

        def _is_ring0_anchor(term: TermCandidate) -> bool:
            if not anchor_keys:
                return False
            k = term.wikidata_qid or term.canonical_en or term.canonical_local
            return bool(k and k in anchor_keys)

        if not lexical and all_candidates:
            # Score against the original goal/HyDE rather than expansion queries.
            # Knowledge-graph entries may match via definition_snippet; title-mined
            # names keep the bare-name margin gate.
            name_margins = await _run_cpu(
                self.rescore, [_names(t) for t in all_candidates], goal_only=True
            )
            filtered_candidates = [
                t
                for t in all_candidates
                if set(t.provider_hits) != {"page_titles"} or name_margins[_names(t)][1] >= 0.008
            ]

            def _neural_term_score(term: TermCandidate) -> tuple[float, float]:
                name_m = name_margins[_names(term)][1]
                if set(term.provider_hits) == {"page_titles"}:
                    base = name_m
                else:
                    prof = _term_profile(term)
                    full_m = (
                        term_scores_by_text[prof][1]
                        if prof in term_scores_by_text and term.definition_snippet.strip()
                        else name_m
                    )
                    base = max(name_m, full_m)
                echo = -0.025 if (is_fuzzy and _is_goal_echo(term, goal_text)) else 0.0
                corrob = 0.008 if _is_verified(term) else 0.0
                anchor_bonus = 0.006 if _is_ring0_anchor(term) else 0.0
                return (base + echo + corrob + anchor_bonus, term.confidence)

            ranked = sorted(filtered_candidates, key=_neural_term_score, reverse=True)
        elif all_candidates:
            goal_anchors = [
                content_terms(q) for q in (goal_text, self.rules.get("hyde") or "") if q
            ]
            profiles = [_term_profile(t) for t in all_candidates]
            lex_scores = await _run_cpu(self.rescore, profiles, goal_only=True)

            def _lexical_term_score(term: TermCandidate) -> tuple[float, float]:
                prof = _term_profile(term)
                goal_ov = _overlap(prof, goal_anchors)
                lex_cos = max(0.0, lex_scores[prof][0])
                echo = -0.25 if (is_fuzzy and _is_goal_echo(term, goal_text)) else 0.0
                corrob = 0.20 if _is_verified(term) else 0.0
                anchor_bonus = 0.08 if _is_ring0_anchor(term) else 0.0
                return (
                    goal_ov + 0.5 * lex_cos + corrob + anchor_bonus + 0.25 * term.confidence + echo,
                    term.confidence,
                )

            ranked = sorted(all_candidates, key=_lexical_term_score, reverse=True)
        else:
            ranked = []
        ranked = _distinct_terms(t for t in ranked if _is_name(t))
        signals = EmergentSignals(
            discovered_terms=ranked[:24],
            emergent_phrases=extract_emergent_phrases(
                [(urlsplit(p.final_url).hostname or "", p.excerpt) for p in relevant], queries
            ),
            discovered_hubs=[
                {"url": p.final_url, "outbound_count": p.signals.hub_outbound_count}
                for p in relevant
                if p.signals.is_hub
            ][:12],
        )
        self.coverage.elapsed_ms += int((time.monotonic() - started) * 1000)
        self.coverage.scoring_mode = self.embedder.scoring_mode
        for attr, statuses in (
            ("providers_ok", {"ok"}),
            ("providers_failed", {"failed"}),
            ("providers_degraded", {"degraded", "skipped", "benched"}),
        ):
            setattr(
                self.coverage,
                attr,
                sorted({a.provider for a in self.coverage.attempts if a.status in statuses}),
            )
        out = ToolEnvelope(
            tool=tool,
            frontier_id=fid,
            ring=self.number,
            now_context=ctx,
            results=results[:target],
            coverage=self.coverage,
            saturation_diagnosis=diagnosis,
            emergent_signals=signals,
            next_hops={
                "can_expand": self.number < MAX_RING,
                "temporality": str(
                    getattr(self.axes["temporality"], "value", self.axes["temporality"])
                ),
                "distinct_hosts": len(hosts),
                "additional_hosts_needed": max(0, min(target, 2) - len(hosts)),
                "skipped_queries": self.skipped_queries,
                "pending_urls": len(pending),
                "deadline_reached": not self.time_left(),
                "rejections": dict(Counter(r["code"] for r in self.rejected + filtered)),
            },
        )
        payload = out.model_dump(mode="json")
        payload.update(
            results=[p.model_dump(mode="json") for p in results],
            expired=expired,
            rejected=self.rejected,
            filtered=filtered,
            pending=pending,
            candidates=[p.model_dump(mode="json") for p in self.passages],
            document_samples=self.document_samples,
        )
        out.evidence_id = self.store.commit_frontier_ring(
            fid,
            ring=self.number,
            seen_urls=sorted(self.seen),
            emergent_signals=signals,
            query_records=self.records,
            constraints=self.rules,
            tool_name=tool,
            payload=payload,
        )
        return _summary(out)


_NAME_MAX_WORDS = 6
_NAME_MAX_CHARS = 60
_WIKI_META_TITLE_RE = re.compile(
    r"^(?:list|index|outline|timeline) of\b|"
    r"\((?:disambiguation|동음이의|曖昧さ回避|Begriffsklärung|homonymie)\)\s*$",
    re.IGNORECASE,
)


def _label_key(label: str) -> str:
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", label).casefold())


def _is_name(term: TermCandidate) -> bool:
    """A concept name is short. Knowledge graphs also index article and list titles."""
    labels = [v for v in (term.canonical_en, term.canonical_local) if v]
    if any(_WIKI_META_TITLE_RE.search(v) for v in labels):
        return False
    return any(len(v) <= _NAME_MAX_CHARS and len(v.split()) <= _NAME_MAX_WORDS for v in labels)


def _distinct_terms(terms) -> list[TermCandidate]:
    """Keep the best-ranked candidate per canonical name and fold later copies into it.

    Providers and rings return one concept with different case, punctuation or
    sources. Copies would otherwise fill the first slots that callers read.
    """
    out: list[TermCandidate] = []
    owner: dict[str, int] = {}
    for term in terms:
        keys = {
            k for k in (_label_key(v) for v in (term.canonical_en, term.canonical_local) if v) if k
        }
        if not keys:
            continue
        index = next((owner[k] for k in keys if k in owner), None)
        if index is None:
            for k in keys:
                owner[k] = len(out)
            out.append(term)
            continue
        kept = out[index]
        known = {
            _label_key(v) for v in (kept.canonical_en, kept.canonical_local, *kept.aliases) if v
        }
        extra = [
            v
            for v in (term.canonical_en, term.canonical_local, *term.aliases)
            if v and _label_key(v) not in known and not known.add(_label_key(v))
        ]
        out[index] = kept.model_copy(
            update={
                "canonical_en": kept.canonical_en or term.canonical_en,
                "canonical_local": kept.canonical_local or term.canonical_local,
                "wikidata_qid": kept.wikidata_qid or term.wikidata_qid,
                "aliases": [*kept.aliases, *extra][:16],
                "definition_snippet": kept.definition_snippet or term.definition_snippet,
                "confidence": max(kept.confidence, term.confidence),
                "provider_hits": list(dict.fromkeys([*kept.provider_hits, *term.provider_hits])),
            }
        )
        for k in keys:
            owner.setdefault(k, index)
    return out


_PAREN_QUALIFIER_RE = re.compile(r"\([^)]*\)")


def _names(term: TermCandidate) -> str:
    return " ".join(v for v in (term.canonical_local, term.canonical_en) if v)


def _term_profile(term: TermCandidate) -> str:
    return " ".join(
        s
        for s in (
            term.canonical_en,
            term.canonical_local,
            *term.aliases[:8],
            term.definition_snippet[:400],
        )
        if s
    )


def _is_goal_echo(term: TermCandidate, goal: str) -> bool:
    """Return True when a candidate's canonical label already appears verbatim in the goal."""
    goal_fold = unicodedata.normalize("NFKC", goal).casefold()
    goal_terms = content_terms(goal)
    for label in (term.canonical_local, term.canonical_en):
        if not label:
            continue
        cleaned = " ".join(_PAREN_QUALIFIER_RE.sub(" ", label).split())
        if not cleaned:
            continue
        norm = unicodedata.normalize("NFKC", cleaned).casefold()
        if " " not in norm:
            if norm.isascii():
                if re.search(rf"\b{re.escape(norm)}\b", goal_fold):
                    return True
            elif re.search(r"[가-힣]", norm):
                if re.search(rf"(?<![가-힣]){re.escape(norm)}", goal_fold):
                    return True
            elif len(norm) >= 2 and norm in goal_fold:
                return True
        c_terms = content_terms(cleaned)
        if c_terms and c_terms <= goal_terms:
            return True
    return False


def _is_front_page(url: str) -> bool:
    """A site root or a bare language root such as /ko/ or /en-us/."""
    path = urlsplit(url).path.strip("/")
    return not path or bool(re.fullmatch(r"[a-z]{2}(?:[-_][a-z]{2})?", path, re.IGNORECASE))


def _overlap(text: str, anchors: list[set[str]]) -> float:
    """Require literal corroboration in lexical mode, including in short goals."""
    actual = content_terms(text)
    best = 0.0
    for expected in anchors:
        if not expected:
            continue
        shared = len(expected & actual)
        if shared >= min(2, len(expected)):
            best = max(best, shared / len(expected))
    return best


def _summary(out: ToolEnvelope) -> ToolEnvelope:
    # The caller can page through the full immutable version with inspect_evidence.
    rows = []
    for p in out.results:
        excerpt = p.excerpt[:_SUMMARY_EXCERPT_CHARS]
        links = p.signals.outbound_links
        brief_links = {k: v[:3] for k, v in links.model_dump().items()}
        signals = p.signals.model_copy(
            update={
                "outbound_links": type(links)(**brief_links),
                "quantitative_snippets": p.signals.quantitative_snippets[:3],
            }
        )
        rows.append(
            p.model_copy(
                update={
                    "title": p.title[:200],
                    "excerpt": excerpt,
                    "char_span": (p.char_span[0], p.char_span[0] + len(excerpt)),
                    "signals": signals,
                }
            )
        )
    coverage = out.coverage
    attempts = coverage.attempts
    coverage = coverage.model_copy(
        update={"attempts": sorted(attempts, key=lambda a: a.status == "ok")[:8]}
    )
    signals = out.emergent_signals
    terms = [
        t.model_copy(
            update={"definition_snippet": t.definition_snippet[:160], "aliases": t.aliases[:3]}
        )
        for t in signals.discovered_terms[:5]
    ]
    return out.model_copy(
        update={
            "results": rows,
            "coverage": coverage,
            "next_hops": {**out.next_hops, "provider_attempt_count": len(attempts)},
            "emergent_signals": signals.model_copy(
                update={
                    "discovered_terms": terms,
                    "emergent_phrases": signals.emergent_phrases[:5],
                    "discovered_hubs": signals.discovered_hubs[:3],
                }
            ),
        }
    )


def _expansion(state, evidence, strategy):
    signals = EmergentSignals.model_validate(state["emergent_signals"])
    phrases = list(signals.emergent_phrases)
    terms = []
    for t in signals.discovered_terms:
        if strategy == "bridge_language":
            terms.extend([t.canonical_en, *t.aliases, t.canonical_local])
        else:
            terms.extend([t.canonical_local, t.canonical_en, *t.aliases])
    proposals = (
        [*terms, *phrases]
        if strategy in {"deepen_terms", "bridge_language"}
        else [*phrases, *terms]
    )
    hubs = []
    if strategy == "mine_hubs" or not any(proposals):
        known_hubs = {h["url"] for h in signals.discovered_hubs}
        for p in evidence.get("candidates", []):
            if p["final_url"] in known_hubs:
                links = p["signals"]["outbound_links"]["external_editorial"]
                hubs.extend(SearchHit(url=u, provider="hub_link") for u in links[:12])
    return [q[:1000] for q in proposals if q and q.strip()][:40], hubs


async def _run_ring(
    *,
    store,
    state,
    client,
    providers,
    embedder,
    deadline,
    number,
    new_queries,
    strategy,
    extra_sources,
    tool,
):
    started = time.monotonic()
    latest = store.latest_frontier_evidence(state["frontier_id"]) if number else None
    if number and not latest:
        raise PrismError(ErrorCode.NOT_FOUND, "The previous evidence snapshot is unavailable")
    evidence = latest["payload"] if latest else {}
    ring = _Ring(store, state, client, providers, embedder, deadline, number, evidence)
    extras = []
    if number:
        proposals, extras = _expansion(state, evidence, strategy)
        if not new_queries:
            new_queries = proposals
    initial = [SearchHit.model_validate(h) for h in evidence.get("pending", [])]
    hits = await ring.gather_hits(new_queries or [], extra_sources)
    reserve_time = (
        min(3, ring.time_left() * 0.3) if "ddg_reserve" in providers and ring.records else 0
    )
    pending = await ring.verify([*extras, *hits, *initial], reserve_time=reserve_time)
    pending = await ring.try_reserve(pending, new_queries or [])
    out = await ring.snapshot(tool, pending, started)
    store.prune_if_needed()
    return out


def _registry(client, providers):
    if providers is not None:
        return providers
    from prism_search.providers import build_providers

    return build_providers(client=client)


async def search_frontier(
    goal: str,
    *,
    store: PrismStore,
    embedder: PrismEmbedder | None = None,
    providers: dict[str, SearchProvider] | None = None,
    client: httpx.AsyncClient | None = None,
    temporality: str | None = None,
    authority: str | None = None,
    discovery_mode: str | None = None,
    region: str | None = None,
    langs: list[str] | None = None,
    queries: list[str] | None = None,
    hyde: str | None = None,
    must_be_active: bool = False,
    freshness_days: int | None = None,
    target_yield: int = 8,
    auto_rings: int = 0,
    exclude_domains: list[str] | None = None,
    include_domains: list[str] | None = None,
    time_budget_s: float | None = None,
) -> ToolEnvelope:
    """Start a frontier and optionally widen within one shared time budget."""
    goal = _texts([goal], "goal", 1, 1000)[0]
    _check_int(target_yield, "target_yield", 1, 20)
    _check_int(auto_rings, "auto_rings", 0, 2)
    budget = _check_budget(time_budget_s)
    seed_queries = _texts(queries, "queries", 5, 1000) or [goal]
    if hyde is not None:
        hyde = _texts([hyde], "hyde", 1, 4000)[0]
    langs = _texts(langs, "langs", 8, 20)
    if any(not re.fullmatch(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*", lang) for lang in langs):
        raise _bad("langs must contain language tags")
    if region is not None and (
        not isinstance(region, str) or not re.fullmatch(r"[A-Za-z-]{2,20}", region)
    ):
        raise _bad("Invalid region code")
    pack = detect_region_from_text(goal, region)
    inferred_time = Temporality.EVERGREEN
    if must_be_active or freshness_days is not None:
        inferred_time = Temporality.LIVE_WINDOW
    elif re.search(r"\bv?\d+\.\d+(?:\.\d+)?\b", goal):
        inferred_time = Temporality.VERSIONED
    inferred_mode = (
        DiscoveryMode.FUZZY_VOCAB if goal.endswith(("?", "？")) else DiscoveryMode.KNOWN_VOCAB
    )
    try:
        axes = {
            "region": pack.code,
            "langs": langs or pack.default_langs,
            "temporality": inferred_time
            if temporality in (None, "auto")
            else Temporality(temporality),
            "authority": Authority.BALANCED
            if authority in (None, "auto")
            else Authority(authority),
            "discovery_mode": inferred_mode
            if discovery_mode in (None, "auto")
            else DiscoveryMode(discovery_mode),
        }
    except ValueError as exc:
        raise _bad("Unsupported search axis") from exc
    if not queries and axes["discovery_mode"] == DiscoveryMode.FUZZY_VOCAB:
        tokens = re.findall(r"[^\W_]+", goal)
        words = [word for word in tokens if content_terms(word)]
        if len(words) >= 3:
            compressed = " ".join(words)
            if compressed.casefold() != goal.casefold():
                seed_queries.append(compressed)
                # Isolate a contiguous phrase from the original wording, plus its last content term.
                phrases = [
                    (a, b) for a, b in pairwise(tokens) if content_terms(a) and content_terms(b)
                ]
                if phrases and words[-1] not in phrases[0]:
                    first, second = phrases[0]
                    seed_queries.append(f'"{first} {second}" {words[-1]}')
    elif len(seed_queries) == 1:
        compact = _compress_verbose_query(seed_queries[0])
        if compact and compact.casefold() not in {q.casefold() for q in seed_queries}:
            seed_queries.append(compact)
    rules = {
        "seed_queries": list(seed_queries),
        **_constraints(must_be_active, freshness_days, exclude_domains, include_domains),
        "target_yield": target_yield,
        "hyde": hyde,
    }
    if not queries and rules["include_domains"]:
        base_q = (seed_queries[-1] if len(seed_queries) > 1 else goal)[:200]
        for dom in rules["include_domains"][:2]:
            scoped = f"site:{dom} {base_q}"
            if (
                scoped.casefold() not in {q.casefold() for q in seed_queries}
                and len(seed_queries) < 5
            ):
                seed_queries.append(scoped)
        rules["seed_queries"] = list(seed_queries)
    fid = store.create_frontier(goal=goal, axes=axes, constraints=rules)
    deadline = time.monotonic() + budget
    embedder = (embedder or PrismEmbedder()).for_search()
    providers = _registry(client, providers)
    out = None
    for number in range(1 + auto_rings):
        state = store.get_frontier(fid)
        if out is not None:
            signals = out.emergent_signals
            if (
                out.saturation_diagnosis.status == "satisfied"
                or time.monotonic() >= deadline
                or not (
                    signals.discovered_terms
                    or signals.emergent_phrases
                    or signals.discovered_hubs
                    or out.next_hops["pending_urls"]
                )
            ):
                break
        out = await _run_ring(
            store=store,
            state=state,
            client=client,
            providers=providers,
            embedder=embedder,
            deadline=deadline,
            number=number,
            new_queries=seed_queries if number == 0 else None,
            strategy="widen_adjacent",
            extra_sources=[],
            tool="search_frontier",
        )
        if number and out.next_hops["skipped_queries"] and not out.next_hops["pending_urls"]:
            break
    return out


async def expand_frontier(
    frontier_id: str,
    *,
    store: PrismStore,
    embedder: PrismEmbedder | None = None,
    providers: dict[str, SearchProvider] | None = None,
    client: httpx.AsyncClient | None = None,
    next_queries: list[str] | None = None,
    strategy: str = "widen_adjacent",
    extra_sources: list[str] | None = None,
    relax_constraints: dict[str, Any] | None = None,
    time_budget_s: float | None = None,
) -> ToolEnvelope:
    """Extend the retained frontier. Previous snapshots stay addressable by evidence ID."""
    if strategy not in _STRATEGIES:
        raise _bad("Unknown expansion strategy")
    budget = _check_budget(time_budget_s)
    next_queries = _texts(next_queries, "next_queries", 5, 1000)
    extra_sources = _texts(extra_sources, "extra_sources", 12, 40)
    with store.expansion_lease(frontier_id):
        state = store.get_frontier(frontier_id)
        if state is None:
            raise PrismError(ErrorCode.NOT_FOUND, "Frontier not found", hint=HANDLE_HINT)
        if state["current_ring"] >= MAX_RING:
            raise _bad(f"Frontier reached ring limit {MAX_RING}")
        if relax_constraints is not None:
            if not isinstance(relax_constraints, dict) or relax_constraints.keys() - {
                "must_be_active",
                "freshness_days",
                "exclude_domains",
            }:
                raise _bad("Unknown constraint to relax")
            old = state["constraints"]
            rules = _constraints(
                relax_constraints.get("must_be_active", old["must_be_active"]),
                relax_constraints.get("freshness_days", old["freshness_days"]),
                relax_constraints.get("exclude_domains", old["exclude_domains"]),
                old.get("include_domains", []),
            )
            if (
                (not old["must_be_active"] and rules["must_be_active"])
                or (
                    rules["freshness_days"] is not None
                    and (
                        old["freshness_days"] is None
                        or rules["freshness_days"] < old["freshness_days"]
                    )
                )
                or set(rules["exclude_domains"]) - set(old["exclude_domains"])
            ):
                raise _bad("relax_constraints can only loosen existing constraints")
            state["constraints"].update(rules)
        if next_queries:
            seeds = state["constraints"].get("seed_queries", [])
            state["constraints"]["seed_queries"] = list(dict.fromkeys([*seeds, *next_queries]))[:30]
        providers = _registry(client, providers)
        if set(extra_sources) - providers.keys():
            raise _bad("Unknown extra provider")
        return await _run_ring(
            store=store,
            state=state,
            client=client,
            providers=providers,
            embedder=(embedder or PrismEmbedder()).for_search(),
            deadline=time.monotonic() + budget,
            number=state["current_ring"] + 1,
            new_queries=next_queries,
            strategy=strategy,
            extra_sources=extra_sources,
            tool="expand_frontier",
        )
