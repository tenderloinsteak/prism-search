"""Parallel bulk URL verification, 2-hop hub expansion, and live API fact enrichment."""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import hashlib
import json
import os
import re
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

import httpx
from courlan import extract_domain

from prism_search import CLIENT_USER_AGENT
from prism_search.contracts import (
    Authority,
    CoverageLedger,
    DocumentSignals,
    EmergentSignals,
    ErrorCode,
    FetchedDocument,
    PassageChunk,
    PrismError,
    SaturationDiagnosis,
    ScoredPassage,
    SearchHit,
    SourceClass,
    TemporalFacts,
    Temporality,
    TemporalStatus,
    ToolEnvelope,
)
from prism_search.embedder import PrismEmbedder
from prism_search.pipelines.frontier import (
    _canonical_url,
    _check_int,
    _domain_list,
    _excluded,
    _included,
    _run_cpu,
    _texts,
    retrieve_document,
    score_document,
)
from prism_search.providers._endpoint import get_bounded
from prism_search.providers.registry import code_terms, crates_release_date, trace_first_version
from prism_search.regions import RegionPack, detect_region_from_text, load_region_pack
from prism_search.security import scrub_url_credentials
from prism_search.signals import _GITHUB_NON_REPO_FIRST_SEGMENTS, content_terms
from prism_search.store import TTL_BY_TEMPORALITY, PrismStore
from prism_search.temporal import classify_temporal_status

MAX_VERIFY_URLS = 50
MAX_VERIFY_CONCURRENCY = 12
MAX_PER_HOST_CONCURRENCY = 2
MAX_PER_CHILD_HOST = 3
_API_TIMEOUT_S = 4.0

_PRIORITY_CLASSES = {
    SourceClass.OFFICIAL_OR_GOV,
    SourceClass.CODE_FORGE,
    SourceClass.DOCS_OR_WIKI,
}


@dataclass
class _FetchedItem:
    input_url: str
    doc: FetchedDocument
    hop: int
    order: int
    parent_idx: int
    discovered_from: str | None = None
    cached: bool = False


def _err_code(exc: PrismError) -> str:
    return exc.code.value if isinstance(exc.code, ErrorCode) else str(exc.code)


def _check_verify_budget(value: float | int | None) -> float:
    if value is None:
        return 12.0
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not (2.0 <= float(value) <= 45.0)
    ):
        raise PrismError(ErrorCode.BAD_INPUT, "time_budget_s must be a number from 2.0 to 45.0")
    return float(value)


def _detect_enrich_target(url: str) -> tuple[str, tuple[str, ...]] | None:
    """Identify an authoritative public JSON API target from a webpage URL."""
    try:
        parts = urlsplit(url or "")
    except ValueError:
        return None
    host = (parts.hostname or "").lower().removeprefix("www.")
    segs = [s for s in parts.path.split("/") if s]
    if not segs:
        return None
    # The API endpoints below describe a repository or package as a whole. A
    # release, issue, or version-specific page needs evidence about that page.
    if host == "github.com" and len(segs) == 2:
        owner, repo = segs[0], segs[1].removesuffix(".git")
        if owner.lower() in _GITHUB_NON_REPO_FIRST_SEGMENTS or not repo:
            return None
        return ("github", (f"{owner}/{repo}",))
    if host == "pypi.org" and 2 <= len(segs) <= 3 and segs[0] == "project":
        return ("pypi", ("/".join(segs[1:]),))
    if host == "npmjs.com" and len(segs) >= 2 and segs[0] == "package":
        if segs[1].startswith("@") and len(segs) == 3:
            return ("npm", (f"{segs[1]}/{segs[2]}",))
        if not segs[1].startswith("@") and len(segs) == 2:
            return ("npm", (segs[1],))
    if host == "crates.io" and len(segs) == 2 and segs[0] == "crates":
        return ("crates", (segs[1],))
    if host == "docs.rs" and len(segs) == 3 and segs[0] == "crate" and segs[2] == "latest":
        return ("crates", (segs[1],))
    if (
        host == "rubygems.org"
        and len(segs) >= 2
        and segs[0] == "gems"
        and segs[2:] in ([], ["versions"])
    ):
        return ("rubygems", (segs[1],))
    return None


def _parse_github_facts(data: dict[str, Any]) -> dict[str, str | int | bool]:
    facts: dict[str, str | int | bool] = {}
    if isinstance(data.get("stargazers_count"), int):
        facts["stars"] = data["stargazers_count"]
    if isinstance(data.get("pushed_at"), str) and data["pushed_at"]:
        facts["last_push"] = data["pushed_at"][:10]
    lic = data.get("license")
    if isinstance(lic, dict) and lic.get("spdx_id") and lic["spdx_id"] != "NOASSERTION":
        facts["license"] = str(lic["spdx_id"])
    if data.get("archived") is True:
        facts["archived"] = True
    if isinstance(data.get("language"), str) and data["language"]:
        facts["language"] = data["language"]
    if isinstance(data.get("open_issues_count"), int):
        facts["open_issues"] = data["open_issues_count"]
    return facts


_PYPI_INFO_PREFIX_BYTES = 512 * 1024


def _pypi_released_at(data: dict[str, Any]) -> str | None:
    for row in data.get("urls") or []:
        if isinstance(row, dict) and row.get("upload_time_iso_8601"):
            return str(row["upload_time_iso_8601"])[:10]
    return None


async def _pypi_info_prefix(
    client: httpx.AsyncClient, endpoint: str, headers: dict[str, str]
) -> dict[str, Any] | None:
    """Parse the leading "info" object of a PyPI project JSON from its first bytes."""
    data = bytearray()
    async with client.stream("GET", endpoint, headers=headers, follow_redirects=False) as resp:
        if resp.status_code != 200:
            return None
        async for chunk in resp.aiter_bytes():
            data.extend(chunk)
            if len(data) >= _PYPI_INFO_PREFIX_BYTES:
                break
    text = data[:_PYPI_INFO_PREFIX_BYTES].decode("utf-8", errors="ignore")
    match = re.match(r'\s*\{\s*"info"\s*:\s*', text)
    if match is None:
        return None
    try:
        info, _ = json.JSONDecoder().raw_decode(text, match.end())
    except ValueError:
        return None
    return info if isinstance(info, dict) else None


