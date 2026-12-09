# plugins/lab/scripts/lablib/common.py
"""Paths, config, run state and glob matching shared by every lab script."""
from __future__ import annotations

import copy
import json
import os
import re
import subprocess
import time
import uuid
from functools import lru_cache
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Union

from . import miniyaml

JSONDict = Dict[str, object]

PHASES: List[str] = ["P0", "P1", "GA", "P2", "GB", "P3", "P4", "P5", "P6", "P7", "DONE"]

DEFAULT_CONFIG: JSONDict = {
    "profile": "auto",
    "tests": {
        "command": None,
        "locked": [
            "tests/**",
            "test/**",
            "**/__tests__/**",
            "**/*.test.*",
            "**/*.spec.*",
            "**/test_*.py",
            "**/*_test.py",
            "**/*_test.go",
            "**/conftest.py",
            "pytest.ini",
            "jest.config.*",
            "vitest.config.*",
            "playwright.config.*",
        ],
    },
    "lanes": {"suggest_prd": {"areas": 2, "files": 10, "waves": 2, "open_questions": 3}},
    "review": {"fix_loops": 2, "fresh_implementer": True},
    "cross_review": {"order": ["orca", "codex", "opus"], "model": "latest-sol", "timeout_seconds": 900},
    "watchdog": {
        "silent_minutes": {"default": 5, "test-runner": 20, "ui-validator": 20},
        "repeat_limit": 5,
    },
    "slots": {"heavy": 1, "ttl_minutes": 90},
    "retention": {"runs": 20, "days": 30},
    "memory": {"curate_every": 10, "curate_batch": 20, "per_brief": 8, "retire_after_days": 90},
    "ux": {"enabled": "auto", "no_rule_max": "medium"},
    "db": {
        "mcp": ["mongodb", "mongo", "postgres", "postgresql", "mysql", "sqlite", "supabase", "redis"],
        "uri_env": None,
        "dev_hosts": [],
        "dev_marker": None,
        "grant_minutes": 30,
    },
}

# Shared, committed knowledge (lessons, UX layers) lives here, beside .claude/settings.json.
SHARED_DIR = ".claude/lab"


class LabError(Exception):
    """A lab precondition failed; the message is meant for the user."""


def _git(args: List[str], cwd: Path) -> Optional[str]:
    try:
        out = subprocess.run(
            ["git", *args], cwd=str(cwd), capture_output=True, text=True, timeout=10
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode != 0:
        return None
    return out.stdout.strip()


def project_root(cwd: Optional[Union[str, Path]] = None) -> Path:
    """Return the git top level of cwd, or cwd itself outside git."""
    base = Path(cwd or os.getcwd()).resolve()
    top = _git(["rev-parse", "--show-toplevel"], base)
    return Path(top) if top else base


def main_checkout(root: Path) -> Path:
    """Return the main checkout when root is a linked worktree (epics live there)."""
    common = _git(["rev-parse", "--path-format=absolute", "--git-common-dir"], root)
    if not common:
        return root
    common_path = Path(common)
    return common_path.parent if common_path.name == ".git" else root


def lab_home() -> Path:
    """Return the per-laptop state dir (~/.lab, or $LAB_HOME in tests)."""
    home = Path(os.environ.get("LAB_HOME") or Path.home() / ".lab")
    home.mkdir(parents=True, exist_ok=True)
    return home


def ensure_lab_dir(root: Path) -> Path:
    """Create .lab/ that ignores itself, and refuse to go on if git would track it."""
    lab = root / ".lab"
    lab.mkdir(exist_ok=True)
    gi = lab / ".gitignore"
    if not gi.exists():
        gi.write_text("*\n", encoding="utf-8")
    if _git(["rev-parse", "--is-inside-work-tree"], root) == "true":
        probe = subprocess.run(
            ["git", "check-ignore", "-q", ".lab/state-probe"],
            cwd=str(root),
            capture_output=True,
        )
        if probe.returncode != 0:
            raise LabError(
                ".lab/ is not ignored by git (a negation rule such as '!.lab' may override "
                ".lab/.gitignore). Fix the ignore rules before running lab."
            )
    return lab


def epics_dir(root: Path) -> Path:
    """Epics always live in the main checkout so every worktree sees one slices.json."""
    main = main_checkout(root)
    path = ensure_lab_dir(main) / "epics"
    path.mkdir(exist_ok=True)
    return path


def _deep_merge(base: JSONDict, over: JSONDict) -> JSONDict:
    out = copy.deepcopy(base)
    for key, val in over.items():
        if isinstance(val, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], val)  # type: ignore[arg-type]
        else:
            out[key] = val
    return out


