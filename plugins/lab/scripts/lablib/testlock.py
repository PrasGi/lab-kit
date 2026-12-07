# plugins/lab/scripts/lablib/testlock.py
"""Lock test files by hash at the end of P2 and verify them at P5.

The hooks stop most edits; this hash check is the final word for anything that
slipped past them (a clever shell command, a script, a git operation).
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path
from typing import Dict, List

from .common import JSONDict, lab_home, load_config, matches_any

# Test configuration that changes how tests run. Locked by hash like the tests,
# and never creatable by an edit after the lock.
CONFIG_PATTERNS: List[str] = [
    "**/conftest.py",
    "**/pytest.ini",
    "**/tox.ini",
    "**/setup.cfg",
    "**/sitecustomize.py",
    "**/usercustomize.py",
    "**/jest.config.*",
    "**/jest.setup.*",
    "**/vitest.config.*",
    "**/vitest.setup.*",
    "**/vitest.workspace.*",
    "**/playwright.config.*",
    "**/.mocharc*",
    "**/karma.conf.*",
    "lab.config.yaml",
]

SKIP_DIRS = {".git", ".lab", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".next"}


def locked_patterns(root: Path) -> List[str]:
    cfg = load_config(root)
    tests = cfg.get("tests") or {}
    return list(tests.get("locked") or []) + CONFIG_PATTERNS  # type: ignore[union-attr]


def _all_files(root: Path) -> List[str]:
    try:
        out = subprocess.run(
            ["git", "ls-files", "-co", "--exclude-standard", "-z"],
            cwd=str(root),
            capture_output=True,
            timeout=30,
        )
        if out.returncode == 0:
            return [p for p in out.stdout.decode("utf-8", "replace").split("\0") if p]
    except (OSError, subprocess.TimeoutExpired):
        pass
    files: List[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            files.append(Path(dirpath, name).relative_to(root).as_posix())
    return files


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def snapshot_hashes(root: Path) -> Dict[str, str]:
    pats = locked_patterns(root)
    out: Dict[str, str] = {}
    for rel in _all_files(root):
        if matches_any(rel, pats) and (root / rel).is_file():
            out[rel] = sha256(root / rel)
    return out


def _escrow(run_path: Path) -> Path:
    """A copy of the manifest outside the project, where no project agent writes."""
    d = lab_home() / "manifests"
    d.mkdir(exist_ok=True)
    return d / f"{run_path.name}.json"


def lock(root: Path, run_path: Path) -> JSONDict:
    hashes = snapshot_hashes(root)
    manifest = {"files": hashes, "patterns": locked_patterns(root)}
    text = json.dumps(manifest, indent=2, sort_keys=True)
    (run_path / "testlock.json").write_text(text, encoding="utf-8")
    _escrow(run_path).write_text(text, encoding="utf-8")
    return {"locked": len(hashes)}


def verify(root: Path, run_path: Path) -> JSONDict:
    """Compare locked tests with the manifest. ok is False on any change or delete."""
    manifest_path = run_path / "testlock.json"
    if not manifest_path.exists():
        return {"ok": False, "error": "no testlock.json: tests were never locked for this run"}
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    escrow = _escrow(run_path)
    if escrow.exists() and json.loads(escrow.read_text(encoding="utf-8")) != manifest:
        return {"ok": False, "error": "testlock.json differs from the escrow copy in ~/.lab: the lock was tampered with",
                "changed": [], "deleted": [], "added_helpers": []}
    if escrow.exists():
        manifest = json.loads(escrow.read_text(encoding="utf-8"))
    locked: Dict[str, str] = manifest["files"]
    now = snapshot_hashes(root)
    changed = sorted(p for p, h in locked.items() if p in now and now[p] != h)
    deleted = sorted(p for p in locked if p not in now)
    added = sorted(p for p in now if p not in locked)
    return {
        "ok": not changed and not deleted,
        "changed": changed,
        "deleted": deleted,
        "added_helpers": added,
        "note": "added test files are allowed as helpers but never count as proof",
    }
