"""Layer 1 of the verify cost benchmark: compare tool outputs on recorded snapshots.

Usage:
    uv run --with tiktoken --with markdownify python benchmarks/verify_cost/layer1.py

Reads tasks.jsonl and snapshots/<task>.json.gz (from capture.py). Makes no network
request except a one-time tiktoken encoding download. Writes results/layer1.json and
results/layer1.md.

Arms (one output per task, as an agent would receive it):
  raw         raw HTML of every page (reference only, not a baseline)
  md_full     whole page converted to Markdown (scripts and styles removed)
  md          main-content extraction to Markdown (trafilatura)
  md5k        md truncated to 5,000 characters per URL
  prism_mcp   the verify_urls MCP response text with the verify profile defaults
  prism_table the prism-verify table rendered from the same envelope

Diagnostic arm (not a shipped output):
  prism_mcp_nolinks  prism_mcp without signals.outbound_links and signals.link_anchors
"""

from __future__ import annotations

import asyncio
import base64
import gzip
import json
import re
import statistics
import sys
from typing import Any

import httpx
import tiktoken
import trafilatura
from bs4 import BeautifulSoup
from capture import original_url
from common import RESULTS_DIR, SNAPSHOT_DIR, fact_present, load_tasks, norm_url
from markdownify import markdownify

import prism_search.fetcher as fetcher_mod
from prism_search.cli import _format_verify_table
from prism_search.security import public_destination
from prism_search.store import PrismStore
from prism_search.tools import VERIFY_PROFILE_DEFAULTS

ARMS = ("raw", "md_full", "md", "md5k", "prism_mcp", "prism_table", "prism_mcp_nolinks")
LINK_FIELDS = ("outbound_links", "link_anchors")
BASELINE = "md5k"
MD_LIMIT = 5000
ENC = tiktoken.get_encoding("o200k_base")


# --- replay -----------------------------------------------------------------------


class ReplayTransport(httpx.AsyncBaseTransport):
    def __init__(self, entries: dict[str, dict[str, Any]]) -> None:
        self.entries = entries
        self.misses: list[str] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        key = f"{request.method} {original_url(request)}"
        entry = self.entries.get(key)
        if entry is None:
            self.misses.append(key)
            return httpx.Response(404, text="replay miss", request=request)
        return httpx.Response(
            entry["status"],
            headers=entry["headers"],
            content=base64.b64decode(entry["body_b64"]),
            request=request,
        )


def _no_dns(url: str, *, resolve_dns: bool = True) -> tuple[str, str | None]:
    # Replay must not resolve names; the SSRF checks on the URL itself still run.
    return public_destination(url, resolve_dns=False)


async def replay_prism(task: dict[str, Any], snapshot: dict[str, Any]) -> tuple[dict, list[str]]:
    from prism_search.pipelines import verify

    transport = ReplayTransport(snapshot["prism_requests"])
    fetcher_mod.public_destination = _no_dns
    async with httpx.AsyncClient(
        transport=transport,
        headers=fetcher_mod.DEFAULT_HEADERS,
        follow_redirects=False,
        trust_env=False,
    ) as client:
        with PrismStore(ephemeral=True) as store:
            env = await verify.verify_urls(
                task["urls"],
                store=store,
                goal=task["goal"],
                enrich_facts=True,
                client=client,
                **VERIFY_PROFILE_DEFAULTS,
            )
    return env.model_dump(mode="json", exclude_none=True), transport.misses


# --- page arms ----------------------------------------------------------------------


def _html(page: dict[str, Any]) -> str:
    raw = base64.b64decode(page.get("body_b64") or "")
    return raw.decode("utf-8", errors="replace")


def _fetch_tool_text(url: str, page: dict[str, Any], content: str) -> str:
    """Wrap content the way a generic fetch tool reports one URL."""
    if page.get("status") != 200:
        reason = page.get("status") or page.get("error") or "error"
        return f"Failed to fetch {url}: {reason}"
    return f"Contents of {url}:\n{content}"


def _md_full(html: str) -> str:
    soup = BeautifulSoup(html, "lxml")
    for tag in soup(["script", "style", "noscript", "svg", "template"]):
        tag.decompose()
    return re.sub(r"\n{3,}", "\n\n", markdownify(str(soup), heading_style="ATX")).strip()


def _md_main(html: str, url: str) -> str:
    return (
        trafilatura.extract(
            html, url=url, output_format="markdown", include_tables=True, include_links=False
        )
        or ""
    )


