# plugins/lab/scripts/lablib/runtime.py
"""Heavy-slot locks, heartbeats, the watchdog and file snapshots."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from pathlib import Path
from typing import Dict, List, Optional

from .common import JSONDict, lab_home

# ------------------------------------------------------------ heavy slots


def acquire_slot(owner: str, slots: int, ttl_seconds: int = 90 * 60) -> Optional[str]:
    """Take one of `slots` laptop-wide heavy slots (tests, browser). None if all busy.

    Shared through ~/.lab so two Orca worktrees never run heavy work at once. The
    holder releases it explicitly; a slot older than ttl is reclaimed (the holder
    crashed). Process ids are not used: each Bash call runs in a short-lived shell.
    """
    lock_dir = lab_home() / "locks"
    lock_dir.mkdir(exist_ok=True)
    for i in range(max(1, slots)):
        path = lock_dir / f"heavy-{i}.lock"
        if path.exists():
            try:
                info = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                info = {}
            if time.time() - float(info.get("ts", 0)) <= ttl_seconds:
                continue
            path.unlink(missing_ok=True)
        try:
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            continue
        with os.fdopen(fd, "w") as fh:
            json.dump({"owner": owner, "ts": time.time()}, fh)
        return path.name
    return None


def release_slot(name: str) -> bool:
    path = lab_home() / "locks" / name
    if path.exists():
        path.unlink()
        return True
    return False


def release_slots_of(agent: str) -> List[str]:
    """Free the heavy slots an agent still holds when it stops, so the next one does not wait for the ttl.
    Owners are agent names (`test-runner`) or names with a suffix (`implementer-T1`)."""
    released = []
    for path in (lab_home() / "locks").glob("heavy-*.lock"):
        try:
            owner = str(json.loads(path.read_text(encoding="utf-8")).get("owner", ""))
        except (OSError, json.JSONDecodeError):
            continue
        if agent and (owner == agent or owner.startswith(agent + "-")):
            path.unlink(missing_ok=True)
            released.append(path.name)
    return released


# ------------------------------------------------------------ heartbeats


def _key(event: JSONDict) -> str:
    agent = str(event.get("agent_id") or event.get("agent_type") or "main")
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in agent)[:80]


def heartbeat(root: Path, event: JSONDict, now: Optional[float] = None) -> JSONDict:
    """Record one tool call. Same tool + same input in a row counts as a repeat."""
    hb_dir = root / ".lab" / "heartbeats"
    hb_dir.mkdir(parents=True, exist_ok=True)
    key = _key(event)
    path = hb_dir / f"{key}.json"
    tin = json.dumps(event.get("tool_input") or {}, sort_keys=True)[:4000]
    sig = hashlib.sha1(f"{event.get('tool_name')}|{tin}".encode()).hexdigest()
    prev: JSONDict = {}
    if path.exists():
        try:
            prev = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            prev = {}
    repeat = int(prev.get("repeat", 0)) + 1 if prev.get("sig") == sig else 1  # type: ignore[arg-type]
    rec = {
        "agent": str(event.get("agent_type") or "main").split(":")[-1],
        "agent_id": event.get("agent_id"),
        "ts": time.time() if now is None else now,
        "tool": event.get("tool_name"),
        "sig": sig,
        "repeat": repeat,
        "calls": int(prev.get("calls", 0)) + 1,  # type: ignore[arg-type]
        "ended": False,
    }
    path.write_text(json.dumps(rec), encoding="utf-8")
    return rec


def mark_ended(root: Path, event: JSONDict) -> None:
    path = root / ".lab" / "heartbeats" / f"{_key(event)}.json"
    if path.exists():
        try:
            rec = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        rec["ended"] = True
        path.write_text(json.dumps(rec), encoding="utf-8")


def watchdog(root: Path, config: JSONDict, now: Optional[float] = None) -> List[JSONDict]:
    """Alerts for agents that went silent or keep repeating the same call."""
    now = time.time() if now is None else now
    wd = config.get("watchdog") or {}
    silent: Dict[str, int] = dict(wd.get("silent_minutes") or {})  # type: ignore[union-attr]
    repeat_limit = int(wd.get("repeat_limit", 5))  # type: ignore[union-attr]
    alerts: List[JSONDict] = []
    hb_dir = root / ".lab" / "heartbeats"
    if not hb_dir.exists():
        return alerts
    for path in sorted(hb_dir.glob("*.json")):
        try:
            rec = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if rec.get("ended") or rec.get("agent") == "main":
            continue
        limit = int(silent.get(str(rec.get("agent")), silent.get("default", 10)))
        idle = (now - float(rec.get("ts", now))) / 60
        if idle > limit:
            alerts.append({"kind": "silent", "agent": rec.get("agent"), "agent_id": rec.get("agent_id"),
                           "minutes": round(idle, 1), "limit": limit, "last_tool": rec.get("tool")})
        if int(rec.get("repeat", 0)) >= repeat_limit:
            alerts.append({"kind": "loop", "agent": rec.get("agent"), "agent_id": rec.get("agent_id"),
                           "repeat": rec.get("repeat"), "last_tool": rec.get("tool")})
    return alerts


# ------------------------------------------------------------ snapshots


def snapshot(root: Path, run_path: Path, task_id: str, files: List[str]) -> JSONDict:
    """Copy the files a task may change, so a failed task can be undone without git."""
    dest = run_path / "snapshots" / task_id
    dest.mkdir(parents=True, exist_ok=True)
    manifest: Dict[str, Optional[str]] = {}
    for rel in files:
        src = root / rel
        if src.is_file():
            target = dest / "files" / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, target)
            manifest[rel] = "file"
        else:
            manifest[rel] = None  # did not exist: restore means delete
    (dest / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return {"task": task_id, "files": len(manifest)}


def restore(root: Path, run_path: Path, task_id: str) -> JSONDict:
    dest = run_path / "snapshots" / task_id
    manifest = json.loads((dest / "manifest.json").read_text(encoding="utf-8"))
    restored, removed = [], []
    for rel, kind in manifest.items():
        target = root / rel
        if kind == "file":
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(dest / "files" / rel, target)
            restored.append(rel)
        elif target.exists():
            target.unlink()
            removed.append(rel)
    return {"restored": restored, "removed": removed}
