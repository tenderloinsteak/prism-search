"""Keyless package registries: the primary record of a software release.

For a versioned goal, a web search returns blog posts, mirrors and unrelated packages
that share a name. The registries themselves state the latest version, its release
date and the project's own changelog and source links. This provider asks PyPI, npm,
crates.io and RubyGems (all public, no key) whether a name in the query is a package,
and returns the official pages to read: the registry page when it renders without
JavaScript, the changelog and the release list.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from prism_search import CLIENT_USER_AGENT
from prism_search.contracts import ErrorCode, PrismError, SearchHit
from prism_search.providers._endpoint import get_bounded, web_url
from prism_search.providers.base import ProviderQuery, ProviderResult
from prism_search.signals import _ALL_STOPWORDS

_TOKEN_RE = re.compile(r"(?<![\w.@/-])@?[A-Za-z][A-Za-z0-9_.\-/]*[A-Za-z0-9]")
_VERSIONISH_RE = re.compile(r"^v?\d+(?:\.\d+)*$")
_CHANGELOG_KEY_RE = re.compile(r"change|release|history|news|what.?s.?new", re.IGNORECASE)
_MAX_NAMES = 4
_TIMEOUT_S = 3.0


def crates_release_date(data: dict[str, Any], version: str) -> str | None:
    """Read the requested version's creation date from crates.io release records."""
    versions = data.get("versions")
    if not isinstance(versions, list):
        return None
    for row in versions:
        if isinstance(row, dict) and row.get("num") == version:
            created_at = row.get("created_at")
            if isinstance(created_at, str) and created_at:
                return created_at[:10]
    return None


def _shape_score(raw: str) -> int:
    """How much a token looks like a name rather than a word: 3 for identifier shapes
    (digits, `_`, `-`, `@`, `.`, inner capitals), 2 for a capitalised word, 1 otherwise."""
    if re.search(r"[\d_\-@.]", raw) or re.search(r"[a-z][A-Z]", raw):
        return 3
    return 2 if raw[:1].isupper() else 1


def candidate_names(query: str) -> list[str]:
    """Names in the query that could be packages, most name-like first.

    `httpx.AsyncClient` yields `httpx`; `@scope/pkg` stays whole. Stopwords and version
    strings are skipped. Token shape, not a vocabulary, decides the order: when no token
    looks like a name, only the first plain word is tried, so generic words such as
    "latest" are not looked up. The registries decide which candidates are packages.
    """
    scored: dict[str, int] = {}
    first_raw: str | None = None
    for raw in _TOKEN_RE.findall(query or ""):
        if first_raw is None:
            first_raw = raw.strip(".-/").lower()
        raw = raw.strip(".-/")
        token = raw
        if not token.startswith("@"):
            token = token.split("/")[-1] if "/" in token else token
            if token.lower().endswith(".js"):
                variants = [token, token[:-3]]
            else:
                variants = [token.split(".")[0] if "." in token else token]
        else:
            variants = [token]
        for variant in variants:
            low = variant.lower()
            if len(low) < 2 or low in _ALL_STOPWORDS or _VERSIONISH_RE.match(low):
                continue
            scored.setdefault(low, _shape_score(raw))
    named = [t for t, s in sorted(scored.items(), key=lambda kv: -kv[1]) if s >= 2]
    # A query that opens with a plain word usually names its subject there
    # ("httpx AsyncClient follow_redirects"). A query that opens with a stopword
    # ("what changed in React") does not, and adds nothing here.
    subject = first_raw if first_raw in scored and scored[first_raw] == 1 else None
    if subject:
        return [subject, *named][:_MAX_NAMES]
    return named[:_MAX_NAMES]


_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:[.\-][A-Za-z_][A-Za-z0-9_]*)*")
_VERSION_HEADING_RE = re.compile(
    r"(?m)^[ \t]*(?:#+[ \t]*)?(?:\[|(?:version|release|v)[ \t]*)?"
    r"(?P<v>\d+\.\d+(?:\.\d+)?(?:[-.]?(?:a|b|rc|alpha|beta|post|dev)\.?\d*)?)\]?"
    r"[ \t]*(?:[-–—:(][^\n]{0,48})?[ \t]*$",
    re.IGNORECASE,
)


