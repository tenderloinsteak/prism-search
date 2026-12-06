"""Offline scoring of compact, paired search observations. Uses only the standard library."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import unicodedata
from collections import Counter, defaultdict

ARMS = ("single_shot", "progressive")
METRICS = ("active_yield_at_8", "expired_leak", "repost_collapse", "term_recall_at_5")


def fingerprint(value) -> str:
    data = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def _label(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold()
    return " ".join(re.findall(r"[^\W_]+", text))


def term_recall(concepts: list[list[str]], ranked: list[list[str]]) -> tuple[int, int]:
    """Credit each distinct gold concept once, against all aliases of the first five candidates."""
    predictions = {
        _label(label) for candidate in ranked[:5] for label in candidate if _label(label)
    }
    hits = sum(bool({_label(x) for x in aliases} & predictions) for aliases in concepts)
    return hits, len(concepts)


def _temporal(row, today):
    start, end = row.get("start"), row.get("end")
    expired = bool(row.get("closed") or (end and end < today) or row["status"] == "expired")
    active = (
        not expired
        and row["status"] in {"active", "closing_soon"}
        and row.get("basis") in {"range", "deadline"}
        and end is not None
        and (not start or start <= today)
        and today <= end
    )
    return active, expired


def _duplicate_groups(candidates, results, filtered) -> list[dict]:
    """Track independently identifiable reposts among eligible, distinct final URLs."""
    removed = {(row["url"], row.get("content_sha256")) for row in filtered}

    def groups(rows):
        by_sha = defaultdict(set)
        for row in rows:
            sha = row.get("content_sha256")
            if sha and (row["url"], sha) not in removed:
                by_sha[sha].add(row.get("final_url") or row["url"])
        return by_sha

    before, after = groups(candidates), groups(results)
    return [
        {"sha256": sha, "before": len(urls), "after": len(after[sha])}
        for sha, urls in sorted(before.items())
        if len(urls) >= 2
    ]


def capture(payload: dict, *, raw: bool = False) -> dict:
    """Retain facts and entity labels only. Never publish article text, query strings, or URL paths."""
    rows = payload["candidates"] if raw else payload["results"]
    top = []
    for row in rows[:8]:
        t = row["temporal"]
        top.append(
            {
                k: v
                for k, v in {
                    "url_hash": fingerprint(row["final_url"])[:24],
                    "sha256": row["content_sha256"],
                    "status": t["temporal_status"],
                    "basis": t.get("date_basis", "unknown"),
                    "start": t.get("start_date"),
                    "end": t.get("end_date"),
                    "closed": bool(t.get("closure_markers")),
                }.items()
                if v is not None
            }
        )
    terms = [
        list(
            dict.fromkeys(
                v[:100]
                for v in [t.get("canonical_en"), t.get("canonical_local"), *t.get("aliases", [])]
                if isinstance(v, str) and v.strip()
            )
        )
        for t in payload["emergent_signals"]["discovered_terms"][:5]
    ]
    a = payload["coverage"]["attempts"]
    counts = Counter(f"{x['provider']}/{x.get('error_code') or x['status']}" for x in a)
    return {
        "date": payload["now_context"]["iso_date"],
        "ring": payload["ring"],
        "status": payload["saturation_diagnosis"]["status"],
        "eligible_results": len(rows),
        "top": top,
        "terms": terms,
        "duplicate_groups": _duplicate_groups(
            payload["candidates"], rows, [] if raw else payload["filtered"]
        ),
        "semantic_or_exact_collapsed": payload["saturation_diagnosis"]["filtered_duplicate_count"],
        "pages_fetched": payload["coverage"]["pages_fetched"],
        "cache_hits": payload["coverage"]["cache_hits"],
        "elapsed_ms": payload["coverage"]["elapsed_ms"],
        "attempts": dict(sorted(counts.items())),
        "rejections": payload.get("next_hops", {}).get("rejections", {}),
    }


def score(case, arm) -> dict[str, tuple[int, int]]:
    live = case["temporality"] == "live_window"
    top = (arm or {}).get("top", [])[:8]
    date = (arm or {}).get("date")
    if date:
        dt.date.fromisoformat(date)
    flags = [_temporal(r, date) for r in top] if live else []
    dup_groups = (arm or {}).get("duplicate_groups", [])
    identified = sum(g["before"] - 1 for g in dup_groups)
    remaining = sum(max(0, g["after"] - 1) for g in dup_groups)
    return {
        "active_yield_at_8": (sum(a for a, _ in flags), 8 if live else 0),
        "expired_leak": (sum(e for _, e in flags), len(flags)),
        "repost_collapse": (identified - remaining, identified),
        "term_recall_at_5": term_recall(case.get("concepts", []), (arm or {}).get("terms", [])),
    }


def ratio(n: int, d: int) -> dict:
    return {"numerator": n, "denominator": d, "percent": round(100 * n / d, 2) if d else None}


def summarize(cases: list[dict], records: dict[str, dict]) -> dict:
    out = {}
    for arm in (*ARMS, "raw_ring0"):
        totals = {k: [0, 0] for k in METRICS}
        counts = Counter()
        for case in cases:
            observation = records[case["id"]][arm]
            for name, pair in score(case, observation).items():
                totals[name][0] += pair[0]
                totals[name][1] += pair[1]
            if observation is None:
                counts["errors"] += 1
            else:
                counts["nonempty"] += bool(observation["top"])
                counts["returned_at_8"] += len(observation["top"])
                counts["fetched"] += observation["pages_fetched"]
                counts["satisfied"] += observation["status"] == "satisfied"
                counts["attempts"] += sum(observation["attempts"].values())
        out[arm] = {
            **{k: ratio(*v) for k, v in totals.items()},
            **{
                k: counts[k]
                for k in ("errors", "nonempty", "returned_at_8", "fetched", "satisfied", "attempts")
            },
        }
    # Raw candidates have no term-inference stage; do not report its term recall.
    out["raw_ring0"].pop("term_recall_at_5")
    return out
