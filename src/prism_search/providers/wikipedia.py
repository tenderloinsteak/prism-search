"""Wikipedia MediaWiki API keyless provider with cross-lingual `langlinks` bridging."""

from __future__ import annotations

import asyncio
import re
from typing import Any
from urllib.parse import quote

import httpx

from prism_search import CLIENT_USER_AGENT
from prism_search.contracts import ErrorCode, PrismError, SearchHit, TermCandidate
from prism_search.providers._endpoint import get_bounded
from prism_search.providers.base import ProviderQuery, ProviderResult
from prism_search.signals import _ALL_STOPWORDS

_HANGUL_RE = re.compile(r"[\uac00-\ud7a3]")
_KANA_RE = re.compile(r"[\u3040-\u30ff]")
_UNSEGMENTED_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]")
_UNSEGMENTED_RUN_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]{14,}")
_JP_PARTICLE_SPLIT_RE = re.compile(
    r"(?:について|から|まで|では|での|への|とは|として|[はがをにでへとものや、。？！])+"
)
_KO_PARTICLE_TRIM_RE = re.compile(
    r"^([가-힣]{2,}?)(?:에서|으로|에게|까지|부터|이나|이|가|을|를|은|는|과|와|의|도)$"
)
_OPERATOR_RE = re.compile(r'["()]|\b(?:AND|OR|NOT)\b|(?:^|\s)[-!+]\S')
_WIKI_DISAMBIG_RE = re.compile(r"\([^)]+\)\s*$")
_WIKI_META_TITLE_RE = re.compile(
    r"^(?:list|index|outline|timeline) of\b|"
    r"\((?:disambiguation|동음이의|曖昧さ回避|Begriffsklärung|homonymie)\)\s*$",
    re.IGNORECASE,
)


def encyclopedia_query(text: str) -> str:
    """Turn a described concept into an any-word search.

    MediaWiki search requires every word, so a sentence that describes a concept
    matches no article. Joining its content words with OR lets relevance ranking
    surface the article that names the concept. Short queries and queries with
    search syntax pass through unchanged.
    """
    if _OPERATOR_RE.search(text):
        return text
    raw_words = [
        w for w in re.findall(r"[^\W_]+", text) if len(w) > 1 and w.casefold() not in _ALL_STOPWORDS
    ]
    if len(raw_words) <= 2 and _UNSEGMENTED_RUN_RE.search(text):
        pieces: list[str] = []
        for raw_tok in re.findall(r"[^\W_]+", text):
            if _UNSEGMENTED_RUN_RE.search(raw_tok):
                for sub in _JP_PARTICLE_SPLIT_RE.split(raw_tok):
                    cleaned = sub.strip()
                    if (
                        len(cleaned) >= 2
                        and cleaned.casefold() not in _ALL_STOPWORDS
                        and not re.fullmatch(r"[\u3040-\u309f]+", cleaned)
                    ):
                        pieces.append(cleaned)
            elif len(raw_tok) > 1 and raw_tok.casefold() not in _ALL_STOPWORDS:
                pieces.append(raw_tok)
        unique_jp = list(dict.fromkeys(pieces))
        if len(unique_jp) >= 2:
            return " OR ".join(unique_jp[:10])
    unsegmented = sum(len(w) for w in raw_words if _UNSEGMENTED_RE.search(w))
    words: list[str] = []
    for raw_w in raw_words:
        m = _KO_PARTICLE_TRIM_RE.match(raw_w)
        stem = m.group(1) if m else raw_w
        if len(stem) > 1 and stem.casefold() not in _ALL_STOPWORDS and stem not in words:
            words.append(stem)
    if len(words) < 5 and unsegmented < 16:
        return text
    return " OR ".join(words[:12])


_JP_META_NOUNS = frozenset(
    {
        "名前",
        "正式名称",
        "説明",
        "意味",
        "理由",
        "場合",
        "状態",
        "中",
        "型",
        "値",
        "何",
        "上",
        "前",
        "後",
    }
)
_JP_NOUN_RUN_RE = re.compile(
    r"[\u4e00-\u9fff]{2,}|[\u30a0-\u30ff]{2,}|[A-Za-z0-9]{2,}|[\u4e00-\u9fff](?=[のがをはにで])"
)
_KO_VERBOSE_END_RE = re.compile(
    r"^[가-힣]+(?:인가요|하나요|할까요|일까요|나요|까요|어요|아요|되어|하면|하여|싶은|같은|"
    r"할|고|면|니|다|요|는|은|던|게|워)$"
)


def encyclopedia_and_query(text: str) -> str | None:
    """Build a compact CJK space-joined AND query when `encyclopedia_query` rewrote to OR."""
    rewritten = encyclopedia_query(text)
    if " OR " not in rewritten:
        return None
    if _KANA_RE.search(text):
        nouns: list[str] = []
        for match in _JP_NOUN_RUN_RE.findall(text):
            if match in _JP_META_NOUNS or match in nouns:
                continue
            nouns.append(match)
        if len(nouns) < 2:
            return None
        chosen = list(dict.fromkeys([*nouns[:3], nouns[-1]]))
        return " ".join(chosen[:4])
    return None