async def _pypi_facts_from_large_project(
    client: httpx.AsyncClient, ident: str, headers: dict[str, str]
) -> dict[str, str | int | bool]:
    """Latest version from the project JSON prefix; upload date from the release JSON."""
    info = await _pypi_info_prefix(client, f"https://pypi.org/pypi/{quote(ident)}/json", headers)
    if not info or not info.get("version"):
        return {}
    version = str(info["version"])
    facts: dict[str, str | int | bool] = {
        "registry": "PyPI",
        "package": str(info.get("name") or ident),
        "latest_version": version,
    }
    release = await get_bounded(
        client,
        f"https://pypi.org/pypi/{quote(ident)}/{quote(version)}/json",
        params={},
        headers=headers,
    )
    if release.status_code == 200:
        with contextlib.suppress(ValueError):
            data = release.json()
            if isinstance(data, dict) and (released_at := _pypi_released_at(data)):
                facts["released_at"] = released_at
    return facts


async def _fetch_target_facts(
    client: httpx.AsyncClient,
    kind: str,
    ident: str,
    *,
    github_blocked: list[bool],
) -> dict[str, str | int | bool]:
    if kind == "github":
        if github_blocked[0]:
            return {}
        headers = {"User-Agent": CLIENT_USER_AGENT, "Accept": "application/vnd.github+json"}
        if token := os.environ.get("GH_TOKEN"):
            headers["Authorization"] = f"Bearer {token}"
        resp = await get_bounded(
            client, f"https://api.github.com/repos/{ident}", params={}, headers=headers
        )
        if resp.status_code in (403, 429) or resp.headers.get("x-ratelimit-remaining") == "0":
            github_blocked[0] = True
        if resp.status_code != 200:
            return {}
        try:
            data = resp.json()
        except ValueError:
            return {}
        if not isinstance(data, dict) or data.get("private") is not False:
            return {}
        return _parse_github_facts(data)

    headers = {"User-Agent": CLIENT_USER_AGENT, "Accept": "application/json"}
    endpoint = {
        "pypi": f"https://pypi.org/pypi/{quote(ident)}/json",
        "npm": f"https://registry.npmjs.org/{quote(ident, safe='@')}/latest",
        "crates": f"https://crates.io/api/v1/crates/{quote(ident)}",
        "rubygems": f"https://rubygems.org/api/v1/gems/{quote(ident)}.json",
    }[kind]
    try:
        resp = await get_bounded(client, endpoint, params={}, headers=headers)
    except PrismError as exc:
        # get_bounded raises UPSTREAM_BROKEN only for a body over the byte cap. A PyPI
        # project with many releases exceeds it; its leading "info" object still fits.
        if kind == "pypi" and "/" not in ident and exc.code == ErrorCode.UPSTREAM_BROKEN:
            return await _pypi_facts_from_large_project(client, ident, headers)
        raise
    if resp.status_code != 200:
        return {}
    try:
        data = resp.json()
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    if kind == "pypi":
        info = data.get("info")
        if not isinstance(info, dict) or not info.get("version"):
            return {}
        name, _, pin = ident.partition("/")
        version = str(info["version"])
        if pin and pin != version:
            return {}
        facts: dict[str, str | int | bool] = {
            "registry": "PyPI",
            "package": str(info.get("name") or name),
            "release_version" if pin else "latest_version": version,
        }
        if released_at := _pypi_released_at(data):
            facts["released_at"] = released_at
        return facts
    if kind == "npm":
        if not data.get("version"):
            return {}
        facts = {
            "registry": "npm",
            "package": str(data.get("name") or ident),
            "latest_version": str(data["version"]),
        }
        if isinstance(data.get("license"), str) and data["license"]:
            facts["license"] = data["license"]
        return facts
    if kind == "crates":
        crate = data.get("crate")
        if not isinstance(crate, dict) or not crate.get("max_stable_version"):
            return {}
        version = str(crate["max_stable_version"])
        facts = {
            "registry": "crates.io",
            "package": str(crate.get("name") or ident),
            "latest_version": version,
        }
        if released_at := crates_release_date(data, version):
            facts["released_at"] = released_at
        return facts
    if not data.get("version"):
        return {}
    facts = {
        "registry": "RubyGems",
        "package": str(data.get("name") or ident),
        "latest_version": str(data["version"]),
    }
    if isinstance(data.get("version_created_at"), str) and data["version_created_at"]:
        facts["released_at"] = data["version_created_at"][:10]
    return facts


async def enrich_url_facts(
    docs: list[FetchedDocument],
    *,
    extra_urls: list[str] | None = None,
    client: httpx.AsyncClient | None = None,
    timeout_s: float = _API_TIMEOUT_S,
) -> dict[str, dict[str, str | int | bool]]:
    """Fetch deterministic zero-key registry/repository metadata for fetched or blocked URLs."""
    targets: dict[tuple[str, str], list[str]] = defaultdict(list)
    for doc in docs:
        target = _detect_enrich_target(doc.final_url)
        if target:
            targets[(target[0], target[1][0])].append(doc.final_url)
    for raw_url in extra_urls or ():
        target = _detect_enrich_target(raw_url)
        if target:
            targets[(target[0], target[1][0])].append(raw_url)
    if not targets:
        return {}

    github_blocked = [False]
    owns_client = client is None
    http = client or httpx.AsyncClient(timeout=timeout_s, trust_env=False)
    facts_by_url: dict[str, dict[str, str | int | bool]] = {}
    try:

        async def run_one(kind: str, ident: str) -> tuple[tuple[str, str], dict]:
            try:
                async with asyncio.timeout(timeout_s):
                    facts = await _fetch_target_facts(
                        http, kind, ident, github_blocked=github_blocked
                    )
                    return (kind, ident), facts
            except (TimeoutError, PrismError, httpx.HTTPError, ValueError):
                return (kind, ident), {}

        # Run GitHub lookups sequentially if unauthenticated or bounded with small gather.
        pairs = await asyncio.gather(*(run_one(kind, ident) for kind, ident in targets))
        for key, facts in pairs:
            if facts:
                for url in targets[key]:
                    facts_by_url[url] = dict(facts)
    finally:
        if owns_client:
            await http.aclose()
    return facts_by_url


def _is_hub_doc(doc: FetchedDocument) -> bool:
    if doc.signals.is_hub:
        return True
    links = doc.signals.outbound_links
    distinct = {
        *links.forms_and_apply,
        *links.repositories,
        *links.papers_and_docs,
        *links.external_editorial,
    }
    return len(distinct) >= 4


def _goal_text_overlap(text: str, goal_tokens: set[str]) -> float:
    if not goal_tokens or not text:
        return 0.0
    tokens = content_terms(text)
    if not tokens:
        return 0.0
    return len(goal_tokens & tokens) / len(goal_tokens)


