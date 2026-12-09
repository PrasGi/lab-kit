# plugins/lab/scripts/lablib/testlock.py
"""Lock test files by hash at the end of P2 and verify them at P5.

The hooks stop most edits; this hash check is the final word for anything that
slipped past them (a clever shell command, a script, a git operation).
"""
from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Dict, List, Optional

from .common import JSONDict, LabError, lab_home, load_config, matches_any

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


def _lockbase(run_path: Path) -> Path:
    """Copies of the locked files as they were at lock time: the base anti-cheat compares them with."""
    return run_path / "lockbase"


def lock(root: Path, run_path: Path) -> JSONDict:
    hashes = snapshot_hashes(root)
    manifest = {"files": hashes, "patterns": locked_patterns(root)}
    text = json.dumps(manifest, indent=2, sort_keys=True)
    (run_path / "testlock.json").write_text(text, encoding="utf-8")
    _escrow(run_path).write_text(text, encoding="utf-8")
    base = _lockbase(run_path)
    if base.exists():
        shutil.rmtree(base)
    for rel in hashes:
        dest = base / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / rel, dest)
    return {"locked": len(hashes)}


def _installed_record(run_path: Path) -> Path:
    return run_path / "heldout-installed.json"


def heldout_install(root: Path, run_path: Path, phase: str) -> JSONDict:
    """Copy the held-out tests where heldout/targets.json says (file name -> project folder), P5 only."""
    if phase != "P5":
        raise LabError(f"held-out tests are installed in P5 only (the run is in {phase})")
    src_dir = run_path / "heldout"
    targets_file = src_dir / "targets.json"
    if not targets_file.exists():
        raise LabError("heldout/targets.json is missing: test-author lists each held-out file and its folder there")
    targets: Dict[str, str] = json.loads(targets_file.read_text(encoding="utf-8"))
    plan = []
    for name, folder in targets.items():
        src = src_dir / name
        dest_rel = (Path(folder) / Path(name).name).as_posix()
        if not src.is_file():
            raise LabError(f"held-out file {name} named in targets.json does not exist")
        if (root / dest_rel).exists():
            raise LabError(f"{dest_rel} already exists; remove it or run `heldout remove` first")
        plan.append((src, dest_rel))
    installed = []
    for src, dest_rel in plan:
        dest = root / dest_rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
        installed.append(dest_rel)
    _installed_record(run_path).write_text(json.dumps(installed, indent=2), encoding="utf-8")
    return {"installed": installed}


def heldout_remove(root: Path, run_path: Path) -> JSONDict:
    record = _installed_record(run_path)
    installed: List[str] = json.loads(record.read_text(encoding="utf-8")) if record.exists() else []
    removed = []
    for rel in installed:
        if (root / rel).is_file():
            (root / rel).unlink()
            removed.append(rel)
    if record.exists():
        record.unlink()
    return {"removed": removed}


def _chunk_path(chunk: str) -> Optional[str]:
    new = re.search(r"^\+\+\+ b/(.+?)\t?$", chunk, re.M)
    if new:
        return new.group(1)
    old = re.search(r"^--- a/(.+?)\t?$", chunk, re.M)
    return old.group(1) if old else None


def _split_diff(diff: str) -> List[str]:
    return [c for c in re.split(r"(?m)^(?=diff --git )", diff) if c.strip()]


def _diff_since_lock(rel: str, before: str, after: Optional[str]) -> str:
    head = f"diff --git a/{rel} b/{rel}\n"
    if after is None:
        head += "deleted file mode 100644\n"
    body = difflib.unified_diff(
        before.splitlines(keepends=True), (after or "").splitlines(keepends=True),
        f"a/{rel}", "/dev/null" if after is None else f"b/{rel}",
    )
    text = "".join(line if line.endswith("\n") else line + "\n" for line in body)
    return head + text if text else ""


def rebase_locked(diff: str, root: Path, run_path: Path) -> str:
    """Rewrite a working diff so locked files are compared with their lock-time copy, not with git.

    Tests written in P2, before the lock, are part of the plan; only what changed after the lock can
    be a cheat. A copy whose hash no longer matches the manifest is ignored, and that file keeps its
    git diff, so tampering with lockbase never hides an edit."""
    manifest_path = run_path / "testlock.json"
    if not manifest_path.exists():
        return diff
    locked: Dict[str, str] = json.loads(manifest_path.read_text(encoding="utf-8"))["files"]
    base = _lockbase(run_path)
    trusted = {rel for rel, h in locked.items() if (base / rel).is_file() and sha256(base / rel) == h}
    kept = [c for c in _split_diff(diff) if _chunk_path(c) not in trusted]
    for rel in sorted(trusted):
        now = root / rel
        if now.is_file() and sha256(now) == locked[rel]:
            continue
        before = (base / rel).read_text(encoding="utf-8", errors="replace")
        after = now.read_text(encoding="utf-8", errors="replace") if now.is_file() else None
        kept.append(_diff_since_lock(rel, before, after))
    return "".join(kept)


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
