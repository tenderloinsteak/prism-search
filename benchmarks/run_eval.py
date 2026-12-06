"""Collect paired, anonymous live search observations or replay their metrics offline."""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import hashlib
import json
import os
import platform
import re
import sys
import tempfile
from collections import Counter
from pathlib import Path

from metrics import ARMS, METRICS, capture, fingerprint, score, summarize

HERE = Path(__file__).resolve().parent
RETRIEVAL_FIELDS = ("goal", "region", "langs", "temporality", "authority", "discovery_mode")
PROTOCOL = 1


def read_suite(path: Path) -> list[dict]:
    cases = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    ids = set()
    for c in cases:
        if not re.fullmatch(r"[a-z0-9-]+", c["id"]) or c["id"] in ids:
            raise ValueError("Cases must have unique, URL-safe IDs")
        ids.add(c["id"])
        for k in RETRIEVAL_FIELDS:
            if not c[k]:
                raise ValueError(f"{c['id']} has empty {k}")
        if any(
            not isinstance(x, list) or not x or not all(isinstance(a, str) and a.strip() for a in x)
            for x in c.get("concepts", [])
        ):
            raise ValueError(f"{c['id']} has invalid named concept aliases")
    if not ids:
        raise ValueError("No cases")
    return cases


def atomic_json(path, obj, *, indent=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", dir=path.parent, delete=False, encoding="utf8"
    ) as tmp:
        tmp.write(
            json.dumps(
                obj, ensure_ascii=False, indent=indent, separators=None if indent else (",", ":")
            )
            + "\n"
        )
    Path(tmp.name).replace(path)


def arguments(case):
    # This is the only transformation from a case into a search request. Gold stays in metrics.
    return {
        **{k: case[k] for k in RETRIEVAL_FIELDS},
        "queries": [case["goal"]],
        "auto_rings": 0,
        "target_yield": 8,
        "must_be_active": case["temporality"] == "live_window",
    }


def widening(out, goal):
    """One adaptive follow-up. If no evidence can steer it, shorten the original user query."""
    from prism_search.signals import content_terms

    if out.saturation_diagnosis.status == "satisfied":
        return None
    signals = out.emergent_signals
    if signals.discovered_terms:
        return {"strategy": "deepen_terms"}
    if signals.discovered_hubs:
        return {"strategy": "mine_hubs"}
    if signals.emergent_phrases or out.next_hops["pending_urls"]:
        return {"strategy": "widen_adjacent"}
    words = [w for w in re.findall(r"[^\W_]+", goal) if content_terms(w)]
    if len(words) <= 1:
        return None
    # Keep the four longest user-supplied content words in their original order.
    indexes = sorted(sorted(range(len(words)), key=lambda i: -len(words[i]))[:4])
    query = " ".join(words[i] for i in indexes)
    return (
        {"strategy": "widen_adjacent", "next_queries": [query]}
        if query.casefold() != goal.casefold()
        else None
    )


async def run_case(case, shared_health, embedder):
    from prism_search.pipelines.frontier import expand_frontier, search_frontier
    from prism_search.store import PrismStore

    class CaseStore(PrismStore):
        # Provider backoff applies to the whole run. Documents and frontiers are isolated.
        def is_benched(self, provider):
            return shared_health.is_benched(provider)

        def record_success(self, provider):
            shared_health.record_success(provider)

        def record_failure(self, provider, error_code, **details):
            shared_health.record_failure(provider, error_code, **details)

    record = {
        "raw_ring0": None,
        "id": case["id"],
        "case_digest": fingerprint(case),
        "single_shot": None,
        "progressive": None,
    }
    with CaseStore(ephemeral=True) as store:
        args = {"store": store, "embedder": embedder}
        try:
            first = await search_frontier(**arguments(case), **args)
            baseline = store.get_evidence(first.evidence_id)["payload"]
            record["single_shot"] = capture(baseline)
            raw = capture(baseline, raw=True)
            record["raw_ring0"] = {k: raw[k] for k in ("date", "top", "duplicate_groups")}
            options = widening(first, case["goal"])
            if options is None:
                record["action"] = "stop"
                record["progressive"] = record["single_shot"]
            else:
                record["action"] = (
                    options["strategy"] if "next_queries" not in options else "shorten_goal"
                )
                next_ring = await expand_frontier(first.frontier_id, **args, **options)
                record["progressive"] = capture(
                    store.get_evidence(next_ring.evidence_id)["payload"]
                )
        except Exception as exc:
            # Fixed exception class/error code only; exception text may contain private network details.
            record["error"] = str(getattr(exc, "code", type(exc).__name__))
    return record