_BOILERPLATE_PATH_SUBSTRINGS = (
    "/site-policy/",
    "/privacy",
    "/terms-of-service",
    "/terms-and-conditions",
    "/cookie-policy",
    "/cookies",
    "/legal/",
    "/login",
    "/signin",
    "/signup",
    "/logout",
    "/careers",
)
_GITHUB_CHROME_SUBPATHS = frozenset(
    {
        "issues",
        "pulls",
        "actions",
        "security",
        "stargazers",
        "forks",
        "watchers",
        "graphs",
        "network",
        "projects",
        "pulse",
        "commits",
        "branches",
        "tags",
        "discussions",
        "contributors",
        "compare",
        "packages",
        "wiki",
        "insights",
        "activity",
        "tree",
        "blob",
    }
)
_GITHUB_BLOB_DOC_KEYWORDS = (
    "changelog",
    "changes",
    "release",
    "history",
    "migration",
    "whatsnew",
    "news",
    "readme",
)
_GITHUB_GLOBAL_CHROME_SUBPATHS = frozenset(
    {"pull", "pulls", "issues", "commit", "commits", "compare", "actions"}
)
_GITHUB_CHROME_GOAL_TRIGGERS: dict[str, tuple[str, ...]] = {
    "issues": ("issue", "issues", "bug", "bugs"),
    "pull": ("pr", "prs", "pull request", "pull requests", "pull"),
    "pulls": ("pr", "prs", "pull request", "pull requests", "pulls"),
    "actions": ("action", "actions", "workflow", "ci"),
    "security": ("security", "advisory", "cve", "vulnerability"),
    "discussions": ("discussion", "discussions", "forum"),
    "commit": ("commit", "commits"),
    "commits": ("commit", "commits"),
    "wiki": ("wiki",),
    "packages": ("package", "packages"),
}


_REDIRECT_WRAPPER_HOSTS = frozenset(
    {
        "vertexaisearch.cloud.google.com",
        "news.google.com",
        "bing.com",
        "www.bing.com",
        "t.co",
        "bit.ly",
        "tinyurl.com",
        "goo.gl",
    }
)


def _host_key(url: str) -> str:
    return extract_domain(url) or (urlsplit(url).hostname or "").lower().removeprefix("www.")


def _detect_redirects(hop0_items: list[_FetchedItem]) -> list[dict[str, str]]:
    redirects: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for item in hop0_items:
        in_host = (urlsplit(item.input_url).hostname or "").lower()
        if in_host in _REDIRECT_WRAPPER_HOSTS:
            continue
        from_dom = _host_key(item.input_url)
        to_dom = _host_key(item.doc.final_url)
        if not from_dom or not to_dom or from_dom == to_dom:
            continue
        key = (item.input_url, item.doc.final_url)
        if key in seen:
            continue
        seen.add(key)
        redirects.append(
            {
                "from_url": item.input_url,
                "to_url": item.doc.final_url,
                "from_domain": from_dom,
                "to_domain": to_dom,
            }
        )
    return redirects


def _seen_key(canon: str) -> str:
    parts = urlsplit(canon)
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((parts.scheme, parts.netloc, path, parts.query, ""))


def _is_boilerplate_child(canon: str, parent_url: str, goal: str | None) -> bool:
    """Filter out universal legal/auth paths, GNews wrappers, and GitHub nav subpaths."""
    parts = urlsplit(canon)
    host = (parts.hostname or "").lower().removeprefix("www.")
    path_low = (parts.path or "/").lower()
    if host == "news.google.com" and path_low.startswith("/rss/articles/"):
        return True
    if any(sub in path_low for sub in _BOILERPLATE_PATH_SUBSTRINGS):
        return True
    parent_parts = urlsplit(parent_url)
    parent_host = (parent_parts.hostname or "").lower().removeprefix("www.")
    parent_segs = [s for s in parent_parts.path.split("/") if s]
    if len(parent_segs) >= 2 and host != parent_host and host.endswith("." + parent_host):
        prefix = host[: -len(parent_host) - 1]
        if prefix in {"blog", "help", "support"}:
            return True
    segs = [s for s in parts.path.split("/") if s]
    if host == "github.com" and len(segs) >= 3:
        sub = segs[2].lower()
        goal_low = (goal or "").lower()
        if sub in _GITHUB_GLOBAL_CHROME_SUBPATHS:
            triggers = _GITHUB_CHROME_GOAL_TRIGGERS.get(sub, (sub,))
            if not any(re.search(rf"\b{re.escape(tok)}\b", goal_low) for tok in triggers):
                return True
    if (
        host == parent_host == "github.com"
        and len(parent_segs) >= 2
        and len(segs) >= 3
        and segs[0].lower() == parent_segs[0].lower()
        and segs[1].lower().removesuffix(".git") == parent_segs[1].lower().removesuffix(".git")
    ):
        sub = segs[2].lower()
        if sub in _GITHUB_CHROME_SUBPATHS:
            goal_low = (goal or "").lower()
            if sub == "blob":
                filename = segs[-1].lower()
                if filename and filename in goal_low:
                    return False
                if not filename.startswith("."):
                    if any(kw in filename for kw in _GITHUB_BLOB_DOC_KEYWORDS):
                        return False
                    stem, dot, ext = filename.partition(".")
                    if (not dot or ext in {"md", "rst", "txt", "adoc"}) and (
                        content_terms(stem) & content_terms(goal or "")
                    ):
                        return False
            triggers = _GITHUB_CHROME_GOAL_TRIGGERS.get(sub, (sub,))
            if not any(re.search(rf"\b{re.escape(tok)}\b", goal_low) for tok in triggers):
                return True
    return False


def _browser_priority(url: str, hop: int, goal_tokens: set[str], anchor: str = "") -> str:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().removeprefix("www.")
    if host == "news.google.com" and parts.path.startswith("/rss/articles/"):
        return "low"
    if hop == 0:
        return "high"
    if _goal_text_overlap(anchor, goal_tokens) > 0.0:
        return "high"
    if _goal_text_overlap(f"{anchor} {parts.hostname or ''} {parts.path}", goal_tokens) >= 0.25:
        return "high"
    return "low"