def page_arms(task: dict[str, Any], snapshot: dict[str, Any]) -> dict[str, dict[str, str]]:
    """Per arm, per task URL: the text that the arm puts into context for that URL."""
    out: dict[str, dict[str, str]] = {arm: {} for arm in ("raw", "md_full", "md", "md5k")}
    for url in task["urls"]:
        page = snapshot["pages"].get(url, {"status": None, "error": "not captured"})
        html = _html(page) if page.get("status") == 200 else ""
        final = page.get("final_url") or url
        main = _md_main(html, final) if html else ""
        out["raw"][url] = _fetch_tool_text(url, page, html)
        out["md_full"][url] = _fetch_tool_text(url, page, _md_full(html) if html else "")
        out["md"][url] = _fetch_tool_text(url, page, main)
        out["md5k"][url] = _fetch_tool_text(url, page, main[:MD_LIMIT])
    return out


# --- Prism arms and attribution ----------------------------------------------------


def _flatten(value: Any) -> str:
    if isinstance(value, dict):
        return " | ".join(_flatten(v) for v in value.values())
    if isinstance(value, list):
        return " | ".join(_flatten(v) for v in value)
    return "" if value is None else str(value)


def _url_keys(task_url: str, snapshot: dict[str, Any]) -> set[str]:
    page = snapshot["pages"].get(task_url) or {}
    return {norm_url(task_url), norm_url(page.get("final_url") or task_url)}


def prism_segments(
    task: dict[str, Any], snapshot: dict[str, Any], env: dict[str, Any], table: str
) -> tuple[dict[str, str], dict[str, str]]:
    rows: list[tuple[set[str], str]] = []
    for item in env.get("results") or []:
        keys = {norm_url(u) for u in (item.get("url"), item.get("final_url")) if u}
        rows.append((keys, _flatten(item)))
    hops = env.get("next_hops") or {}
    for name in ("redirects", "failed", "needs_browser", "expired"):
        for row in hops.get(name) or []:
            if not isinstance(row, dict):
                continue
            keys = {
                norm_url(row[k])
                for k in ("url", "from_url", "to_url")
                if isinstance(row.get(k), str)
            }
            rows.append((keys, _flatten(row)))

    table_rows: list[tuple[set[str], str]] = []
    for line in table.splitlines():
        found = re.findall(r"\]\((https?://[^)\s]+)\)", line) or re.findall(
            r"https?://[^\s)\]|]+", line
        )
        if found:
            table_rows.append(({norm_url(u) for u in found}, line))

    mcp_seg: dict[str, str] = {}
    table_seg: dict[str, str] = {}
    for url in task["urls"]:
        keys = _url_keys(url, snapshot)
        mcp_seg[url] = " || ".join(text for k, text in rows if k & keys)
        table_seg[url] = "\n".join(text for k, text in table_rows if k & keys)
    return mcp_seg, table_seg


# --- scoring --------------------------------------------------------------------------


def tokens(text: str) -> int:
    return len(ENC.encode(text, disallowed_special=()))


def score(
    task: dict[str, Any], segments: dict[str, str], whole_text: str, match_text: str, drift: set
) -> dict[str, Any]:
    facts = [f for f in task["facts"] if f["id"] not in drift]
    attributed = [
        f["id"] for f in facts if fact_present(f["pattern"], segments.get(f["source_url"], ""))
    ]
    anywhere = [f["id"] for f in facts if fact_present(f["pattern"], match_text)]
    toks = tokens(whole_text)
    return {
        "bytes": len(whole_text.encode("utf-8")),
        "tokens": toks,
        "facts": len(facts),
        "found": len(attributed),
        "found_anywhere": len(anywhere),
        "recall": len(attributed) / len(facts) if facts else None,
        "tokens_per_found": toks / len(attributed) if attributed else None,
        "missed": [f["id"] for f in facts if f["id"] not in attributed],
    }


async def run_task(task: dict[str, Any]) -> dict[str, Any]:
    path = SNAPSHOT_DIR / f"{task['id']}.json.gz"
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        snapshot = json.load(fh)
    drift = {d["id"] for d in snapshot.get("drift") or []}
    arms_out: dict[str, Any] = {}

    for arm, per_url in page_arms(task, snapshot).items():
        whole = "\n\n".join(per_url[u] for u in task["urls"])
        arms_out[arm] = score(task, per_url, whole, whole, drift)

    env, misses = await replay_prism(task, snapshot)
    mcp_text = json.dumps(env, ensure_ascii=False)
    table = _format_verify_table(env)
    mcp_seg, table_seg = prism_segments(task, snapshot, env, table)
    arms_out["prism_mcp"] = score(task, mcp_seg, mcp_text, _flatten(env), drift)
    arms_out["prism_table"] = score(task, table_seg, table, table, drift)

    slim = json.loads(mcp_text)
    for item in slim.get("results") or []:
        for field in LINK_FIELDS:
            (item.get("signals") or {}).pop(field, None)
    slim_seg, _ = prism_segments(task, snapshot, slim, table)
    arms_out["prism_mcp_nolinks"] = score(
        task, slim_seg, json.dumps(slim, ensure_ascii=False), _flatten(slim), drift
    )

    cov = env.get("coverage") or {}
    hops = env.get("next_hops") or {}
    return {
        "task_id": task["id"],
        "category": task["category"],
        "batch_size": task["batch_size"],
        "captured_at": snapshot["captured_at"],
        "drifted_facts": sorted(drift),
        "pages_status_200": sum(1 for p in snapshot["pages"].values() if p.get("status") == 200),
        "prism": {
            "replay_misses": misses,
            "deadline_reached": hops.get("deadline_reached"),
            "elapsed_ms": cov.get("elapsed_ms"),
            "scoring_mode": cov.get("scoring_mode"),
            "results": len(env.get("results") or []),
            "failed": len(hops.get("failed") or []),
            "needs_browser": len(hops.get("needs_browser") or []),
        },
        "arms": arms_out,
    }


