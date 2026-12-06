"""Offline, handle-scoped inspection of retained search evidence."""

from __future__ import annotations

import json

from prism_search.contracts import HANDLE_HINT, ErrorCode, PrismError
from prism_search.security import scrub_url_credentials
from prism_search.store import PrismStore


def inspect_evidence(
    handle_id: str,
    *,
    store: PrismStore,
    view: str = "summary",
    url: str | None = None,
    query: str | None = None,
    offset: int = 0,
    limit: int = 20,
) -> dict:
    """Page through records. Document records contain consecutive blocks of full text."""
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise PrismError(ErrorCode.BAD_INPUT, "offset must be an integer >= 0")
    if isinstance(limit, bool) or not isinstance(limit, int) or not (1 <= limit <= 100):
        raise PrismError(ErrorCode.BAD_INPUT, "limit must be an integer from 1 to 100")
    bundle = (
        store.latest_frontier_evidence(handle_id)
        if handle_id.startswith("fr_")
        else store.get_evidence(handle_id)
    )
    if bundle is None:
        raise PrismError(
            ErrorCode.NOT_FOUND, "No retained evidence for this handle", hint=HANDLE_HINT
        )
    payload = bundle["payload"]
    results = payload.get("results", [])
    signals = payload.get("emergent_signals") or {}
    coverage = payload.get("coverage") or {}
    response = {
        "ok": True,
        "tool": "inspect_evidence",
        "view": view,
        "evidence_id": bundle["evidence_id"],
        "frontier_id": bundle["frontier_id"],
        "ring": payload.get("ring"),
        "saturation_diagnosis": payload.get("saturation_diagnosis"),
        "coverage": {k: v for k, v in coverage.items() if k != "attempts"},
        "epistemic_fields": payload.get("epistemic_fields", {}),
    }
    if view == "summary":
        return {
            **response,
            "result_count": len(results),
            "source_tool": bundle["tool_name"],
            "now_context": payload.get("now_context"),
        }
    if view == "terms":
        rows = signals.get("discovered_terms", []) + [
            {"epistemic": "inferred", "phrase": p} for p in signals.get("emergent_phrases", [])
        ]
    elif view == "hubs":
        rows = signals.get("discovered_hubs", [])
    elif view == "passages":
        rows = results
    elif view == "expired":
        rows = payload.get("expired", [])
    elif view == "coverage":
        rows = [dict(kind="provider", **a) for a in coverage.get("attempts", [])]
        rows.extend(
            {"kind": "rejected", **r} if isinstance(r, dict) else {"kind": "rejected", "detail": r}
            for r in payload.get("rejected", [])
        )
        rows.extend(
            {"kind": "filtered", **r} if isinstance(r, dict) else {"kind": "filtered", "detail": r}
            for r in payload.get("filtered", [])
        )
    elif view in {"document", "markdown"}:
        candidates = payload.get("candidates", results)
        lookup = scrub_url_credentials(url or "")
        if not lookup:
            observed_results = [row for row in results if row.get("provider") != "verify_api"]
            if rows_for_lookup := observed_results or candidates or results:
                lookup = rows_for_lookup[0].get("url", "")
        match = next((r for r in candidates if lookup in (r.get("url"), r.get("final_url"))), None)
        if match is None and any(
            row.get("provider") == "verify_api" and lookup in (row.get("url"), row.get("final_url"))
            for row in results
        ):
            raise PrismError(
                ErrorCode.NOT_FOUND,
                "No readable page was retained for this URL",
                hint="Use --view passages to inspect the retained API summary instead.",
            )
        doc = store.get_cached_document(lookup, allow_expired=True) if match else None
        if not doc or doc.content_sha256 != match.get("content_sha256"):
            raise PrismError(
                ErrorCode.NOT_FOUND, "This document version is unavailable for this handle"
            )
        body = (
            (doc.content_markdown or doc.content_text) if view == "markdown" else doc.content_text
        )
        step = 4000 if view == "markdown" else 1200
        rows = [
            {
                "char_start": i,
                "char_end": min(i + step, len(body)),
                "text": body[i : i + step],
            }
            for i in range(0, len(body), step)
        ]
        response["document"] = {
            "epistemic": "observed",
            "url": doc.url,
            "final_url": doc.final_url,
            "title": doc.title,
            "content_sha256": doc.content_sha256,
        }
    else:
        raise PrismError(ErrorCode.BAD_INPUT, "Unknown evidence view")
    if url and view not in {"document", "markdown"}:
        lookup = scrub_url_credentials(url)

        def matches_url(row):
            if not isinstance(row, dict):
                return False
            detail = row.get("detail")
            record = detail if isinstance(detail, dict) else row
            return lookup in (
                record.get("url"),
                record.get("final_url"),
            )

        rows = [row for row in rows if matches_url(row)]
    if query:
        needle = query.casefold()
        rows = [r for r in rows if needle in json.dumps(r, ensure_ascii=False).casefold()]
    page = rows[offset : offset + limit]
    return {
        **response,
        "total": len(rows),
        "offset": offset,
        "items": page,
        "next_offset": offset + limit if offset + limit < len(rows) else None,
    }