def _select_hub_children(
    items: list[_FetchedItem],
    *,
    region: RegionPack,
    seen_urls: set[str],
    include_domains: list[str],
    exclude_domains: list[str],
    goal: str | None,
    max_children: int,
    temporality: Temporality = Temporality.EVERGREEN,
) -> list[tuple[str, int, str, str]]:
    """Select goal-relevant child URLs from Hop-0 hubs as (url, parent_idx, parent_url, anchor)."""
    if max_children <= 0:
        return []
    goal_tokens = content_terms(goal or "")
    candidates: dict[str, tuple[float, int, int, int, str, str]] = {}
    seq = 0
    for item in items:
        if not _is_hub_doc(item.doc):
            continue
        parent_url = item.doc.final_url
        parent_host = (urlsplit(parent_url).hostname or "").lower().rstrip(".")
        links = item.doc.signals.outbound_links
        anchors = item.doc.signals.link_anchors
        weighted_groups = (
            (links.forms_and_apply, 3),
            (links.repositories, 3),
            (links.papers_and_docs, 2),
            (links.external_editorial, 1),
        )
        for group, weight in weighted_groups:
            allow_structural = (
                group is links.forms_and_apply and temporality == Temporality.LIVE_WINDOW
            ) or (group is links.repositories and temporality == Temporality.VERSIONED)
            for raw in group:
                try:
                    canon = _canonical_url(raw, region)
                except (PrismError, ValueError):
                    continue
                if (
                    _seen_key(canon) in seen_urls
                    or _excluded(canon, exclude_domains)
                    or not _included(canon, include_domains)
                ):
                    continue
                child_parts = urlsplit(canon)
                child_host = (child_parts.hostname or "").lower().rstrip(".")
                if child_parts.path.lower().endswith(
                    (
                        ".whl",
                        ".tar.gz",
                        ".tgz",
                        ".zip",
                        ".gz",
                        ".bz2",
                        ".xz",
                        ".7z",
                        ".rar",
                        ".exe",
                        ".dmg",
                        ".pkg",
                        ".msi",
                        ".deb",
                        ".rpm",
                        ".png",
                        ".jpg",
                        ".jpeg",
                        ".gif",
                        ".svg",
                        ".webp",
                        ".ico",
                        ".woff",
                        ".woff2",
                    )
                ):
                    continue
                if (
                    child_host == parent_host
                    and child_parts.path in {"", "/"}
                    and not child_parts.query
                ):
                    continue
                if _is_boilerplate_child(canon, parent_url, goal):
                    continue
                anchor = anchors.get(canon, "")
                anchor_path_overlap = _goal_text_overlap(
                    f"{anchor} {child_parts.path}", goal_tokens
                )
                if anchor_path_overlap > 0.0 or not goal_tokens:
                    overlap = _goal_text_overlap(
                        f"{anchor} {child_parts.hostname or ''} {child_parts.path}",
                        goal_tokens,
                    )
                else:
                    host_tokens = content_terms(child_parts.hostname or "") & goal_tokens
                    if content_terms(anchor):
                        # When an explicit anchor fails to match the goal, ignore short
                        # 2-3 char token collisions inside unrelated hostnames (e.g. art/ev).
                        host_tokens = {tok for tok in host_tokens if len(tok) >= 4}
                    overlap = len(host_tokens) / len(goal_tokens)
                if goal_tokens and overlap <= 0.0 and not allow_structural:
                    continue
                rank_key = (overlap, weight, -seq)
                prev = candidates.get(canon)
                if prev is None or rank_key > prev[:3]:
                    candidates[canon] = (
                        overlap,
                        weight,
                        -seq,
                        item.parent_idx,
                        parent_url,
                        anchor,
                    )
                seq += 1

    ordered = sorted(candidates.items(), key=lambda kv: kv[1][:3], reverse=True)
    selected: list[tuple[str, int, str, str]] = []
    per_host: Counter[str] = Counter()
    for canon, (_, _, _, parent_idx, parent_url, anchor) in ordered:
        host = (urlsplit(canon).hostname or "").lower().rstrip(".")
        if per_host[host] >= MAX_PER_CHILD_HOST:
            continue
        per_host[host] += 1
        selected.append((canon, parent_idx, parent_url, anchor))
        if len(selected) >= max_children:
            break
    return selected


def _passage_without_goal(doc: FetchedDocument, provider: str) -> ScoredPassage | None:
    if not doc.chunks:
        return None
    chunk = doc.chunks[0]
    start = doc.content_text.find(chunk.text, chunk.char_start, chunk.char_end)
    if start < 0:
        start = chunk.char_start
    excerpt = doc.content_text[start : min(start + 600, chunk.char_end)]
    if not excerpt.strip():
        return None
    return ScoredPassage(
        rank=1,
        url=doc.url,
        final_url=doc.final_url,
        title=doc.title,
        provider=provider,
        source_class=doc.signals.source_class,
        fetched_at=doc.fetched_at,
        content_sha256=doc.content_sha256,
        char_span=(start, start + len(excerpt)),
        excerpt=excerpt,
        temporal=doc.temporal.model_copy(),
        signals=doc.signals,
        derived_scores={"cosine": 1.0, "authority_bonus": 0.0, "score": 1.0},
    )