def code_terms(*texts: str) -> list[str]:
    """Identifier-shaped terms (snake_case, camelCase, dotted) worth tracing in a
    changelog. Package names alone are not traced: they appear in every section."""
    out: list[str] = []
    for text in texts:
        for tok in _IDENT_RE.findall(text or ""):
            if ("_" in tok or re.search(r"[a-z][A-Z]", tok)) and tok not in out:
                out.append(tok)
    return out[:4]


def _version_key(v: str) -> tuple:
    nums = re.findall(r"\d+", v)
    return tuple(int(n) for n in nums[:3])


def trace_first_version(text: str, terms: list[str]) -> dict[str, str]:
    """For each term, the oldest version section of a changelog or release list that
    mentions it. Needs at least three version headings, so ordinary pages return
    nothing. The result is derived from the page text, one line per term."""
    if not text or not terms:
        return {}
    heads = [(m.start(), m.group("v")) for m in _VERSION_HEADING_RE.finditer(text)]
    listed = {v for _, v in heads}
    if len(listed) < 3:
        return {}
    oldest = min(listed, key=_version_key)
    out: dict[str, str] = {}
    for term in terms:
        pattern = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(term)}(?![A-Za-z0-9_])")
        versions = []
        for m in pattern.finditer(text):
            prior = [v for pos, v in heads if pos < m.start()]
            if prior:
                versions.append(prior[-1])
        if not versions:
            continue
        first = min(versions, key=_version_key)
        note = (
            f"first under {first} ({len(set(versions))} of {len(listed)} listed versions mention it"
        )
        if first == oldest:
            note += f"; {oldest} is the oldest listed, so it may be older"
        out[term] = note + ")"
    return out


def _github_repo(url: str) -> str | None:
    parts = urlsplit(url or "")
    if (parts.hostname or "").lower() not in {"github.com", "www.github.com"}:
        return None
    segs = [s for s in parts.path.split("/") if s]
    if len(segs) < 2:
        return None
    repo = segs[1].removesuffix(".git")
    return f"https://github.com/{segs[0]}/{repo}"


def _repo_from(value: Any) -> str | None:
    if isinstance(value, dict):
        value = value.get("url")
    if not isinstance(value, str):
        return None
    cleaned = re.sub(r"^git\+|\.git$", "", value.strip()).replace("git://", "https://")
    cleaned = cleaned.replace("ssh://git@github.com", "https://github.com")
    return _github_repo(cleaned)


