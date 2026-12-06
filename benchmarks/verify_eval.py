"""100-case cross-domain benchmark runner for prism-search / prism-verify.

Usage:
    uv run python benchmarks/verify_eval.py --offline
    uv run python benchmarks/verify_eval.py --live --sample 10 --seed 42
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import random
import statistics
import time
from pathlib import Path
from typing import Any

import httpx

from prism_search.embedder import PrismEmbedder
from prism_search.pipelines import frontier, verify
from prism_search.store import PrismStore

SUITE_PATH = Path(__file__).resolve().parent / "verify_suite_100.jsonl"


def _load_suite(path: Path = SUITE_PATH) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            cases.append(json.loads(line))
    return cases


def _build_json_ld(case: dict[str, Any]) -> dict[str, Any]:
    stype = case.get("expected_schema_type", "Article")
    key = case.get("expected_fact_key", "updated_at")
    node: dict[str, Any] = {
        "@context": "https://schema.org",
        "@type": stype,
        "headline": case["goal"],
        "dateModified": "2026-12-01",
    }
    if key == "price":
        cur = {"kr": "KRW", "jp": "JPY", "eu": "EUR"}.get(case["region"], "USD")
        node["offers"] = {
            "@type": "Offer",
            "price": 29000 if cur in {"KRW", "JPY"} else 29,
            "priceCurrency": cur,
            "availability": "https://schema.org/InStock",
        }
    elif key == "rating":
        node["aggregateRating"] = {
            "@type": "AggregateRating",
            "ratingValue": 4.8,
            "reviewCount": 142,
        }
    elif key == "availability":
        node["offers"] = {
            "@type": "Offer",
            "price": 699,
            "priceCurrency": "EUR",
            "availability": "https://schema.org/InStock",
        }
    elif key == "location":
        node["location"] = {"@type": "Place", "name": f"{case['region'].upper()} Center"}
    elif key == "author":
        node["author"] = {"@type": "Person", "name": "Editorial Board"}
    elif key == "software_version":
        node["softwareVersion"] = "2.4.1"
    return node


def _build_offline_pages(case: dict[str, Any]) -> dict[str, tuple[int, str]]:
    cid = case["id"]
    base = f"https://{cid}.example.org"
    hub_url = f"{base}/overview"
    on_topic_url = f"https://detail-{cid}.example.net/guide"
    off_topic_body_url = f"https://random-{cid}.example.net/promo-app"
    footer_map_url = f"https://maps-{cid}.example.net/directions"
    footer_policy_url = f"https://legal-{cid}.example.net/privacy"
    expired_url = f"{base}/old-2024"
    spa_url = f"{base}/interactive-portal"
    dup_url = f"https://mirror-{cid}.example.net/repost"

    ld_json = json.dumps(_build_json_ld(case), ensure_ascii=False)
    today = dt.datetime.now(dt.UTC).date()
    start = (today - dt.timedelta(days=30)).isoformat()
    end = (today + dt.timedelta(days=90)).isoformat()
    shared_text = (
        f"<p>{case['goal']} verified official details and rules.</p>"
        f"<p>Current effective window: {start} ~ {end}.</p>"
    )
    extra_links = "".join(
        f'<li><a href="https://ref-{i}-{cid}.example.net/item-{i}">External item {i}</a></li>'
        for i in range(4)
    )
    hub_html = (
        f"<html><head><title>{case['goal']}</title>"
        f'<script type="application/ld+json">{ld_json}</script></head>'
        "<body>"
        f'<nav><a href="{footer_policy_url}">Nav Policy</a></nav>'
        "<main>"
        f"<article><h1>{case['goal']}</h1>{shared_text}"
        f'<ul><li><a href="{on_topic_url}">{case["on_topic_anchor"]}</a></li>'
        f'<li><a href="{off_topic_body_url}">Install browser widget</a></li>'
        f"{extra_links}</ul>"
        "</article></main>"
        f'<footer><a href="{footer_map_url}">{case["off_topic_footer_anchor"]}</a>'
        f'<a href="{footer_policy_url}">Privacy</a></footer>'
        "</body></html>"
    )
    on_topic_html = (
        f"<html><head><title>{case['on_topic_anchor']}</title></head>"
        f"<body><main><article><h1>{case['on_topic_anchor']}</h1>"
        f"<p>{case['goal']} — full verified documentation and numbers.</p>"
        f"<p>Valid from {start} ~ {end}.</p></article></main></body></html>"
    )
    dup_html = (
        f"<html><head><title>Mirror: {case['goal']}</title></head>"
        f"<body><main><article>{shared_text}</article></main></body></html>"
    )
    expired_html = (
        f"<html><head><title>Archive {case['goal']}</title></head>"
        "<body><main><article>"
        f"<p>{case['goal']} ended. Application period: 2024-01-01 ~ 2024-02-01. "
        "Registrations are closed.</p></article></main></body></html>"
    )
    spa_html = (
        f"<html><head><title>{case['goal']} Portal</title></head><body>"
        + ("<!-- bundle -->" * 200)
        + "<div id='root'></div></body></html>"
    )
    off_html = (
        "<html><head><title>Unrelated Page</title></head>"
        "<body><main><article><p>Unrelated footer or widget destination.</p></article></main></body></html>"
    )
    return {
        hub_url: (200, hub_html),
        on_topic_url: (200, on_topic_html),
        off_topic_body_url: (200, off_html),
        footer_map_url: (200, off_html),
        footer_policy_url: (200, off_html),
        dup_url: (200, dup_html),
        expired_url: (200, expired_html),
        spa_url: (200, spa_html),
        **{f"https://ref-{i}-{cid}.example.net/item-{i}": (200, off_html) for i in range(4)},
    }


async def run_offline_eval(cases: list[dict[str, Any]]) -> dict[str, Any]:
    original_fetch = frontier.fetch_safe_document

    async def offline_fetch(url, **kwargs):
        return await original_fetch(url, resolve_dns=False, **kwargs)

    frontier.fetch_safe_document = offline_fetch
    embedder = PrismEmbedder(force_lexical=True)
    latencies_ms: list[float] = []
    crashes = 0
    chrome_link_leaks = 0
    off_topic_2hop_leaks = 0
    two_hop_total = 0
    two_hop_on_topic = 0
    schema_hits = 0
    expired_leaks = 0
    spa_detected = 0
    vertical_stats: dict[str, dict[str, int]] = {}

    try:
        for case in cases:
            cid = case["id"]
            base = f"https://{cid}.example.org"
            pages = _build_offline_pages(case)
            hub_url = f"{base}/overview"
            on_topic_url = f"https://detail-{cid}.example.net/guide"
            footer_map_url = f"https://maps-{cid}.example.net/directions"
            footer_policy_url = f"https://legal-{cid}.example.net/privacy"
            dup_url = f"https://mirror-{cid}.example.net/repost"
            expired_url = f"{base}/old-2024"
            spa_url = f"{base}/interactive-portal"
            off_topic_body_url = f"https://random-{cid}.example.net/promo-app"

            def handler(request: httpx.Request, *, _pages=pages) -> httpx.Response:
                status, body = _pages.get(str(request.url), (404, "not found"))
                return httpx.Response(status, text=body, headers={"content-type": "text/html"})

            vstat = vertical_stats.setdefault(case["vertical"], {"total": 0, "ok": 0})
            vstat["total"] += 1
            t0 = time.monotonic()
            try:
                with PrismStore(ephemeral=True) as store:
                    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                        env = await verify.verify_urls(
                            [hub_url, dup_url, expired_url, spa_url],
                            store=store,
                            embedder=embedder,
                            goal=case["goal"],
                            region=case["region"],
                            temporality="live_window",
                            must_be_active=True,
                            expand_hubs=True,
                            max_hub_children=6,
                            enrich_facts=False,
                            client=client,
                        )
                latencies_ms.append((time.monotonic() - t0) * 1000.0)
                result_urls = {r.final_url for r in env.results}
                if footer_map_url in result_urls or footer_policy_url in result_urls:
                    chrome_link_leaks += 1
                if off_topic_body_url in result_urls:
                    off_topic_2hop_leaks += 1
                hop1 = [r for r in env.results if r.hop == 1]
                two_hop_total += len(hop1)
                two_hop_on_topic += sum(1 for r in hop1 if r.final_url == on_topic_url)
                hub_res = next((r for r in env.results if r.final_url == hub_url), None)
                sf = hub_res.signals.structured_facts if hub_res else {}
                if (
                    sf.get("schema_type") == case["expected_schema_type"]
                    and case["expected_fact_key"] in sf
                ):
                    schema_hits += 1
                if expired_url in result_urls:
                    expired_leaks += 1
                if any(
                    b["url"] == spa_url and b["code"] == "JS_REQUIRED"
                    for b in env.next_hops["needs_browser"]
                ):
                    spa_detected += 1
                vstat["ok"] += int(
                    hub_res is not None
                    and on_topic_url in result_urls
                    and expired_url not in result_urls
                )
            except Exception as exc:  # noqa: BLE001
                crashes += 1
                print(f"CRASH {cid}: {type(exc).__name__}: {exc}")
    finally:
        frontier.fetch_safe_document = original_fetch

    return {
        "mode": "offline",
        "cases_total": len(cases),
        "verticals": len(vertical_stats),
        "crashes": crashes,
        "chrome_link_leaks": chrome_link_leaks,
        "off_topic_2hop_leaks": off_topic_2hop_leaks,
        "two_hop_on_topic": two_hop_on_topic,
        "two_hop_total": two_hop_total,
        "two_hop_precision": round(two_hop_on_topic / two_hop_total, 4) if two_hop_total else 0.0,
        "schema_fact_hits": schema_hits,
        "schema_fact_recall": round(schema_hits / len(cases), 4) if cases else 0.0,
        "expired_leaks": expired_leaks,
        "spa_detected": spa_detected,
        "spa_detection_rate": round(spa_detected / len(cases), 4) if cases else 0.0,
        "p50_ms": round(statistics.median(latencies_ms), 1) if latencies_ms else 0.0,
        "p95_ms": round(sorted(latencies_ms)[max(0, int(len(latencies_ms) * 0.95) - 1)], 1)
        if latencies_ms
        else 0.0,
    }


async def run_live_sample(cases: list[dict[str, Any]], *, sample: int, seed: int) -> dict[str, Any]:
    rng = random.Random(seed)
    chosen = rng.sample(cases, min(sample, len(cases)))
    embedder = PrismEmbedder(force_lexical=True)
    rows: list[dict[str, Any]] = []
    crashes = 0
    schema_hits = 0
    with PrismStore(ephemeral=True) as store:
        for case in chosen:
            t0 = time.monotonic()
            try:
                temp = case["temporality"]
                if temp == "fuzzy_vocab":
                    temp = "evergreen"
                search_env = await frontier.search_frontier(
                    case["goal"],
                    store=store,
                    embedder=embedder,
                    region=case["region"],
                    temporality=temp,
                    must_be_active=(temp == "live_window"),
                    target_yield=6,
                    time_budget_s=6.0,
                )
                seed_urls = [r.final_url for r in search_env.results[:6]]
                if not seed_urls:
                    rows.append(
                        {
                            "id": case["id"],
                            "vertical": case["vertical"],
                            "verified": 0,
                            "hop1": 0,
                            "schema": 0,
                            "ms": int((time.monotonic() - t0) * 1000),
                        }
                    )
                    continue
                ver_env = await verify.verify_urls(
                    seed_urls,
                    store=store,
                    embedder=embedder,
                    goal=case["goal"],
                    region=case["region"],
                    temporality=temp,
                    must_be_active=(temp == "live_window"),
                    expand_hubs=True,
                    max_hub_children=4,
                    time_budget_s=10.0,
                )
                sf_count = sum(1 for r in ver_env.results if r.signals.structured_facts)
                schema_hits += int(sf_count > 0)
                hop1 = sum(1 for r in ver_env.results if r.hop == 1)
                rows.append(
                    {
                        "id": case["id"],
                        "vertical": case["vertical"],
                        "verified": len(ver_env.results),
                        "hop1": hop1,
                        "schema": sf_count,
                        "needs_browser": len(ver_env.next_hops.get("needs_browser") or []),
                        "ms": int((time.monotonic() - t0) * 1000),
                    }
                )
            except Exception as exc:  # noqa: BLE001
                crashes += 1
                rows.append(
                    {"id": case["id"], "vertical": case["vertical"], "error": type(exc).__name__}
                )
    return {
        "mode": "live_sample",
        "seed": seed,
        "sample": len(chosen),
        "crashes": crashes,
        "cases_with_verified_results": sum(1 for r in rows if r.get("verified", 0) > 0),
        "cases_with_schema_facts": schema_hits,
        "rows": rows,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="100-case cross-domain evaluator for Prism")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--offline", action="store_true", help="run 100 offline cross-domain fixtures"
    )
    mode.add_argument(
        "--live", action="store_true", help="run a random live sample across verticals"
    )
    parser.add_argument("--sample", type=int, default=10, help="live random sample size")
    parser.add_argument("--seed", type=int, default=42, help="random seed for --live")
    args = parser.parse_args()
    cases = _load_suite()
    if args.offline:
        report = asyncio.run(run_offline_eval(cases))
    else:
        report = asyncio.run(run_live_sample(cases, sample=args.sample, seed=args.seed))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if not args.offline:
        return int(report["crashes"] > 0)
    return int(
        report["crashes"] > 0
        or report["chrome_link_leaks"] > 0
        or report["off_topic_2hop_leaks"] > 0
        or report["two_hop_precision"] != 1.0
        or report["two_hop_on_topic"] < len(cases) - 1
        or report["schema_fact_hits"] != len(cases)
        or report["spa_detected"] != len(cases)
        or report["expired_leaks"] > 0
    )


if __name__ == "__main__":
    raise SystemExit(main())