_WIKIMEDIA_HEADERS = {
    "User-Agent": CLIENT_USER_AGENT,
    "Accept": "application/json",
}

_LOCAL_PREFERENCE_ORDER = ("ko", "ja", "de", "fr", "zh", "es")


def _normalize_lang(code: str | None) -> str:
    if not code:
        return "en"
    language = code.strip().split("-")[0].lower()
    return language if re.fullmatch(r"[a-z]{2,12}", language) else "en"


def _detect_search_lang(pq: ProviderQuery) -> str:
    if _HANGUL_RE.search(pq.query):
        return "ko"
    if _KANA_RE.search(pq.query):
        return "ja"
    if pq.langs:
        return _normalize_lang(pq.langs[0])
    if pq.region.default_langs:
        return _normalize_lang(pq.region.default_langs[0])
    return "en"


def _select_target_langlink(search_lang: str, pq: ProviderQuery) -> str | None:
    if search_lang != "en":
        return "en"
    for candidate in (*pq.langs, *pq.region.default_langs):
        norm = _normalize_lang(candidate)
        if norm and norm != "en":
            return norm
    return None


def parse_wikipedia_response(
    data: dict[str, Any],
    lang: str,
    limit: int = 10,
    *,
    allowed_alias_langs: set[str] | None = None,
) -> tuple[list[SearchHit], list[TermCandidate]]:
    """Parse MediaWiki `generator=search` response into SearchHits and cross-lingual TermCandidates."""
    if not data or limit <= 0:
        return [], []

    query_obj = data.get("query")
    if not isinstance(query_obj, dict):
        return [], []

    raw_pages = query_obj.get("pages")
    if isinstance(raw_pages, dict):
        pages = [p for p in raw_pages.values() if isinstance(p, dict)]
    elif isinstance(raw_pages, list):
        pages = [p for p in raw_pages if isinstance(p, dict)]
    else:
        return [], []

    indexed_pages = [(int(p.get("index", 10**9)), pos, p) for pos, p in enumerate(pages)]
    indexed_pages.sort(key=lambda item: (item[0], item[1]))

    base_lang = _normalize_lang(lang)
    hits: list[SearchHit] = []
    terms: list[TermCandidate] = []
    seen_urls: set[str] = set()

    for _sort_idx, _pos, page in indexed_pages:
        if len(hits) >= limit:
            break

        title = " ".join(str(page.get("title") or "").split())
        if not title:
            continue

        url = str(page.get("fullurl") or page.get("canonicalurl") or "").strip()
        if not url:
            url = f"https://{base_lang}.wikipedia.org/wiki/{quote(title.replace(' ', '_'))}"
        if url in seen_urls:
            continue

        snippet = " ".join(str(page.get("extract") or "").split())

        ll_map: dict[str, str] = {}
        for ll in page.get("langlinks") or []:
            if not isinstance(ll, dict):
                continue
            ll_lang = _normalize_lang(str(ll.get("lang") or ""))
            if allowed_alias_langs is not None and ll_lang not in allowed_alias_langs:
                continue
            ll_title = " ".join(str(ll.get("title") or ll.get("*") or "").split())
            if ll_lang and ll_title and ll_lang not in ll_map:
                ll_map[ll_lang] = ll_title

        rank = len(hits) + 1
        extra: dict[str, Any] = {}
        if page.get("pageid") is not None:
            extra["pageid"] = page["pageid"]
        if ll_map:
            extra["langlinks"] = ll_map

        seen_urls.add(url)
        hits.append(
            SearchHit(
                url=url,
                title=title,
                snippet=snippet,
                provider="wikipedia",
                rank=rank,
                lang=base_lang,
                extra=extra,
            )
        )

        canonical_en: str | None = None
        canonical_local: str | None = None
        if base_lang == "en":
            canonical_en = title
            for pref in _LOCAL_PREFERENCE_ORDER:
                if pref in ll_map:
                    canonical_local = ll_map[pref]
                    break
            if canonical_local is None:
                for ll_lang, ll_title in ll_map.items():
                    if ll_lang != "en":
                        canonical_local = ll_title
                        break
        else:
            canonical_local = title
            canonical_en = ll_map.get("en")

        primary_set = {t for t in (canonical_en, canonical_local) if t}
        aliases: list[str] = []
        seen_aliases: set[str] = set()
        for label in (canonical_en, canonical_local):
            if not label:
                continue
            base = _WIKI_DISAMBIG_RE.sub("", label).strip()
            if (
                base
                and base != label
                and len(base) >= (2 if base.isascii() else 1)
                and base not in primary_set
                and base not in seen_aliases
            ):
                seen_aliases.add(base)
                aliases.append(base)
        for ll_title in ll_map.values():
            if ll_title not in primary_set and ll_title not in seen_aliases:
                seen_aliases.add(ll_title)
                aliases.append(ll_title)

        has_bridge = bool(canonical_en and canonical_local)
        base_conf = max(0.45, 0.88 - 0.05 * (rank - 1))
        confidence = round(min(0.95, base_conf + (0.05 if has_bridge else 0.0)), 3)

        if not _WIKI_META_TITLE_RE.search(title):
            terms.append(
                TermCandidate(
                    canonical_en=canonical_en,
                    canonical_local=canonical_local,
                    aliases=aliases[:6],
                    definition_snippet=snippet[:400],
                    confidence=confidence,
                    provider_hits=["wikipedia"],
                )
            )

    return hits, terms