def compact(record):
    if record["progressive"] is not None and record["progressive"] == record["single_shot"]:
        return {**record, "progressive": "same_as_single_shot"}
    return record


def replay(cases, observations):
    if observations.get("protocol") != PROTOCOL or observations.get("suite_digest") != fingerprint(
        cases
    ):
        raise ValueError("Observation protocol or suite fingerprint mismatch")
    rows = observations["cases"]
    records = {r["id"]: dict(r) for r in rows}
    if len(records) != len(rows) or set(records) != {c["id"] for c in cases}:
        raise ValueError("Observation IDs do not match the suite")
    for case in cases:
        r = records[case["id"]]
        if r["case_digest"] != fingerprint(case):
            raise ValueError(f"Case changed: {case['id']}")
        if r["raw_ring0"] is not None:
            r["raw_ring0"] = {**r["single_shot"], **r["raw_ring0"]}
        if r["progressive"] == "same_as_single_shot":
            r["progressive"] = r["single_shot"]
    return records


def load_embedder(scoring):
    """Share one scorer across cases. Neural mode never downloads during a run."""
    from prism_search.embedder import PrismEmbedder

    if scoring == "lexical":
        return PrismEmbedder(force_lexical=True), "lexical_fallback"
    embedder = PrismEmbedder(auto_download=False)
    if not embedder._load_onnx_sync(local_files_only=True):
        raise SystemExit(
            "Neural scoring needs a cached model. Run: "
            "uv run --extra neural prism-search setup --model-only"
        )
    return embedder, "onnx:" + embedder.model_id


