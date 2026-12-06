"""Shared helpers for the verify cost benchmark (see benchmarks/VERIFY_COST.md).

Gold facts come from official registry and GitHub APIs. Nothing here imports Prism, so
the gold source stays independent of the tool under test.
"""

from __future__ import annotations

import json
import re
import subprocess
import unicodedata
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

import httpx

ROOT = Path(__file__).resolve().parent
SEEDS_PATH = ROOT / "seeds.json"
TASKS_PATH = ROOT / "tasks.jsonl"
SNAPSHOT_DIR = ROOT / "snapshots"
RESULTS_DIR = ROOT / "results"

API_HEADERS = {"User-Agent": "prism-search-benchmark", "Accept": "application/json"}

LICENSE_PATTERNS = {
    "MIT": r"\bMIT\b",
    "Apache-2.0": r"Apache(?:[- ]License)?[-, ]*(?:Version |v)?2\.0",
    "BSD-3-Clause": r"BSD[- ]3|3-Clause BSD|BSD-3-Clause",
}


# --- patterns -----------------------------------------------------------------


def version_pattern(version: str) -> str:
    """Match a version string without matching a longer version that contains it."""
    return rf"(?<![\w.]){re.escape(version)}(?![\w]|\.\d)"


def phrase_pattern(text: str, words: int = 6) -> str:
    """Match the first words of a sentence, allowing any whitespace between them."""
    parts = re.findall(r"[^\s]+", normalize_text(text))[:words]
    return r"\s+".join(re.escape(p) for p in parts)


def normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text))


def fact_present(pattern: str, text: str) -> bool:
    return re.search(pattern, normalize_text(text), flags=re.IGNORECASE) is not None


def norm_url(url: str) -> str:
    """Compare URLs by scheme, host without 'www.', path without trailing slash and query."""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return url.strip()
    host = (parts.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((parts.scheme.lower(), host, path, parts.query, ""))


# --- task file -------------------------------------------------------------------


def load_tasks(path: Path = TASKS_PATH) -> list[dict[str, Any]]:
    tasks = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            tasks.append(json.loads(line))
    return tasks


def load_seeds() -> dict[str, Any]:
    return json.loads(SEEDS_PATH.read_text(encoding="utf-8"))


# --- gold sources ----------------------------------------------------------------


def package_page_url(ecosystem: str, name: str) -> str:
    return {
        "pypi": f"https://pypi.org/project/{name}/",
        "npm": f"https://www.npmjs.com/package/{name}",
        "crates": f"https://crates.io/crates/{name}",
    }[ecosystem]


def package_latest(client: httpx.Client, ecosystem: str, name: str) -> str | None:
    """Latest stable version from the registry's own JSON API."""
    if ecosystem == "pypi":
        resp = client.get(f"https://pypi.org/pypi/{quote(name)}/json")
        return resp.json()["info"]["version"] if resp.status_code == 200 else None
    if ecosystem == "npm":
        resp = client.get(f"https://registry.npmjs.org/{quote(name, safe='@')}/latest")
        return resp.json().get("version") if resp.status_code == 200 else None
    if ecosystem == "crates":
        resp = client.get(f"https://crates.io/api/v1/crates/{quote(name)}")
        return resp.json()["crate"].get("max_stable_version") if resp.status_code == 200 else None
    raise ValueError(ecosystem)


def _gh_api(path: str) -> dict[str, Any] | None:
    proc = subprocess.run(
        ["gh", "api", path], capture_output=True, text=True, timeout=30, check=False
    )
    if proc.returncode != 0:
        return None
    return json.loads(proc.stdout)


def github_gold(repo: str) -> dict[str, Any] | None:
    """License SPDX id, About description and flags, via the authenticated gh CLI.

    The latest release tag is not used: the repository page HTML does not contain it
    (1 of 30 pages in the first capture), so no arm could read it from the given URL.
    """
    meta = _gh_api(f"repos/{repo}")
    if not meta:
        return None
    lic = (meta.get("license") or {}).get("spdx_id")
    return {
        "full_name": meta.get("full_name") or repo,
        "license": lic,
        "description": (meta.get("description") or "").strip(),
        "archived": bool(meta.get("archived")),
        "private": bool(meta.get("private")),
    }
