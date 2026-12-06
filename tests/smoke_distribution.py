"""Smoke-test the built distributions from outside the source checkout."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

REGIONS = {"eu", "global", "jp", "kr", "us"}
VERIFY_TOOLS = {"verify_urls", "inspect_evidence"}
FULL_TOOLS = VERIFY_TOOLS | {"search_frontier", "expand_frontier", "find_similar"}
SKILL = "prism_search/skill/SKILL.md"


def smoke_dist(dist: Path) -> None:
    (wheel,) = sorted(dist.resolve().glob("prism_search-*.whl"))
    (sdist,) = sorted(dist.resolve().glob("prism_search-*.tar.gz"))
    version = wheel.name.split("-")[1]
    assert sdist.name == f"prism_search-{version}.tar.gz"
    with ZipFile(wheel) as archive:
        names = archive.namelist()
        assert {f"prism_search/regions/{region}.yaml" for region in REGIONS} <= set(names)
        assert any(name.endswith(".dist-info/licenses/LICENSE") for name in names)
        bundled_skill = archive.read(SKILL)

    with TemporaryDirectory(prefix="prism-smoke-") as directory:
        workdir = Path(directory)
        env = os.environ.copy()
        for key in ("NAVER_CLIENT_ID", "NAVER_CLIENT_SECRET", "GH_TOKEN", "PRISM_SEARXNG_URL"):
            env.pop(key, None)
        env.update(
            HERMES_HOME=str(workdir / "hermes"),
            PRISM_CACHE_DIR=str(workdir / "cache"),
            PRISM_AUTO_DOWNLOAD_MODEL="false",
        )

        def run(artifact: Path, *args: str, frames: bytes | None = None) -> bytes:
            result = subprocess.run(
                ["uvx", "--quiet", "--isolated", "--from", str(artifact), *args],
                cwd=workdir,
                env=env,
                input=frames or b"",
                capture_output=True,
                timeout=150,
                check=False,
            )
            assert result.returncode == 0 and not result.stderr, (args, result.stderr.decode())
            return result.stdout

        for artifact, command in (
            (wheel, "prism-search"),
            (wheel, "prism-verify"),
            (sdist, "prism-search"),
        ):
            assert run(artifact, command, "--version").decode().strip() == version
        doctor = json.loads(run(wheel, "prism-search", "doctor", "--format", "json"))
        assert set(doctor["regions"]) == REGIONS
        assert doctor["scoring_mode"] == "lexical_fallback"
        assert doctor["neural_extra_installed"] is False

        run(wheel, "prism-search", "setup", "--skill-only", "--client", "hermes")
        installed = workdir / "hermes/skills/prism-search/SKILL.md"
        assert installed.read_bytes() == bundled_skill

        messages = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-11-25"},
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        ]
        frames = b"".join(json.dumps(msg).encode() + b"\n" for msg in messages)
        for command, expected in (("prism-search", FULL_TOOLS), ("prism-verify", VERIFY_TOOLS)):
            init, listing = run(wheel, command, "serve", "--ephemeral", frames=frames).splitlines()
            assert json.loads(init)["result"]["serverInfo"]["version"] == version
            assert len(listing) < 6000
            assert {tool["name"] for tool in json.loads(listing)["result"]["tools"]} == expected
            print(f"{command}: {len(expected)} tools, {len(listing)} bytes, no stderr")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dist", type=Path, help="directory with the wheel and source distribution")
    smoke_dist(parser.parse_args().dist)