async def live(cases, jobs, checkpoint, scoring="lexical"):
    from importlib.metadata import version

    for key in (
        "NAVER_CLIENT_ID",
        "NAVER_CLIENT_SECRET",
        "GH_TOKEN",
        "GITHUB_TOKEN",
        "PRISM_SEARXNG_URL",
    ):
        os.environ.pop(key, None)
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        os.environ.pop(key, None)
    os.environ["PRISM_AUTO_DOWNLOAD_MODEL"] = "false"
    os.environ.pop("PRISM_FORCE_LEXICAL", None)
    embedder, scorer = load_embedder(scoring)
    started = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    stamp = fingerprint(cases)
    sources = HERE.parent / "src" / "prism_search"
    engine_version = fingerprint(
        {
            str(p.relative_to(sources)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(sources.rglob("*"))
            if p.suffix in {".py", ".yaml"}
        }
    )
    # Exclusive capture identity prevents mixing samples from different runs/suites.
    checkpoint.mkdir(parents=True, exist_ok=True)
    manifest = checkpoint / "manifest.json"
    if manifest.exists():
        metadata = json.loads(manifest.read_text())
        if (
            metadata["suite_digest"] != stamp
            or metadata["protocol"] != PROTOCOL
            or metadata["jobs"] != jobs
            or metadata["engine_digest"] != engine_version
            or metadata.get("scoring") != scorer
        ):
            raise ValueError(
                "Checkpoint belongs to a different suite, protocol, concurrency or scorer"
            )
    else:
        metadata = {
            "protocol": PROTOCOL,
            "suite_digest": stamp,
            "engine_digest": engine_version,
            "started_utc": started,
            "jobs": jobs,
            "python": platform.python_version(),
            "prism_version": version("prism-search"),
            "scoring": scorer,
            "provider_auth": "anonymous",
            "max_extra_rings": 1,
        }
        atomic_json(manifest, metadata)
    gate = asyncio.Semaphore(jobs)

    async def collect(case):
        async with gate:
            dest = checkpoint / (case["id"] + ".json")
            if dest.exists():
                record = json.loads(dest.read_text())
                if record["case_digest"] != fingerprint(case):
                    raise ValueError("Checkpoint case fingerprint mismatch")
                return record
            record = compact(await run_case(case, shared_health, embedder))
            atomic_json(dest, record)
            print(f"{case['id']}  {record.get('action', 'error')}", file=sys.stderr, flush=True)
            return record

    from prism_search.store import PrismStore

    with PrismStore(checkpoint / "provider-health.sqlite") as shared_health:
        rows = await asyncio.gather(*(collect(c) for c in cases))
    return {
        **metadata,
        "finished_utc": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        "cases": rows,
    }


def render(cases, observations, records):
    totals = summarize(cases, records)
    labels = {
        "active_yield_at_8": "Active-Yield@8",
        "expired_leak": "Expired leak",
        "repost_collapse": "Repost collapse (exact copies)",
        "term_recall_at_5": "Term Recall@5",
    }

    def fmt(d):
        return (
            f"{d['numerator']}/{d['denominator']} ({d['percent']:.2f}%)"
            if d["denominator"]
            else "N/A (0 eligible)"
        )

    lines = [
        "# Paired multilingual benchmark",
        "",
        f"Collected from {observations['started_utc']} to {observations['finished_utc']} with anonymous providers and the `{observations.get('scoring', 'lexical_fallback')}` scorer. See [the protocol](../README.md) for definitions and limits.",
        "",
        "| Metric | Single shot | Progressive |",
        "|---|---:|---:|",
    ]
    for key in METRICS:
        lines.append(
            "| " + labels[key] + " | " + " | ".join(fmt(totals[a][key]) for a in ARMS) + " |"
        )
    lines.extend(["", "| Coverage | Single shot | Progressive |", "|---|---:|---:|"])
    for key, name in (
        ("nonempty", "Cases returning a result"),
        ("returned_at_8", "Returned items at 8"),
        ("fetched", "Documents fetched"),
        ("attempts", "Provider attempts"),
        ("satisfied", "Cases meeting saturation"),
        ("errors", "Case-level exceptions"),
    ):
        lines.append(f"| {name} | {totals[ARMS[0]][key]} | {totals[ARMS[1]][key]} |")
    lines.extend(
        [
            "",
            "### Raw Ring 0 ablation",
            "",
            "These are the first eight successfully fetched candidates in completion order, before relevance, temporal, ranking, and repost filters. Repost suppression uses the entire raw candidate pool. This comparison shares the same upstream requests.",
            "",
            "| Metric | Raw Ring 0 | Postprocessed Ring 0 |",
            "|---|---:|---:|",
        ]
    )
    for key in METRICS[:3]:
        lines.append(
            f"| {labels[key]} | {fmt(totals['raw_ring0'][key])} | {fmt(totals['single_shot'][key])} |"
        )
    actions = Counter(r.get("action", "error") for r in records.values())
    lines.extend(
        [
            "",
            "Expansion decisions across the suite: "
            + ", ".join(f"{k} {v}" for k, v in sorted(actions.items()))
            + ".",
            "",
            "Per-case cells show the numerator/denominator for each applicable metric, ordered as single shot → progressive. A dash means neither arm has a denominator. The exact observations are available in [observations.json](observations.json).",
            "",
            "| Case | Top 8 count | Active slots | Expired items | Copies collapsed | Concepts found |",
            "|---|---:|---:|---:|---:|---:|",
        ]
    )
    for c in cases:
        pair = [records[c["id"]][a] for a in ARMS]
        scores = [score(c, arm) for arm in pair]
        fields = []
        for k in METRICS:
            pairs = [s[k] for s in scores]
            fields.append(
                " → ".join(f"{n}/{d}" if d else "—" for n, d in pairs)
                if any(d for n, d in pairs)
                else "—"
            )
        top = " → ".join(str(len((arm or {}).get("top", []))) for arm in pair)
        lines.append("| " + " | ".join([c["id"], top, *fields]) + " |")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--live", action="store_true")
    group.add_argument("--replay", type=Path, metavar="OBSERVATIONS")
    parser.add_argument("--suite", type=Path, default=HERE / "eval_suite.jsonl")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--jobs", type=int, choices=range(1, 5), default=2)
    parser.add_argument("--checkpoint", type=Path)
    parser.add_argument(
        "--scoring",
        choices=("lexical", "neural"),
        default="lexical",
        help="neural needs the optional model cache (prism-search setup --model-only)",
    )
    args = parser.parse_args()
    cases = read_suite(args.suite)
    if args.live:
        with tempfile.TemporaryDirectory() as tmp:
            observations = asyncio.run(
                live(cases, args.jobs, args.checkpoint or Path(tmp), args.scoring)
            )
    else:
        observations = json.loads(args.replay.read_text())
    records = replay(cases, observations)
    args.output.mkdir(parents=True, exist_ok=True)
    if args.live:
        atomic_json(args.output / "observations.json", observations)
    atomic_json(args.output / "summary.json", summarize(cases, records), indent=2)
    (args.output / "report.md").write_text(render(cases, observations, records), encoding="utf8")


if __name__ == "__main__":
    main()
