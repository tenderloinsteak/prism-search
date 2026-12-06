"""Record the HTTP responses that Layer 1 of the verify cost benchmark replays.

Usage:
    uv run python benchmarks/verify_cost/capture.py [--task ID ...]

For each task this script:
1. fetches every task URL once with Prism's browser headers (the page snapshot that
   the raw and Markdown arms read),
2. runs prism verify_urls live through a recording transport, which stores every
   request Prism makes, including registry and GitHub API enrichment,
3. checks the gold facts again and lists the facts whose live value changed.

Snapshots contain third-party page content. They stay local (see .gitignore).
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import datetime as dt
import gzip
import json
import sys
from typing import Any

import httpx
from common import (
    API_HEADERS,
    SNAPSHOT_DIR,
    github_gold,
    load_tasks,
    package_latest,
)

from prism_search.fetcher import DEFAULT_HEADERS
from prism_search.pipelines import verify
from prism_search.store import PrismStore

DROP_HEADERS = {"content-encoding", "content-length", "transfer-encoding", "connection"}


def original_url(request: httpx.Request) -> str:
    """Prism connects to the resolved IP and sends the name in Host; key by the name."""
    host = request.headers.get("host") or request.url.netloc.decode("ascii")
    return f"{request.url.scheme}://{host}{request.url.raw_path.decode('ascii')}"


class RecordingTransport(httpx.AsyncBaseTransport):
    def __init__(self) -> None:
        self.inner = httpx.AsyncHTTPTransport()
        self.entries: dict[str, dict[str, Any]] = {}

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        resp = await self.inner.handle_async_request(request)
        try:
            body = await resp.aread()
        finally:
            await resp.aclose()
        headers = [(k, v) for k, v in resp.headers.multi_items() if k.lower() not in DROP_HEADERS]
        self.entries[f"{request.method} {original_url(request)}"] = {
            "status": resp.status_code,
            "headers": headers,
            "body_b64": base64.b64encode(body).decode("ascii"),
        }
        return httpx.Response(resp.status_code, headers=headers, content=body, request=request)

    async def aclose(self) -> None:
        await self.inner.aclose()


async def capture_pages(urls: list[str]) -> dict[str, dict[str, Any]]:
    sem = asyncio.Semaphore(8)
    pages: dict[str, dict[str, Any]] = {}
    async with httpx.AsyncClient(
        headers=DEFAULT_HEADERS,
        timeout=httpx.Timeout(20.0, connect=8.0),
        follow_redirects=True,
        max_redirects=5,
        trust_env=False,
    ) as client:

        async def one(url: str) -> None:
            async with sem:
                try:
                    resp = await client.get(url)
                    pages[url] = {
                        "status": resp.status_code,
                        "final_url": str(resp.url),
                        "content_type": resp.headers.get("content-type", ""),
                        "body_b64": base64.b64encode(resp.content).decode("ascii"),
                    }
                except httpx.HTTPError as exc:
                    pages[url] = {"status": None, "error": type(exc).__name__}

        await asyncio.gather(*(one(u) for u in urls))
    return pages


async def capture_prism(task: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    recorder = RecordingTransport()
    async with httpx.AsyncClient(
        transport=recorder,
        headers=DEFAULT_HEADERS,
        timeout=httpx.Timeout(8.0, connect=4.0),
        follow_redirects=False,
        trust_env=False,
    ) as client:
        with PrismStore(ephemeral=True) as store:
            env = await verify.verify_urls(
                task["urls"],
                store=store,
                goal=task["goal"],
                expand_hubs=False,
                enrich_facts=True,
                time_budget_s=45.0,
                client=client,
            )
    live = env.model_dump(mode="json", exclude_none=True)
    return recorder.entries, live


def drift_check(task: dict[str, Any]) -> list[dict[str, Any]]:
    """Re-read every gold value; return facts whose live value differs from the task file."""
    changed = []
    with httpx.Client(headers=API_HEADERS, timeout=20.0, follow_redirects=True) as client:
        for fact in task["facts"]:
            source = fact["gold_source"]
            if source.endswith("registry API"):
                eco = source.split()[0]
                name = fact["question"].split(" of ", 1)[1].rsplit(" on ", 1)[0]
                now = package_latest(client, eco, name)
            elif source == "GitHub REST API":
                repo = fact["question"].split(" of ", 1)[1]
                gold = github_gold(repo) or {}
                key = "description" if fact["question"].startswith("Description") else "license"
                now = gold.get(key)
            else:
                continue
            if now != fact["value"]:
                changed.append({"id": fact["id"], "was": fact["value"], "now": now})
    return changed


async def main_async(task_ids: set[str]) -> int:
    SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
    tasks = [t for t in load_tasks() if not task_ids or t["id"] in task_ids]
    for task in tasks:
        started = dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        pages = await capture_pages(task["urls"])
        entries, live = await capture_prism(task)
        drift = drift_check(task)
        snapshot = {
            "task_id": task["id"],
            "captured_at": started,
            "pages": pages,
            "prism_requests": entries,
            "prism_live_coverage": live.get("coverage"),
            "drift": drift,
        }
        path = SNAPSHOT_DIR / f"{task['id']}.json.gz"
        with gzip.open(path, "wt", encoding="utf-8") as fh:
            json.dump(snapshot, fh)
        ok_pages = sum(1 for p in pages.values() if p.get("status") == 200)
        print(
            f"{task['id']}: pages 200={ok_pages}/{len(pages)}, prism requests={len(entries)}, "
            f"drifted facts={len(drift)} -> {path.name}",
            file=sys.stderr,
        )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task", action="append", default=[], help="task id; repeatable")
    args = parser.parse_args()
    return asyncio.run(main_async(set(args.task)))


if __name__ == "__main__":
    raise SystemExit(main())