class WikipediaProvider:
    """Keyless Wikipedia search + cross-lingual `langlinks` provider."""

    name: str = "wikipedia"
    supports_terms: bool = True

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self._client = client

    async def _fetch_wiki(
        self,
        http: httpx.AsyncClient,
        api_url: str,
        *,
        search_lang: str,
        target_ll: str | None,
        gsrsearch: str,
        limit: int,
        allowed_alias_langs: set[str],
    ) -> tuple[list[SearchHit], list[TermCandidate]]:
        params: dict[str, str] = {
            "action": "query",
            "format": "json",
            "generator": "search",
            "gsrsearch": gsrsearch,
            "gsrlimit": str(min(max(limit, 1), 20)),
            "prop": "extracts|langlinks|info" if target_ll else "extracts|info",
            "inprop": "url",
            "exintro": "1",
            "explaintext": "1",
            "exchars": "400",
        }
        if target_ll:
            params["lllimit"] = "50"
            params["lllang"] = target_ll

        resp = await get_bounded(http, api_url, params=params, headers=_WIKIMEDIA_HEADERS)
        if resp.status_code == 429:
            hdr = resp.headers.get("retry-after")
            retry_s = int(hdr) if hdr and hdr.isdigit() else None
            raise PrismError(
                ErrorCode.RATE_LIMITED,
                f"Wikipedia ({search_lang}) rate limited (HTTP 429)",
                retry_after_s=retry_s,
            )
        if resp.status_code != 200:
            raise PrismError(
                ErrorCode.UPSTREAM_BROKEN,
                f"Wikipedia ({search_lang}) returned HTTP {resp.status_code}",
            )
        return parse_wikipedia_response(
            resp.json(),
            search_lang,
            limit=limit,
            allowed_alias_langs=allowed_alias_langs,
        )

    async def search(self, pq: ProviderQuery) -> ProviderResult:
        search_lang = _detect_search_lang(pq)
        target_ll = _select_target_langlink(search_lang, pq)
        allowed_langs = {search_lang, "en", *(_normalize_lang(lang) for lang in pq.langs)}
        if target_ll:
            allowed_langs.add(target_ll)

        api_url = f"https://{search_lang}.wikipedia.org/w/api.php"
        or_query = encyclopedia_query(pq.query)
        and_query = encyclopedia_and_query(pq.query) if search_lang == "ja" else None

        owns_client = self._client is None
        http = self._client or httpx.AsyncClient(
            headers=_WIKIMEDIA_HEADERS,
            timeout=httpx.Timeout(6.0, connect=3.5),
        )
        try:
            if and_query and and_query != or_query:
                and_res, or_res = await asyncio.gather(
                    self._fetch_wiki(
                        http,
                        api_url,
                        search_lang=search_lang,
                        target_ll=target_ll,
                        gsrsearch=and_query,
                        limit=min(4, pq.limit),
                        allowed_alias_langs=allowed_langs,
                    ),
                    self._fetch_wiki(
                        http,
                        api_url,
                        search_lang=search_lang,
                        target_ll=target_ll,
                        gsrsearch=or_query,
                        limit=pq.limit,
                        allowed_alias_langs=allowed_langs,
                    ),
                    return_exceptions=True,
                )
                if isinstance(and_res, BaseException) and isinstance(or_res, BaseException):
                    raise or_res
                hits: list[SearchHit] = []
                terms: list[TermCandidate] = []
                seen_urls: set[str] = set()
                seen_terms: set[str | None] = set()
                for branch in (and_res, or_res):
                    if isinstance(branch, BaseException):
                        continue
                    b_hits, b_terms = branch
                    for h in b_hits:
                        if h.url not in seen_urls and len(hits) < pq.limit:
                            seen_urls.add(h.url)
                            h.rank = len(hits) + 1
                            hits.append(h)
                    for t in b_terms:
                        key = t.canonical_local or t.canonical_en
                        if key not in seen_terms:
                            seen_terms.add(key)
                            terms.append(t)
            else:
                hits, terms = await self._fetch_wiki(
                    http,
                    api_url,
                    search_lang=search_lang,
                    target_ll=target_ll,
                    gsrsearch=or_query,
                    limit=pq.limit,
                    allowed_alias_langs=allowed_langs,
                )
            return ProviderResult(provider=self.name, hits=hits, terms=terms)
        except PrismError:
            raise
        except httpx.TimeoutException as exc:
            raise PrismError(
                ErrorCode.TIMEOUT,
                f"Wikipedia ({search_lang}) timed out: {exc}",
            ) from exc
        except httpx.HTTPError as exc:
            raise PrismError(
                ErrorCode.UPSTREAM_BROKEN,
                f"Wikipedia ({search_lang}) HTTP error: {exc}",
            ) from exc
        finally:
            if owns_client:
                await http.aclose()