def load_config(root: Path) -> JSONDict:
    """Defaults merged with lab.config.yaml; a broken file raises LabError."""
    path = root / "lab.config.yaml"
    if not path.exists():
        return copy.deepcopy(DEFAULT_CONFIG)
    try:
        data = miniyaml.loads(path.read_text(encoding="utf-8")) or {}
    except ValueError as exc:
        raise LabError(f"lab.config.yaml: {exc}") from exc
    if not isinstance(data, dict):
        raise LabError("lab.config.yaml must be a mapping")
    return _normalise(_deep_merge(DEFAULT_CONFIG, data))


def _normalise(cfg: JSONDict) -> JSONDict:
    """Empty sections in YAML ('tests:' with nothing under it) fall back to defaults,
    so guards never meet None where they expect a mapping or a list."""
    for key, default in DEFAULT_CONFIG.items():
        if isinstance(default, dict) and not isinstance(cfg.get(key), dict):
            cfg[key] = copy.deepcopy(default)
    tests = cfg["tests"]
    if not isinstance(tests.get("locked"), list):  # type: ignore[union-attr]
        tests["locked"] = list(DEFAULT_CONFIG["tests"]["locked"])  # type: ignore[index]
    return cfg


# ---------------------------------------------------------------- run state

def runs_dir(root: Path) -> Path:
    path = ensure_lab_dir(root) / "runs"
    path.mkdir(exist_ok=True)
    return path


def current_run_id(root: Path) -> Optional[str]:
    marker = root / ".lab" / "current"
    if not marker.exists():
        return None
    rid = marker.read_text(encoding="utf-8").strip()
    return rid or None


def run_dir(root: Path, run_id: Optional[str] = None) -> Optional[Path]:
    rid = run_id or current_run_id(root)
    if not rid:
        return None
    path = root / ".lab" / "runs" / rid
    return path if path.is_dir() else None


def new_run(root: Path, kind: str, title: str, lane: str = "normal") -> Path:
    """Create a run folder with its state.json and mark it current."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    rid = f"{stamp}-{uuid.uuid4().hex[:6]}"
    path = runs_dir(root) / rid
    for sub in ("briefs", "results", "evidence", "snapshots", "heldout"):
        (path / sub).mkdir(parents=True, exist_ok=True)
    state: JSONDict = {
        "run_id": rid,
        "kind": kind,
        "title": title,
        "lane": lane,
        "phase": "P0",
        "loops": 0,
        "tasks": [],
        "events": [],
        "created_at": time.time(),
    }
    save_state(path, state)
    (root / ".lab" / "current").write_text(rid + "\n", encoding="utf-8")
    return path


def load_state(run_path: Path) -> JSONDict:
    with (run_path / "state.json").open(encoding="utf-8") as fh:
        return json.load(fh)


def save_state(run_path: Path, state: JSONDict) -> None:
    """Atomic write, so a crash never leaves half a state.json."""
    tmp = run_path / f".state.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, run_path / "state.json")


def phase_at_least(state: JSONDict, phase: str) -> bool:
    current = str(state.get("phase", "P0"))
    if current not in PHASES:
        return False
    return PHASES.index(current) >= PHASES.index(phase)


# ---------------------------------------------------------------- globbing

@lru_cache(maxsize=512)
def glob_regex(pattern: str) -> "re.Pattern[str]":
    """Translate a gitignore-like glob ('**' crosses folders, '*' does not)."""
    i, out = 0, []
    while i < len(pattern):
        ch = pattern[i]
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif ch == "*":
            out.append("[^/]*")
            i += 1
        elif ch == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(ch))
            i += 1
    return re.compile("^" + "".join(out) + "$")


def matches_any(rel_path: str, patterns: Iterable[str]) -> bool:
    rel = rel_path.replace("\\", "/")
    while rel.startswith("./"):
        rel = rel[2:]
    return any(glob_regex(p).match(rel) for p in patterns)


@lru_cache(maxsize=64)
def case_insensitive_fs(root: str) -> bool:
    """True when the volume holding root ignores case (macOS default APFS, Windows)."""
    swapped = root.swapcase()
    return swapped != root and os.path.exists(swapped) and os.path.samefile(root, swapped)


def rel_to_root(path: Union[str, Path], root: Path, cwd: Optional[Path] = None) -> Optional[str]:
    """Canonical path relative to the project root, or None when it is outside.

    Symlinks and '..' are resolved on both sides (realpath), so 'link-to-tests/x'
    and '/var/...' vs '/private/var/...' map to the same file. On a case-insensitive
    volume the result is lower-cased; compare it with canon() of other paths.
    """
    p = Path(str(path))
    if not p.is_absolute():
        p = (cwd or root) / p
    real_root = os.path.realpath(str(root))
    real = os.path.realpath(str(p))
    try:
        rel = Path(real).relative_to(real_root).as_posix()
    except ValueError:
        return None
    if rel == ".":
        rel = ""
    return rel.lower() if case_insensitive_fs(real_root) else rel


def canon(rel: str, root: Path) -> str:
    """Normalise a stored project-relative path the same way rel_to_root does."""
    return rel.lower() if case_insensitive_fs(os.path.realpath(str(root))) else rel