class PackageRegistryProvider:
    name = "package_registry"
    supports_terms = False

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self._client = client

    async def _json(self, client: httpx.AsyncClient, url: str) -> dict | None:
        response = await get_bounded(
            client,
            url,
            params={},
            headers={"User-Agent": CLIENT_USER_AGENT, "Accept": "application/json"},
        )
        if response.status_code == 404:
            return None
        if response.status_code == 429:
            raise PrismError(ErrorCode.RATE_LIMITED, f"{urlsplit(url).hostname} returned 429")
        if response.status_code != 200:
            return None
        try:
            data = response.json()
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    async def _pypi(self, client, name: str) -> list[SearchHit]:
        data = await self._json(client, f"https://pypi.org/pypi/{quote(name)}/json")
        info = (data or {}).get("info")
        if not isinstance(info, dict) or not info.get("version"):
            return []
        version = str(info["version"])
        released = None
        for f in data.get("urls") or []:
            if isinstance(f, dict) and f.get("upload_time_iso_8601"):
                released = f["upload_time_iso_8601"]
                break
        urls = info.get("project_urls") if isinstance(info.get("project_urls"), dict) else {}
        repo = next((r for r in (_repo_from(u) for u in urls.values()) if r), None)
        changelog = next(
            (web_url(u) for k, u in urls.items() if _CHANGELOG_KEY_RE.search(k) and web_url(u)),
            None,
        )
        page = f"https://pypi.org/project/{info.get('name') or name}/"
        return self._hits(
            "PyPI",
            info.get("name") or name,
            version,
            released,
            info.get("summary"),
            page,
            changelog,
            repo,
        )

    async def _npm(self, client, name: str) -> list[SearchHit]:
        data = await self._json(
            client, f"https://registry.npmjs.org/{quote(name, safe='@')}/latest"
        )
        if not data or not data.get("version"):
            return []
        repo = _repo_from(data.get("repository"))
        # npmjs.com pages refuse automated readers, so the registry fact rides on the
        # repository pages instead.
        return self._hits(
            "npm",
            data.get("name") or name,
            str(data["version"]),
            None,
            data.get("description"),
            None,
            None,
            repo,
        )

    async def _crates(self, client, name: str) -> list[SearchHit]:
        data = await self._json(client, f"https://crates.io/api/v1/crates/{quote(name)}")
        if data is None:
            return []
        crate = data.get("crate")
        if not isinstance(crate, dict) or not crate.get("max_stable_version"):
            return []
        repo = _repo_from(crate.get("repository"))
        version = str(crate["max_stable_version"])
        return self._hits(
            "crates.io",
            crate.get("name") or name,
            version,
            crates_release_date(data, version),
            crate.get("description"),
            f"https://docs.rs/crate/{crate.get('name') or name}/latest",
            None,
            repo,
        )

    async def _rubygems(self, client, name: str) -> list[SearchHit]:
        data = await self._json(client, f"https://rubygems.org/api/v1/gems/{quote(name)}.json")
        if not data or not data.get("version"):
            return []
        repo = _repo_from(data.get("source_code_uri")) or _repo_from(data.get("homepage_uri"))
        return self._hits(
            "RubyGems",
            data.get("name") or name,
            str(data["version"]),
            data.get("version_created_at"),
            data.get("info"),
            f"https://rubygems.org/gems/{data.get('name') or name}/versions",
            web_url(data.get("changelog_uri")) or None,
            repo,
        )

    def _hits(
        self, registry, name, version, released, summary, page, changelog, repo
    ) -> list[SearchHit]:
        facts = {"registry": registry, "package": str(name), "latest_version": version}
        if released:
            facts["released_at"] = str(released)[:10]
        if repo:
            facts["source"] = repo
        snippet = f"{registry} {name} {version} is the latest release. {summary or ''}".strip()
        urls = [page, changelog, f"{repo}/releases" if repo else None]
        out = []
        for url in dict.fromkeys(u for u in urls if u):
            out.append(
                SearchHit(
                    url=url,
                    title=f"{name} {version} ({registry})",
                    snippet=snippet,
                    provider=self.name,
                    published_at=facts.get("released_at"),
                    extra={"facts": dict(facts)},
                )
            )
        return out

    async def _run(self, client: httpx.AsyncClient, pq: ProviderQuery) -> ProviderResult:
        lookups_by_ecosystem = {
            "python": self._pypi,
            "pypi": self._pypi,
            "npm": self._npm,
            "crates.io": self._crates,
            "rubygems": self._rubygems,
        }
        query_words = pq.query.strip().split(maxsplit=1)
        prefix = query_words[0].casefold().removesuffix(":") if query_words else ""
        lookup = lookups_by_ecosystem.get(prefix)
        if lookup and len(query_words) == 2:
            # A leading ecosystem qualifier scopes the lookup and is not the package name.
            names = candidate_names(query_words[1])
            registries = (lookup,)
        else:
            names = candidate_names(pq.query)
            registries = (self._pypi, self._npm, self._crates, self._rubygems)
        if not names:
            return ProviderResult(self.name, [], [])
        lookups = [fn(client, name) for name in names for fn in registries]
        settled = await asyncio.gather(*lookups, return_exceptions=True)
        groups = [g for g in settled if isinstance(g, list) and g]
        if not groups and any(isinstance(g, PrismError) for g in settled):
            raise next(g for g in settled if isinstance(g, PrismError))
        # Interleave registries so one ecosystem cannot fill the limit by itself.
        hits: list[SearchHit] = []
        depth = max((len(g) for g in groups), default=0)
        for i in range(depth):
            for g in groups:
                if i < len(g):
                    hits.append(g[i].model_copy(update={"rank": len(hits) + 1}))
        return ProviderResult(self.name, hits[: max(pq.limit, 1)], [])

    async def search(self, pq: ProviderQuery) -> ProviderResult:
        if pq.limit <= 0:
            return ProviderResult(self.name, [], [])
        try:
            if self._client is not None:
                return await self._run(self._client, pq)
            async with httpx.AsyncClient(timeout=_TIMEOUT_S) as client:
                return await self._run(client, pq)
        except httpx.TimeoutException as exc:
            raise PrismError(ErrorCode.TIMEOUT, f"{self.name} timed out") from exc
        except httpx.HTTPError as exc:
            raise PrismError(ErrorCode.UPSTREAM_BROKEN, f"{self.name} request failed") from exc
