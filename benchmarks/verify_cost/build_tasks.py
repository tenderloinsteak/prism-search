"""Build tasks.jsonl for the API-backed categories of the verify cost benchmark.

Usage:
    uv run python benchmarks/verify_cost/build_tasks.py [--out PATH]

Gold facts come from PyPI, npm, crates.io and the GitHub REST API (through the
authenticated gh CLI). Prism is not used to build any gold fact.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

import httpx
from common import (
    API_HEADERS,
    LICENSE_PATTERNS,
    TASKS_PATH,
    github_gold,
    load_seeds,
    load_tasks,
    package_latest,
    package_page_url,
    phrase_pattern,
    version_pattern,
)

SIZES = (5, 15, 30)


def _now() -> str:
    return dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def build_package_tasks(seeds: dict, client: httpx.Client) -> list[dict]:
    cfg = seeds["packages"]
    pools = {eco: list(cfg[eco]) for eco in ("pypi", "npm", "crates")}
    tasks = []
    for size in SIZES:
        counts = dict(zip(("pypi", "npm", "crates"), cfg["split"][str(size)], strict=True))
        urls: list[str] = []
        facts: list[dict] = []
        for eco, want in counts.items():
            taken = 0
            while taken < want:
                if not pools[eco]:
                    sys.exit(f"seed pool for {eco} ran out while building size {size}")
                name = pools[eco].pop(0)
                version = package_latest(client, eco, name)
                if not version:
                    print(f"skip {eco}:{name} (no version)", file=sys.stderr)
                    continue
                url = package_page_url(eco, name)
                urls.append(url)
                facts.append(
                    {
                        "id": f"f{len(facts) + 1}",
                        "question": f"Latest version of {name} on {eco}",
                        "value": version,
                        "pattern": version_pattern(version),
                        "source_url": url,
                        "gold_source": f"{eco} registry API",
                        "trap": False,
                        "captured_at": _now(),
                    }
                )
                taken += 1
        tasks.append(
            {
                "id": f"pkg-{size:02d}",
                "category": "package_registries",
                "batch_size": size,
                "goal": cfg["goal"],
                "urls": urls,
                "facts": facts,
            }
        )
    return tasks


def build_github_tasks(seeds: dict) -> list[dict]:
    cfg = seeds["github"]
    allowed = set(cfg["allowed_licenses"])
    pool = list(cfg["repos"])
    tasks = []
    for size in SIZES:
        urls: list[str] = []
        facts: list[dict] = []
        while len(urls) < size:
            if not pool:
                sys.exit(f"GitHub seed pool ran out while building size {size}")
            repo = pool.pop(0)
            gold = github_gold(repo)
            if (
                not gold
                or gold["private"]
                or gold["archived"]
                or gold["license"] not in allowed
                or len(gold["description"].split()) < 3
            ):
                print(f"skip github:{repo} ({gold and gold['license']})", file=sys.stderr)
                continue
            url = f"https://github.com/{gold['full_name']}"
            urls.append(url)
            for kind, value, pattern in (
                ("license", gold["license"], LICENSE_PATTERNS[gold["license"]]),
                ("description", gold["description"], phrase_pattern(gold["description"])),
            ):
                facts.append(
                    {
                        "id": f"f{len(facts) + 1}",
                        "question": f"{kind.capitalize()} of {gold['full_name']}",
                        "value": value,
                        "pattern": pattern,
                        "source_url": url,
                        "gold_source": "GitHub REST API",
                        "trap": False,
                        "captured_at": _now(),
                    }
                )
        tasks.append(
            {
                "id": f"gh-{size:02d}",
                "category": "github_repositories",
                "batch_size": size,
                "goal": cfg["goal"],
                "urls": urls,
                "facts": facts,
            }
        )
    return tasks


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=TASKS_PATH)
    parser.add_argument(
        "--only",
        choices=["packages", "github"],
        help="rebuild one category and keep the other tasks in the existing file",
    )
    args = parser.parse_args()
    seeds = load_seeds()
    tasks: list[dict] = []
    if args.only:
        prefix = {"packages": "pkg-", "github": "gh-"}[args.only]
        tasks = [t for t in load_tasks(args.out) if not t["id"].startswith(prefix)]
    if args.only in (None, "packages"):
        with httpx.Client(headers=API_HEADERS, timeout=20.0, follow_redirects=True) as client:
            tasks += build_package_tasks(seeds, client)
    if args.only in (None, "github"):
        tasks += build_github_tasks(seeds)
    order = {"pkg": 0, "gh": 1}
    tasks.sort(key=lambda t: (order.get(t["id"].split("-")[0], 9), t["batch_size"]))
    args.out.write_text(
        "".join(json.dumps(t, ensure_ascii=False) + "\n" for t in tasks), encoding="utf-8"
    )
    total_urls = sum(len(t["urls"]) for t in tasks)
    total_facts = sum(len(t["facts"]) for t in tasks)
    print(f"wrote {len(tasks)} tasks, {total_urls} URLs, {total_facts} facts to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
