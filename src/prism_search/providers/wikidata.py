"""Wikidata `wbsearchentities` keyless provider for Q-IDs, labels, and multilingual aliases."""

from __future__ import annotations

import re
from typing import Any

import httpx

from prism_search import CLIENT_USER_AGENT
from prism_search.contracts import ErrorCode, PrismError, SearchHit, TermCandidate
from prism_search.providers._endpoint import get_bounded
from prism_search.providers.base import ProviderQuery, ProviderResult

_WIKIDATA_API_URL = "https://www.wikidata.org/w/api.php"
_HANGUL_RE = re.compile(r"[\uac00-\ud7a3]")
_KANA_RE = re.compile(r"[\u3040-\u30ff]")

_WIKIMEDIA_HEADERS = {
    "User-Agent": CLIENT_USER_AGENT,
    "Accept": "application/json",
}


def _normalize_lang(code: str | None) -> str:
    if not code:
        return "en"
    return code.strip().split("-")[0].lower() or "en"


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


def parse_wikidata_response(
    data: dict[str, Any],
    lang: str,
    limit: int | None = None,
) -> tuple[list[SearchHit], list[TermCandidate]]:
    """Parse Wikidata `wbsearchentities` JSON into SearchHits and Q-ID TermCandidates."""
    if not data:
        return [], []
    if limit is not None and limit <= 0:
        return [], []

    items = data.get("search")
    if not isinstance(items, list):
        return [], []

    base_lang = _normalize_lang(lang)
    hits: list[SearchHit] = []
    terms: list[TermCandidate] = []
    seen_qids: set[str] = set()

    for item in items:
        if limit is not None and len(hits) >= limit:
            break
        if not isinstance(item, dict):
            continue

        qid = str(item.get("id") or "").strip()
        if not qid or qid in seen_qids:
            continue

        url = f"https://www.wikidata.org/wiki/{qid}"
        label = " ".join(str(item.get("label") or qid).split())
        description = " ".join(str(item.get("description") or "").split())

        aliases: list[str] = []
        seen_aliases: set[str] = set()
        for raw_alias in item.get("aliases") or []:
            alias = " ".join(str(raw_alias).split())
            if alias and alias != label and alias not in seen_aliases:
                seen_aliases.add(alias)
                aliases.append(alias)

        match_obj = item.get("match") if isinstance(item.get("match"), dict) else {}
        match_text = " ".join(str(match_obj.get("text") or "").split())
        match_lang = _normalize_lang(match_obj.get("language")) if match_obj.get("language") else ""
        if match_text and match_text != label and match_text not in seen_aliases:
            seen_aliases.add(match_text)
            aliases.append(match_text)

        rank = len(hits) + 1
        seen_qids.add(qid)
        hits.append(
            SearchHit(
                url=url,
                title=label,
                snippet=description,
                provider="wikidata",
                rank=rank,
                lang=base_lang,
                extra={"wikidata_qid": qid, "aliases": aliases},
            )
        )

        canonical_en: str | None = None
        canonical_local: str | None = None
        if base_lang == "en":
            canonical_en = label
        else:
            canonical_local = label
            if match_lang == "en" and match_text:
                canonical_en = match_text

        confidence = round(max(0.45, 0.88 - 0.05 * (rank - 1)), 3)
        terms.append(
            TermCandidate(
                canonical_en=canonical_en,
                canonical_local=canonical_local,
                wikidata_qid=qid,
                aliases=aliases,
                definition_snippet=description[:400],
                confidence=confidence,
                provider_hits=["wikidata"],
            )
        )

    return hits, terms


class WikidataProvider:
    """Keyless Wikidata entity search provider (`action=wbsearchentities`)."""

    name: str = "wikidata"
    supports_terms: bool = True

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self._client = client

    async def search(self, pq: ProviderQuery) -> ProviderResult:
        search_lang = _detect_search_lang(pq)
        params = {
            "action": "wbsearchentities",
            "format": "json",
            "search": pq.query,
            "language": search_lang,
            "uselang": search_lang,
            "type": "item",
            "limit": str(min(max(pq.limit, 1), 20)),
        }

        owns_client = self._client is None
        http = self._client or httpx.AsyncClient(
            headers=_WIKIMEDIA_HEADERS,
            timeout=httpx.Timeout(6.0, connect=3.5),
        )
        try:
            resp = await get_bounded(
                http, _WIKIDATA_API_URL, params=params, headers=_WIKIMEDIA_HEADERS
            )
            if resp.status_code == 429:
                hdr = resp.headers.get("retry-after")
                retry_s = int(hdr) if hdr and hdr.isdigit() else None
                raise PrismError(
                    ErrorCode.RATE_LIMITED,
                    "Wikidata rate limited (HTTP 429)",
                    retry_after_s=retry_s,
                )
            if resp.status_code != 200:
                raise PrismError(
                    ErrorCode.UPSTREAM_BROKEN,
                    f"Wikidata returned HTTP {resp.status_code}",
                )

            hits, terms = parse_wikidata_response(resp.json(), search_lang, limit=pq.limit)
            return ProviderResult(provider=self.name, hits=hits, terms=terms)
        except PrismError:
            raise
        except httpx.TimeoutException as exc:
            raise PrismError(ErrorCode.TIMEOUT, f"Wikidata timed out: {exc}") from exc
        except httpx.HTTPError as exc:
            raise PrismError(ErrorCode.UPSTREAM_BROKEN, f"Wikidata HTTP error: {exc}") from exc
        finally:
            if owns_client:
                await http.aclose()