async def verify_urls(
    urls: list[str],
    *,
    store: PrismStore,
    embedder: PrismEmbedder | None = None,
    goal: str | None = None,
    region: str | None = None,
    temporality: str | Temporality = Temporality.EVERGREEN,
    must_be_active: bool = False,
    freshness_days: int | None = None,
    expand_hubs: bool = True,
    max_hub_children: int = 12,
    enrich_facts: bool = True,
    include_domains: list[str] | None = None,
    exclude_domains: list[str] | None = None,
    render: str | None = None,
    time_budget_s: float = 12.0,
    client: httpx.AsyncClient | None = None,
) -> ToolEnvelope:
    """Fetch, verify, 2-hop expand, and enrich a batch of candidate URLs in parallel."""
    started = time.monotonic()
    if not isinstance(urls, list) or not urls or len(urls) > MAX_VERIFY_URLS:
        raise PrismError(
            ErrorCode.BAD_INPUT,
            f"urls must be a non-empty array of at most {MAX_VERIFY_URLS} URLs",
        )
    if any(not isinstance(u, str) or not u.strip() or len(u) > 4096 for u in urls):
        raise PrismError(ErrorCode.BAD_INPUT, "urls contains an empty, invalid, or oversized URL")
    if goal is not None:
        goal = _texts([goal], "goal", 1, 1000)[0]
    if region is not None and (
        not isinstance(region, str) or not re.fullmatch(r"[A-Za-z-]{2,20}", region)
    ):
        raise PrismError(ErrorCode.BAD_INPUT, "Invalid region code")
    try:
        temp_enum = (
            temporality if isinstance(temporality, Temporality) else Temporality(temporality)
        )
    except ValueError as exc:
        raise PrismError(ErrorCode.BAD_INPUT, "Unsupported temporality value") from exc
    for flag_name, flag_val in (
        ("must_be_active", must_be_active),
        ("expand_hubs", expand_hubs),
        ("enrich_facts", enrich_facts),
    ):
        if type(flag_val) is not bool:
            raise PrismError(ErrorCode.BAD_INPUT, f"{flag_name} must be boolean")
    if freshness_days is not None:
        _check_int(freshness_days, "freshness_days", 1, 3650)
    _check_int(max_hub_children, "max_hub_children", 0, 30)
    raw_render = (
        os.environ.get("PRISM_RENDER", "off").strip().lower()
        if render is None
        else (render.strip().lower() if isinstance(render, str) else "")
    )
    render_mode = raw_render or "off"
    if render_mode not in {"off", "auto", "always"}:
        raise PrismError(ErrorCode.BAD_INPUT, "render must be one of: off, auto, always")
    budget = _check_verify_budget(time_budget_s)
    in_domains = _domain_list(include_domains, "include_domains")
    ex_domains = _domain_list(exclude_domains, "exclude_domains")

    pack = detect_region_from_text(goal, region) if goal else load_region_pack(region or "global")
    deadline = started + budget
    embedder_inst = (embedder or PrismEmbedder()).for_search()
    coverage = CoverageLedger(scoring_mode=embedder_inst.scoring_mode)
    needs_browser: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    candidates: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    hop0_jobs: list[tuple[str, int, int, str | None]] = []

    for raw in urls:
        cleaned_raw = scrub_url_credentials(raw.strip())
        try:
            canon = _canonical_url(raw.strip(), pack)
        except (PrismError, ValueError) as exc:
            failed.append(
                {
                    "url": cleaned_raw or "<invalid URL>",
                    "hop": 0,
                    "code": _err_code(exc)
                    if isinstance(exc, PrismError)
                    else ErrorCode.BAD_INPUT.value,
                    "detail": exc.message if isinstance(exc, PrismError) else "Malformed URL.",
                }
            )
            continue
        if _excluded(canon, ex_domains) or not _included(canon, in_domains):
            failed.append(
                {
                    "url": canon,
                    "hop": 0,
                    "code": "EXCLUDED_DOMAIN",
                    "detail": "Filtered by domain rules",
                }
            )
            continue
        if _seen_key(canon) in seen_urls:
            continue
        seen_urls.add(_seen_key(canon))
        idx = len(hop0_jobs)
        hop0_jobs.append((canon, 0, idx, None))

    goal_tokens = content_terms(goal or "")
    anchor_by_url: dict[str, str] = {}
    global_sem = asyncio.Semaphore(MAX_VERIFY_CONCURRENCY)
    host_sems: dict[str, asyncio.Semaphore] = defaultdict(
        lambda: asyncio.Semaphore(MAX_PER_HOST_CONCURRENCY)
    )

    async def fetch_batch(jobs: list[tuple[str, int, int, str | None]]) -> list[_FetchedItem]:
        if not jobs:
            return []
        fetched_items: list[_FetchedItem] = []

        async def run_one(order: int, url: str, hop: int, parent_idx: int, parent_url: str | None):
            left = deadline - time.monotonic()
            if left <= 0.05:
                failed.append(
                    {
                        "url": url,
                        "hop": hop,
                        **({"discovered_from": parent_url} if parent_url else {}),
                        "code": ErrorCode.TIMEOUT.value,
                        "detail": "Time budget exhausted before fetch",
                    }
                )
                return
            host = (urlsplit(url).hostname or "").lower()
            try:
                async with asyncio.timeout(left), global_sem, host_sems[host]:
                    inner_left = deadline - time.monotonic()
                    if inner_left <= 0.05:
                        raise TimeoutError("Time budget exhausted")
                    async with asyncio.timeout(inner_left):
                        use_browser_always = (
                            render_mode == "always"
                            and hop == 0
                            and not urlsplit(url).path.lower().endswith(".pdf")
                        )
                        if use_browser_always:
                            from prism_search.browser import render_safe_document

                            doc = await render_safe_document(
                                url,
                                region=pack,
                                timeout_s=inner_left,
                                freshness_days=freshness_days,
                            )
                            store.save_document(doc, ttl_seconds=TTL_BY_TEMPORALITY[temp_enum])
                            cached = False
                            coverage.pages_browser_rendered += 1
                        else:
                            doc, cached = await retrieve_document(
                                SearchHit(
                                    url=url,
                                    provider="verify_input" if hop == 0 else "verify_hub",
                                ),
                                store=store,
                                region=pack,
                                client=client,
                                temporality=temp_enum,
                                freshness_days=freshness_days,
                            )
                coverage.cache_hits += int(cached)
                coverage.pages_fetched += int(not cached)
                canon_final = _canonical_url(doc.final_url, pack)
                seen_urls.add(_seen_key(canon_final))
                if _excluded(doc.final_url, ex_domains) or not _included(doc.final_url, in_domains):
                    failed.append(
                        {
                            "url": url,
                            "hop": hop,
                            **({"discovered_from": parent_url} if parent_url else {}),
                            "code": "EXCLUDED_DOMAIN",
                            "detail": "Redirected to excluded domain",
                        }
                    )
                    return
                if (
                    hop == 1
                    and parent_url
                    and _is_boilerplate_child(doc.final_url, parent_url, goal)
                ):
                    return
                if not doc.chunks:
                    if doc.raw_html_bytes >= 2048:
                        empty_url = doc.final_url or url
                        coverage.pages_js_required += 1
                        needs_browser.append(
                            {
                                "url": empty_url,
                                "hop": hop,
                                **({"discovered_from": parent_url} if parent_url else {}),
                                "code": ErrorCode.JS_REQUIRED.value,
                                "priority": _browser_priority(
                                    empty_url, hop, goal_tokens, anchor_by_url.get(url, "")
                                ),
                                "hint": (
                                    "The page returned markup with no readable text (likely a JS SPA). "
                                    "Open this URL with an available browser tool if the answer depends on it."
                                ),
                            }
                        )
                    else:
                        failed.append(
                            {
                                "url": url,
                                "hop": hop,
                                **({"discovered_from": parent_url} if parent_url else {}),
                                "code": "EMPTY_DOCUMENT",
                                "detail": "No readable text extracted",
                            }
                        )
                    return
                candidates.append(
                    {
                        "url": doc.url,
                        "final_url": doc.final_url,
                        "content_sha256": doc.content_sha256,
                    }
                )
                fetched_items.append(
                    _FetchedItem(
                        input_url=url,
                        doc=doc,
                        hop=hop,
                        order=order,
                        parent_idx=parent_idx,
                        discovered_from=parent_url,
                        cached=cached,
                    )
                )
            except PrismError as exc:
                code = _err_code(exc)
                reported_url = exc.final_url or url
                if exc.final_url:
                    with contextlib.suppress(PrismError, ValueError):
                        seen_urls.add(_seen_key(_canonical_url(exc.final_url, pack)))
                entry: dict[str, Any] = {"url": reported_url, "hop": hop, "code": code}
                if parent_url:
                    entry["discovered_from"] = parent_url
                if _excluded(reported_url, ex_domains) or not _included(reported_url, in_domains):
                    entry.update(code="EXCLUDED_DOMAIN", detail="Redirected to excluded domain")
                    failed.append(entry)
                    return
                if exc.code in {ErrorCode.JS_REQUIRED, ErrorCode.LOGIN_WALL}:
                    coverage.pages_js_required += int(exc.code == ErrorCode.JS_REQUIRED)
                    coverage.pages_rejected_wall += int(exc.code == ErrorCode.LOGIN_WALL)
                    entry["priority"] = _browser_priority(
                        reported_url, hop, goal_tokens, anchor_by_url.get(url, "")
                    )
                    entry["hint"] = (
                        exc.hint
                        or "Open this URL with an available browser tool if the answer depends on it."
                    )
                    needs_browser.append(entry)
                else:
                    entry["detail"] = exc.message[:200]
                    failed.append(entry)
            except (TimeoutError, ValueError, UnicodeError) as exc:
                code = (
                    ErrorCode.TIMEOUT.value
                    if isinstance(exc, TimeoutError)
                    else ErrorCode.UPSTREAM_BROKEN.value
                )
                entry = {"url": url, "hop": hop, "code": code, "detail": str(exc)[:200]}
                if parent_url:
                    entry["discovered_from"] = parent_url
                failed.append(entry)

        await asyncio.gather(
            *(run_one(i, url, hop, pidx, purl) for i, (url, hop, pidx, purl) in enumerate(jobs))
        )
        return sorted(fetched_items, key=lambda item: item.order)

    hop0_items = await fetch_batch(hop0_jobs)

    # Reserve at least 1.5s if we want to sweep 2-hop hub children.
    hop1_items: list[_FetchedItem] = []
    hubs_expanded: list[dict[str, Any]] = []
    if expand_hubs and max_hub_children > 0 and hop0_items and (deadline - time.monotonic()) > 1.5:
        selected_children = _select_hub_children(
            hop0_items,
            region=pack,
            seen_urls=seen_urls,
            include_domains=in_domains,
            exclude_domains=ex_domains,
            goal=goal,
            max_children=max_hub_children,
            temporality=temp_enum,
        )
        if selected_children:
            queued_by_hub: Counter[str] = Counter()
            hop1_jobs: list[tuple[str, int, int, str | None]] = []
            for child_url, parent_idx, parent_url, child_anchor in selected_children:
                try:
                    seen_urls.add(_seen_key(_canonical_url(child_url, pack)))
                except (PrismError, ValueError):
                    seen_urls.add(_seen_key(child_url))
                anchor_by_url[child_url] = child_anchor
                queued_by_hub[parent_url] += 1
                hop1_jobs.append((child_url, 1, parent_idx, parent_url))
            hop1_items = await fetch_batch(hop1_jobs)
            verified_by_hub = Counter(
                item.discovered_from for item in hop1_items if item.discovered_from
            )
            hubs_expanded = [
                {
                    "url": hub_url,
                    "children_queued": queued_by_hub[hub_url],
                    "children_verified": verified_by_hub.get(hub_url, 0),
                }
                for hub_url in queued_by_hub
            ]

    if render_mode == "auto" and (deadline - time.monotonic()) > 1.5:
        js_entries = [
            entry for entry in needs_browser if entry.get("code") == ErrorCode.JS_REQUIRED.value
        ]
        js_entries.sort(key=lambda r: (0 if r.get("priority") == "high" else 1, r.get("hop", 0)))
        targets = js_entries[:6]
        if targets:
            from prism_search.browser import render_safe_document

            browser_sem = asyncio.Semaphore(2)
            hop0_index_map = {url: idx for url, _, idx, _ in hop0_jobs}

            async def render_one(
                entry: dict[str, Any],
            ) -> tuple[dict[str, Any], FetchedDocument | None, str | None]:
                left = deadline - time.monotonic()
                if left <= 0.5:
                    return entry, None, None
                target_url = entry["url"]
                try:
                    async with browser_sem, asyncio.timeout(left):
                        doc = await render_safe_document(
                            target_url,
                            region=pack,
                            timeout_s=min(12.0, left),
                            freshness_days=freshness_days,
                        )
                    return entry, doc, None
                except PrismError as exc:
                    return entry, None, exc.hint or None
                except (TimeoutError, ValueError, OSError):
                    return entry, None, None

            rendered_results = await asyncio.gather(*(render_one(entry) for entry in targets))
            resolved_urls: set[str] = set()
            for entry, doc, hint in rendered_results:
                if doc is None:
                    if hint:
                        entry["hint"] = hint
                    continue
                if _excluded(doc.final_url, ex_domains) or not _included(doc.final_url, in_domains):
                    resolved_urls.add(entry["url"])
                    failed.append(
                        {
                            "url": entry["url"],
                            "hop": entry.get("hop", 0),
                            **(
                                {"discovered_from": entry["discovered_from"]}
                                if entry.get("discovered_from")
                                else {}
                            ),
                            "code": "EXCLUDED_DOMAIN",
                            "detail": "Redirected to excluded domain",
                        }
                    )
                    continue
                if not doc.chunks:
                    continue
                store.save_document(doc, ttl_seconds=TTL_BY_TEMPORALITY[temp_enum])
                coverage.pages_fetched += 1
                coverage.pages_browser_rendered += 1
                coverage.pages_js_required = max(0, coverage.pages_js_required - 1)
                resolved_urls.add(entry["url"])
                candidates.append(
                    {
                        "url": doc.url,
                        "final_url": doc.final_url,
                        "content_sha256": doc.content_sha256,
                    }
                )
                hop = int(entry.get("hop", 0))
                f_item = _FetchedItem(
                    input_url=entry["url"],
                    doc=doc,
                    hop=hop,
                    order=len(hop0_items) + len(hop1_items),
                    parent_idx=hop0_index_map.get(entry["url"], len(hop0_items)),
                    discovered_from=entry.get("discovered_from"),
                    cached=False,
                )
                if hop == 0:
                    hop0_items.append(f_item)
                else:
                    hop1_items.append(f_item)
            if resolved_urls:
                needs_browser[:] = [e for e in needs_browser if e["url"] not in resolved_urls]

    all_items = [*hop0_items, *hop1_items]

    # Live authoritative JSON enrichment (GitHub + package registries) + changelog version_trace.
    facts_by_url: dict[str, dict[str, str | int | bool]] = {}
    enrichable_failures = {
        ErrorCode.UPSTREAM_BROKEN.value,
        ErrorCode.NOT_FOUND.value,
        ErrorCode.RATE_LIMITED.value,
        ErrorCode.TIMEOUT.value,
        "EMPTY_DOCUMENT",
    }
    api_entries = [
        entry
        for entry in [
            *needs_browser,
            *(row for row in failed if row["code"] in enrichable_failures),
        ]
        if _detect_enrich_target(entry["url"])
    ]
    if enrich_facts and (all_items or api_entries) and (deadline - time.monotonic()) > 0.5:
        api_budget = min(_API_TIMEOUT_S, max(0.5, deadline - time.monotonic()))
        facts_by_url = await enrich_url_facts(
            [item.doc for item in all_items],
            extra_urls=[entry["url"] for entry in api_entries],
            client=client,
            timeout_s=api_budget,
        )
    trace_terms = code_terms(goal) if goal else []

    ctx = pack.now_context()
    today = dt.date.fromisoformat(ctx.iso_date)
    authority = Authority.BALANCED
    qvec = None
    if goal:
        qvec = (await _run_cpu(embedder_inst.encode, [goal], kind="query"))[0]

    scored_items: list[tuple[_FetchedItem, ScoredPassage]] = []
    document_samples: dict[str, str] = {}
    expired: list[dict[str, Any]] = []
    filtered: list[dict[str, Any]] = []

    for item in all_items:
        doc = item.doc
        facts = dict(facts_by_url.get(doc.final_url) or {})
        if facts.get("release_version") and (release_date := facts.get("released_at")):
            # A pinned release page can also list uploads for newer versions.
            doc.temporal = TemporalFacts(date_basis="publication", published_at=str(release_date))
        try:
            published = dt.date.fromisoformat((doc.temporal.published_at or "")[:10])
        except ValueError:
            published = None
        doc.temporal.temporal_status = classify_temporal_status(
            today,
            start_date=dt.date.fromisoformat(doc.temporal.start_date)
            if doc.temporal.start_date
            else None,
            end_date=dt.date.fromisoformat(doc.temporal.end_date)
            if doc.temporal.end_date
            else None,
            published=published,
            closed=bool(doc.temporal.closure_markers),
            freshness_days=freshness_days,
        )
        provider = "verify_input" if item.hop == 0 else "verify_hub"
        if goal and qvec is not None:
            passage = await _run_cpu(
                score_document,
                doc,
                provider,
                embedder=embedder_inst,
                query_vector=qvec,
                authority=authority,
                query_text=goal,
            )
        else:
            passage = _passage_without_goal(doc, provider)
        if passage is None:
            continue

        trace = trace_first_version(doc.content_text, trace_terms) if trace_terms else {}
        passage = passage.model_copy(
            update={
                "hop": item.hop,
                "discovered_from": item.discovered_from,
                "source_facts": facts,
                "version_trace": trace,
            }
        )
        live = temp_enum == Temporality.LIVE_WINDOW or must_be_active
        is_expired = live and (
            passage.temporal.temporal_status == TemporalStatus.EXPIRED
            or bool(passage.temporal.end_date and passage.temporal.end_date < today.isoformat())
        )
        if must_be_active and is_expired:
            exp_row = {
                "url": passage.url,
                "final_url": passage.final_url,
                "hop": item.hop,
                "code": "EXPIRED",
                "content_sha256": passage.content_sha256,
                "temporal": passage.temporal.model_dump(mode="json"),
            }
            expired.append(exp_row)
            filtered.append(exp_row)
            continue

        body = doc.content_text
        if len(body) > 2400:
            mid = len(body) // 2
            body = " ".join((body[:800], body[mid - 400 : mid + 400], body[-800:]))
        document_samples[doc.content_sha256] = body
        scored_items.append((item, passage))

    # API metadata can supplement an unreadable page. Keep the original fetch outcome.
    if facts_by_url and api_entries:
        hop0_index = {url: idx for _, (url, _, idx, _) in enumerate(hop0_jobs)}
        now_ts = int(time.time())

        for idx, entry in enumerate(api_entries, start=len(hop0_jobs)):
            burl = entry["url"]
            facts = facts_by_url.get(burl)
            if not facts:
                continue
            target = _detect_enrich_target(burl)
            ident = target[1][0] if target else burl
            if facts.get("package"):
                title = f"{facts['package']} ({facts.get('registry', 'package')})"
                summary_bits = [f"{facts.get('registry', 'Registry')} {facts['package']}"]
                if facts.get("latest_version"):
                    summary_bits.append(f"latest {facts['latest_version']}")
                elif facts.get("release_version"):
                    summary_bits.append(f"release {facts['release_version']}")
                if facts.get("released_at"):
                    summary_bits.append(f"released {facts['released_at']}")
                if facts.get("license"):
                    summary_bits.append(f"license {facts['license']}")
                excerpt = " · ".join(summary_bits)
            else:
                title = ident
                summary_bits = [f"GitHub {ident}"]
                if "stars" in facts:
                    summary_bits.append(f"{facts['stars']} stars")
                if facts.get("last_push"):
                    summary_bits.append(f"last push {facts['last_push']}")
                if facts.get("license"):
                    summary_bits.append(f"license {facts['license']}")
                if facts.get("archived"):
                    summary_bits.append("archived")
                excerpt = " · ".join(summary_bits)
            sha = hashlib.sha256(excerpt.encode("utf-8")).hexdigest()
            pub_str = str(facts.get("released_at") or facts.get("last_push") or "") or None
            api_temporal = TemporalFacts(
                date_basis="publication" if pub_str else "unknown",
                published_at=pub_str,
                temporal_status=TemporalStatus.UNKNOWN,
            )
            if pub_str:
                try:
                    pub_d = dt.date.fromisoformat(pub_str[:10])
                    api_temporal.temporal_status = classify_temporal_status(
                        today,
                        start_date=None,
                        end_date=None,
                        published=pub_d,
                        closed=False,
                        freshness_days=freshness_days,
                    )
                except ValueError:
                    pass
            if must_be_active and api_temporal.temporal_status == TemporalStatus.EXPIRED:
                exp_row = {
                    "url": burl,
                    "final_url": burl,
                    "hop": entry["hop"],
                    "code": "EXPIRED",
                    "epistemic": "derived",
                    "temporal": api_temporal.model_dump(mode="json"),
                }
                expired.append(exp_row)
                filtered.append(exp_row)
                continue
            api_doc = FetchedDocument(
                url=burl,
                final_url=burl,
                host=(urlsplit(burl).hostname or "").lower(),
                title=title,
                content_text=excerpt,
                content_sha256=sha,
                fetched_at=now_ts,
                temporal=api_temporal,
                signals=DocumentSignals(source_class=SourceClass.CODE_FORGE),
                chunks=[
                    PassageChunk(chunk_idx=0, char_start=0, char_end=len(excerpt), text=excerpt)
                ],
            )
            api_item = _FetchedItem(
                input_url=burl,
                doc=api_doc,
                hop=entry["hop"],
                order=idx,
                parent_idx=hop0_index.get(burl, idx),
                discovered_from=entry.get("discovered_from"),
            )
            base_passage = None
            if goal and qvec is not None:
                base_passage = await _run_cpu(
                    score_document,
                    api_doc,
                    "verify_api",
                    embedder=embedder_inst,
                    query_vector=qvec,
                    authority=authority,
                    query_text=goal,
                )
            if base_passage is None:
                base_passage = _passage_without_goal(api_doc, "verify_api")
            assert base_passage is not None
            api_passage = base_passage.model_copy(
                update={
                    "epistemic": "derived",
                    "source_facts": facts,
                    "hop": entry["hop"],
                    "discovered_from": entry.get("discovered_from"),
                }
            )
            scored_items.append((api_item, api_passage))

    # Deduplicate exact & near-duplicate pages.
    dedup_samples = []
    priorities = []
    expanded_hub_urls = {h["url"] for h in hubs_expanded if h["children_verified"] > 0}
    for item, passage in scored_items:
        sample = document_samples.get(passage.content_sha256, passage.excerpt)
        if len(sample) > 900:
            sample = sample[:450] + " " + sample[-450:]
        dedup_samples.append(sample)
        base_score = float(passage.derived_scores.get("score", 0.0))
        priorities.append(
            (2.0 if not passage.signals.is_hub else 0.0)
            + (1.0 if passage.source_class in _PRIORITY_CLASSES else 0.0)
            + (0.5 if item.hop == 0 else 0.0)
            + base_score
        )

    kept_indices = (
        await _run_cpu(
            embedder_inst.collapse_near_duplicates,
            dedup_samples,
            priority_scores=priorities,
        )
        if scored_items
        else []
    )
    duplicates_collapsed = len(scored_items) - len(kept_indices)

    surviving: list[tuple[_FetchedItem, ScoredPassage]] = []
    for idx, dup_count in kept_indices:
        item, passage = scored_items[idx]
        scores = dict(passage.derived_scores)
        if goal:
            if temp_enum == Temporality.LIVE_WINDOW:
                live_bonus = (
                    0.08
                    if passage.temporal.temporal_status
                    in {TemporalStatus.ACTIVE, TemporalStatus.CLOSING_SOON, TemporalStatus.UPCOMING}
                    else 0.0
                )
                fact_bonus = live_bonus
            else:
                fact_bonus = 0.08 * bool(passage.source_facts) + 0.1 * bool(passage.version_trace)
            hop0_bonus = 0.06 if item.hop == 0 else 0.0
            hub_demotion = (
                0.08
                if (passage.final_url in expanded_hub_urls and not passage.source_facts)
                else 0.0
            )
            scores["fact_bonus"] = fact_bonus
            scores["hop0_bonus"] = hop0_bonus
            scores["hub_demotion"] = hub_demotion
            package = passage.source_facts.get("package")
            if temp_enum == Temporality.VERSIONED and isinstance(package, str) and package:
                # A linked package can mention the requested name without being that package.
                exact_name = (
                    rf"(?<![A-Za-z0-9_@./-]){re.escape(package)}(?![A-Za-z0-9_@/-]|\.[A-Za-z0-9_])"
                )
                scores["package_match"] = float(bool(re.search(exact_name, goal, re.IGNORECASE)))
            scores["score"] = (
                float(scores.get("score", 0.0)) + fact_bonus + hop0_bonus - hub_demotion
            )
        updated = passage.model_copy(
            update={"duplicate_count": dup_count, "derived_scores": scores}
        )
        surviving.append((item, updated))

    if goal:
        surviving.sort(
            key=lambda pair: (
                -pair[1].derived_scores.get("package_match", 0.0),
                -float(pair[1].derived_scores.get("score", 0.0)),
                pair[1].final_url,
            )
        )
    else:
        surviving.sort(key=lambda pair: (pair[0].parent_idx, pair[0].hop, pair[0].order))

    results = [
        passage.model_copy(update={"rank": rank}) for rank, (_, passage) in enumerate(surviving, 1)
    ]

    discovered_hubs = [
        {"url": item.doc.final_url, "outbound_count": item.doc.signals.hub_outbound_count}
        for item in hop0_items
        if _is_hub_doc(item.doc)
    ][:12]
    signals = EmergentSignals(discovered_hubs=discovered_hubs)

    target_yield = max(1, len(urls))
    bottlenecks = {
        "EXPIRED_HEAVY": len(expired),
        "DUPLICATE_SPAM": duplicates_collapsed,
        "JS_WALL_HEAVY": coverage.pages_js_required + coverage.pages_rejected_wall,
    }
    reason = max(bottlenecks, key=bottlenecks.get)
    if not bottlenecks[reason]:
        reason = "NONE" if results else "LOW_YIELD"
    diagnosis = SaturationDiagnosis(
        status="satisfied" if results else "needs_widening",
        valid_count=len(results),
        target_yield=target_yield,
        filtered_expired_count=len(expired),
        filtered_duplicate_count=duplicates_collapsed,
        filtered_wall_count=coverage.pages_rejected_wall,
        filtered_js_required_count=coverage.pages_js_required,
        bottleneck_reason="NONE" if results else reason,
    )
    coverage.elapsed_ms = int((time.monotonic() - started) * 1000)

    expired_summary = [
        {
            "url": row["final_url"],
            "end_date": (row.get("temporal") or {}).get("end_date"),
            "observed_deadline_span": (row.get("temporal") or {}).get("observed_deadline_span"),
        }
        for row in expired
    ]
    needs_browser.sort(key=lambda r: (0 if r.get("priority") == "high" else 1, r.get("hop", 0)))
    raw_html_bytes = sum(item.doc.raw_html_bytes for item in all_items)
    redirects = _detect_redirects(hop0_items)
    next_hops: dict[str, Any] = {
        "temporality": temp_enum.value,
        "raw_html_bytes": raw_html_bytes,
        "redirects": redirects,
        "conflicts": [],
        "needs_browser": needs_browser,
        "expired": expired_summary,
        "failed": failed,
        "hubs_expanded": hubs_expanded,
        "deadline_reached": time.monotonic() >= deadline,
    }
    envelope = ToolEnvelope(
        tool="verify_urls",
        now_context=ctx,
        results=results,
        emergent_signals=signals,
        saturation_diagnosis=diagnosis,
        coverage=coverage,
        next_hops=next_hops,
    )
    payload = envelope.model_dump(mode="json")
    payload.update(
        candidates=candidates,
        expired=expired,
        rejected=[*needs_browser, *failed],
        filtered=filtered,
        hubs_expanded=hubs_expanded,
        document_samples=document_samples,
    )
    ev_id = store.save_evidence(tool_name="verify_urls", payload=payload)
    envelope.evidence_id = ev_id
    # The retained evidence keeps every link; the response keeps the first few per class.
    envelope.results = [
        row.model_copy(update={"signals": row.signals.response_brief()}) for row in envelope.results
    ]
    envelope.next_hops["inspect_command"] = (
        f"prism-search inspect {ev_id} --view document --url <URL>"
    )
    store.prune_if_needed()
    return envelope
