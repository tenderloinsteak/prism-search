"""Install the packaged skill in personal agent directories."""

from __future__ import annotations

import os
import tempfile
from importlib.resources import files
from pathlib import Path

# Client keys are public CLI options. Paths are documented in docs/SKILL_DRAFT.md.
CLIENTS = ("claude-code", "cursor", "codex", "antigravity", "gemini-cli", "windsurf", "hermes")


def _locations() -> dict[str, tuple[Path, bool]]:
    home = Path.home()
    claude = Path(os.environ.get("CLAUDE_CONFIG_DIR") or home / ".claude").expanduser()
    hermes = Path(os.environ.get("HERMES_HOME") or home / ".hermes").expanduser()
    codex = Path(os.environ.get("CODEX_HOME") or home / ".codex").expanduser()
    gemini = home / ".gemini"
    windsurf = home / ".codeium" / "windsurf"
    return {
        "claude-code": (claude / "skills", claude.is_dir()),
        "cursor": (home / ".cursor/skills", (home / ".cursor").is_dir()),
        "codex": (home / ".agents/skills", codex.is_dir()),
        "antigravity": (
            gemini / "config/skills",
            any((gemini / name).is_dir() for name in ("config", "antigravity", "antigravity-cli")),
        ),
        "gemini-cli": (gemini / "skills", gemini.is_dir()),
        "windsurf": (windsurf / "skills", windsurf.is_dir()),
        "hermes": (hermes / "skills", hermes.is_dir()),
    }


def _copy_skill(path: Path, content: bytes, *, force: bool = False) -> str:
    # Preserve skill directories managed by the user, including symlinks and broken links.
    if path.parent.is_symlink():
        return "conflict"
    path.parent.mkdir(parents=True, exist_ok=True)
    # Publish a fully written file with the temp handle closed before link/replace (Windows-safe).
    fd, raw_name = tempfile.mkstemp(dir=path.parent, prefix=".prism-")
    staged = Path(raw_name)
    try:
        with os.fdopen(fd, "wb") as temp:
            temp.write(content)
            temp.flush()
        try:
            os.link(staged, path)
            return "installed"
        except FileExistsError:
            if path.is_symlink() or not path.is_file():
                return "conflict"
            if path.read_bytes() == content:
                return "already_installed"
            if not force:
                return "conflict"
            os.replace(staged, path)
            return "updated"
    finally:
        staged.unlink(missing_ok=True)


# ``--client detected`` installs into every client whose configuration folder exists.
DETECTED = "detected"


def detected_clients() -> list[str]:
    """Clients whose configuration folder exists in the current home directory."""
    return [name for name, (_, exists) in _locations().items() if exists]


def install_skills(
    clients: list[str] | None = None, *, force: bool = False
) -> list[dict[str, str]]:
    """Install the bundled skill for the named clients only.

    Nothing is written without an explicit selection; pass ``["detected"]`` to install for
    every detected client.
    """
    if not clients:
        return []
    content = files("prism_search").joinpath("skill", "SKILL.md").read_bytes()
    targets = _locations()
    expanded: list[str] = []
    for name in clients:
        expanded.extend(detected_clients() if name == DETECTED else [name])
    selected = dict.fromkeys(expanded)
    result = []
    for name in selected:
        path = targets[name][0] / "prism-search/SKILL.md"
        row = {"client": name, "path": str(path)}
        try:
            row["status"] = _copy_skill(path, content, force=force)
        except OSError as exc:
            row.update(status="failed", detail=exc.strerror or str(exc))
        result.append(row)
    return result
