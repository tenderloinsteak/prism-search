"""Install into isolated client directories and preserve local customizations."""

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from importlib.resources import files
from pathlib import Path

import pytest

from prism_search.skill_install import install_skills

PATHS = {
    "claude-code": ".claude/skills",
    "cursor": ".cursor/skills",
    "codex": ".agents/skills",
    "antigravity": ".gemini/config/skills",
    "gemini-cli": ".gemini/skills",
    "windsurf": ".codeium/windsurf/skills",
    "hermes": ".hermes/skills",
}


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    for key in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "HERMES_HOME"):
        monkeypatch.delenv(key, raising=False)
    return tmp_path


def cli(*args):
    return subprocess.run(
        [sys.executable, "-m", "prism_search.cli", "setup", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=10,
        env={**os.environ, "PRISM_FORCE_LEXICAL": "1"},
    )


def test_all_explicit_clients_install_identical_bundled_skill_and_rerun(home):
    args = ["--skill-only"]
    for name in PATHS:
        args.extend(["--client", name])
    response = cli(*args)
    assert response.returncode == 0, response.stderr
    report = json.loads(response.stdout)
    assert "model_ready" not in report
    assert {row["client"]: row["status"] for row in report["skills"]} == dict.fromkeys(
        PATHS, "installed"
    )
    source = files("prism_search").joinpath("skill", "SKILL.md").read_bytes()
    for directory in PATHS.values():
        assert (home / directory / "prism-search/SKILL.md").read_bytes() == source
    assert all(
        row["status"] == "already_installed" for row in json.loads(cli(*args).stdout)["skills"]
    )


def test_default_detects_present_markers_and_keeps_model_warmup(home):
    assert install_skills() == []
    (home / ".codex").mkdir()
    (home / ".cursor").mkdir()
    clean = cli()
    assert clean.returncode == 0, clean.stderr
    payload = json.loads(clean.stdout)
    assert payload["scoring_mode"] == "lexical_fallback"
    # Without --client nothing is written; detected clients are only reported.
    assert payload["skills"] == []
    assert set(payload["skill_detected"]) == {"codex", "cursor"}
    assert not (home / ".cursor/skills").exists()
    chosen = json.loads(cli("--skill-only", "--client", "detected").stdout)
    assert {row["client"] for row in chosen["skills"]} == {"codex", "cursor"}
    assert json.loads(cli("--model-only").stdout).get("skills") is None
    assert not (home / ".gemini").exists()
    assert cli("--model-only", "--client", "hermes").returncode


def test_custom_files_and_external_symlinks_are_preserved(home):
    dest = home / ".claude/skills/prism-search/SKILL.md"
    dest.parent.mkdir(parents=True)
    dest.write_text("Team-curated content", encoding="utf-8")
    target = home / "shared"
    target.mkdir()
    (home / ".cursor/skills").mkdir(parents=True)
    (home / ".cursor/skills/prism-search").symlink_to(target, target_is_directory=True)
    response = cli("--skill-only", "--client", "detected")
    assert response.returncode == 1
    assert {row["status"] for row in json.loads(response.stdout)["skills"]} == {"conflict"}
    assert dest.read_text(encoding="utf-8") == "Team-curated content"
    assert not list(target.iterdir())
    dest.unlink()
    dest.symlink_to(home / "missing")
    assert install_skills(["claude-code"])[0]["status"] == "conflict"
    assert dest.is_symlink() and not (home / "missing").exists()


def test_concurrent_profile_install_uses_explicit_profile(home, monkeypatch):
    profile = home / "profiles/research"
    monkeypatch.setenv("HERMES_HOME", str(profile))
    with ThreadPoolExecutor(max_workers=4) as pool:
        reports = list(pool.map(lambda _: install_skills(["hermes"]), range(4)))
    assert sorted(rows[0]["status"] for rows in reports) == ["already_installed"] * 3 + [
        "installed"
    ]
    assert Path(reports[0][0]["path"]) == profile / "skills/prism-search/SKILL.md"
    assert not (home / ".hermes").exists()


def test_force_updates_regular_file_but_preserves_symlinks(home):
    dest = home / ".claude/skills/prism-search/SKILL.md"
    dest.parent.mkdir(parents=True)
    dest.write_text("Old skill content", encoding="utf-8")
    target = home / "shared"
    target.mkdir()
    (home / ".cursor/skills").mkdir(parents=True)
    (home / ".cursor/skills/prism-search").symlink_to(target, target_is_directory=True)

    res = cli("--skill-only", "--client", "detected", "--force")
    assert res.returncode == 1  # cursor symlink stays a conflict
    statuses = {row["client"]: row["status"] for row in json.loads(res.stdout)["skills"]}
    assert statuses["claude-code"] == "updated"
    assert statuses["cursor"] == "conflict"
    source = files("prism_search").joinpath("skill", "SKILL.md").read_bytes()
    assert dest.read_bytes() == source
    assert not list(target.iterdir())

    # Single-client --force exits 0 when regular file is updated.
    dest.write_text("Stale copy", encoding="utf-8")
    ok_res = cli("--skill-only", "--client", "claude-code", "--force")
    assert ok_res.returncode == 0
    assert json.loads(ok_res.stdout)["skills"][0]["status"] == "updated"


def test_force_overwrite_closes_staged_temp_file_before_replace(tmp_path, monkeypatch) -> None:
    from prism_search import skill_install

    dest = tmp_path / "skills/prism-search/SKILL.md"
    dest.parent.mkdir(parents=True)
    dest.write_text("stale", encoding="utf-8")
    real_replace = skill_install.os.replace
    real_fdopen = skill_install.os.fdopen
    closed_flags: list[bool] = []
    tracked = []

    def tracking_fdopen(fd, *args, **kwargs):
        handle = real_fdopen(fd, *args, **kwargs)
        tracked.append(handle)
        return handle

    def checked_replace(src, dst):
        assert tracked and all(h.closed for h in tracked)
        return real_replace(src, dst)

    monkeypatch.setattr(skill_install.os, "fdopen", tracking_fdopen)
    monkeypatch.setattr(skill_install.os, "replace", checked_replace)
    assert skill_install._copy_skill(dest, b"fresh content", force=True) == "updated"
    closed_flags.extend(h.closed for h in tracked)
    assert closed_flags == [True]
    assert dest.read_bytes() == b"fresh content"