# --- report ---------------------------------------------------------------------------


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    summary: dict[str, Any] = {}
    for arm in ARMS:
        toks = sum(r["arms"][arm]["tokens"] for r in rows)
        found = sum(r["arms"][arm]["found"] for r in rows)
        facts = sum(r["arms"][arm]["facts"] for r in rows)
        ratios = [
            r["arms"][arm]["tokens"] / r["arms"][BASELINE]["tokens"]
            for r in rows
            if r["arms"][BASELINE]["tokens"]
        ]
        summary[arm] = {
            "tokens": toks,
            "found": found,
            "facts": facts,
            "recall": found / facts if facts else None,
            "tokens_per_found": toks / found if found else None,
            "median_token_ratio_vs_md5k": statistics.median(ratios) if ratios else None,
        }
    return summary


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{100 * x:.0f}%"


def _num(x: float | None, digits: int = 0) -> str:
    return "n/a" if x is None else f"{x:,.{digits}f}"


def render_report(rows: list[dict[str, Any]], summary: dict[str, Any]) -> str:
    lines = [
        "# Verify cost benchmark — Layer 1 results",
        "",
        "Tool output only, replayed from local snapshots. Tokens use the o200k_base tokenizer.",
        "Recall counts a fact when its gold pattern appears in the text attributed to its source URL.",
        "These categories are API-backed: Prism enriches them from the same registry and GitHub APIs",
        "that supply the gold facts. The result is an upper bound for Prism, not a general result.",
        "`prism_mcp_nolinks` is a what-if arm: the MCP response without per-result link lists.",
        "It drops every link list; Prism 0.3.0 keeps three links per class.",
        "",
        "## All tasks",
        "",
        "| Arm | Tokens | Facts found | Recall | Tokens per found fact | Median token ratio vs md5k |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for arm in ARMS:
        s = summary[arm]
        lines.append(
            f"| {arm} | {_num(s['tokens'])} | {s['found']}/{s['facts']} | {_pct(s['recall'])} | "
            f"{_num(s['tokens_per_found'])} | {_num(s['median_token_ratio_vs_md5k'], 2)} |"
        )
    lines += [
        "",
        "## Per task",
        "",
        "| Task | URLs | Pages 200 | Arm | Tokens | Found | Found anywhere | Recall |",
        "|---|---:|---:|---|---:|---:|---:|---:|",
    ]
    for r in rows:
        for arm in ARMS:
            a = r["arms"][arm]
            lines.append(
                f"| {r['task_id']} | {r['batch_size']} | {r['pages_status_200']} | {arm} | "
                f"{_num(a['tokens'])} | {a['found']}/{a['facts']} | {a['found_anywhere']} | "
                f"{_pct(a['recall'])} |"
            )
    lines += ["", "## Prism replay diagnostics", ""]
    lines += [
        "| Task | Results | Failed | Needs browser | Deadline reached | Elapsed ms | Replay misses |",
        "|---|---:|---:|---:|---|---:|---:|",
    ]
    for r in rows:
        p = r["prism"]
        lines.append(
            f"| {r['task_id']} | {p['results']} | {p['failed']} | {p['needs_browser']} | "
            f"{p['deadline_reached']} | {p['elapsed_ms']} | {len(p['replay_misses'])} |"
        )
    drifted = {r["task_id"]: r["drifted_facts"] for r in rows if r["drifted_facts"]}
    lines += ["", f"Drifted facts excluded: {drifted or 'none'}.", ""]
    return "\n".join(lines)


async def main_async() -> int:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    rows = []
    for task in load_tasks():
        if not (SNAPSHOT_DIR / f"{task['id']}.json.gz").exists():
            print(f"skip {task['id']}: no snapshot", file=sys.stderr)
            continue
        rows.append(await run_task(task))
        print(f"done {task['id']}", file=sys.stderr)
    summary = summarize(rows)
    (RESULTS_DIR / "layer1.json").write_text(
        json.dumps({"summary": summary, "tasks": rows}, indent=2), encoding="utf-8"
    )
    (RESULTS_DIR / "layer1.md").write_text(render_report(rows, summary), encoding="utf-8")
    print(render_report(rows, summary).split("## Per task")[0])
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main_async()))
