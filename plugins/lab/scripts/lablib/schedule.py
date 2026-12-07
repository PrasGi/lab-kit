# plugins/lab/scripts/lablib/schedule.py
"""lab-next: which tasks can start now, within free slots and file ownership.

The orchestrator calls this instead of reasoning about the task graph itself.
"""
from __future__ import annotations

from typing import Dict, List, Set

# "implemented" (the implementer finished, P5 has not run yet) unblocks later waves
# and dependencies during P3; only "passing" counts as finished for the run.
DONE = {"passing", "implemented"}
STOPPED = {"failed", "blocked", "escalated"}


def ready(tasks: List[Dict[str, object]], free_heavy: int, max_parallel: int) -> Dict[str, object]:
    by_id = {str(t["id"]): t for t in tasks}
    running = [t for t in tasks if t.get("status") == "in_progress"]
    busy_files: Set[str] = {str(f) for t in running for f in (t.get("files") or [])}  # type: ignore[union-attr]
    unfinished = [t for t in tasks if t.get("status") not in DONE]
    if any(t.get("status") in STOPPED for t in tasks):
        return {"ready": [], "waiting_on_you": [str(t["id"]) for t in tasks if t.get("status") in STOPPED],
                "reason": "a task is failed, blocked or escalated: the orchestrator decides before anything else starts"}
    if not unfinished:
        return {"ready": [], "done": True}
    wave = min(int(t.get("wave", 1)) for t in unfinished)  # type: ignore[arg-type]
    room = max(0, max_parallel - len(running))
    heavy_left = free_heavy - sum(1 for t in running if t.get("heavy"))
    out: List[str] = []
    for t in sorted(tasks, key=lambda x: str(x["id"])):
        if room <= 0:
            break
        if t.get("status") != "pending" or int(t.get("wave", 1)) != wave:  # type: ignore[arg-type]
            continue
        deps = [str(d) for d in (t.get("depends_on") or [])]  # type: ignore[union-attr]
        if any(by_id.get(d, {}).get("status") not in DONE for d in deps):
            continue
        files = {str(f) for f in (t.get("files") or [])}  # type: ignore[union-attr]
        if files & busy_files:
            continue
        if t.get("heavy"):
            if heavy_left <= 0:
                continue
            heavy_left -= 1
        out.append(str(t["id"]))
        busy_files |= files
        room -= 1
    res: Dict[str, object] = {"ready": out, "wave": wave, "running": [str(t["id"]) for t in running]}
    if not out:
        unknown = sorted({str(d) for t in unfinished for d in (t.get("depends_on") or []) if str(d) not in by_id})  # type: ignore[union-attr]
        if unknown:
            res["reason"] = f"unknown dependencies: {', '.join(unknown)}"
        elif running:
            res["reason"] = "waiting for running tasks"
        elif heavy_left <= 0:
            res["reason"] = "no free heavy slot"
        else:
            res["reason"] = "remaining tasks wait on dependencies in later waves"
    return res
