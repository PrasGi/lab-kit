#!/usr/bin/env python3
# plugins/lab/scripts/hook.py
"""Hook entrypoint. Usage: hook.py pre|post|session|subagent-stop < event.json

Cheap by design: regex plus one state read. A crash never blocks the user's
tool call (exit 1 is non-blocking in Claude Code); it is logged to
.lab/hook-errors.log, and the P5 hash check still catches anything that slipped.
"""
from __future__ import annotations

import json
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lablib.common import project_root  # noqa: E402

PLUGIN_ROOT = Path(__file__).resolve().parent.parent


def _log_error(root: Path, where: str) -> None:
    try:
        lab = root / ".lab"
        if lab.is_dir():
            with (lab / "hook-errors.log").open("a", encoding="utf-8") as fh:
                fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {where}\n{traceback.format_exc()}\n")
    except OSError:
        pass


def rules_text() -> str:
    parts = [f"lab scripts: run `python3 {PLUGIN_ROOT / 'scripts' / 'lab.py'} <command>` (JSON output)."]
    for p in sorted((PLUGIN_ROOT / "rules").glob("*.md")):
        parts.append(p.read_text(encoding="utf-8").strip())
    return "\n\n".join(parts)


def main() -> int:
    kind = sys.argv[1] if len(sys.argv) > 1 else ""
    raw = sys.stdin.read()
    try:
        event = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        return 0
    if not isinstance(event, dict):
        return 0
    root = project_root(event.get("cwd") if isinstance(event.get("cwd"), str) else None)
    debug = root / ".lab" / "hook-input.jsonl"
    try:
        if debug.parent.is_dir() and (root / ".lab" / "DEBUG_HOOKS").exists():
            with debug.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"kind": kind, **{k: event.get(k) for k in ("hook_event_name", "tool_name", "agent_type", "agent_id", "source")}}) + "\n")
        if kind == "pre":
            from lablib.guards import pre_tool_use

            decision = pre_tool_use(event, root)
            payload = decision.as_hook_output()
            if payload:
                print(json.dumps(payload))
            return 0
        if kind == "post":
            if (root / ".lab").is_dir():
                from lablib.runtime import heartbeat

                heartbeat(root, event)
            return 0
        if kind == "subagent-stop":
            from lablib.runtime import mark_ended, release_slots_of

            agent = str(event.get("agent_type") or "").split(":")[-1]
            release_slots_of(agent)
            if (root / ".lab").is_dir():
                mark_ended(root, event)
            return 0
        if kind == "session":
            text = rules_text()
            if text:
                print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}}))
            return 0
    except Exception:  # noqa: BLE001 - a guard bug must not crash the session
        _log_error(root, kind)
        if kind == "pre" and _run_locked(root) and event.get("tool_name") in ("Edit", "Write", "MultiEdit", "NotebookEdit", "Bash"):
            # Fail closed while tests are locked: a crashing guard must not become a way through.
            print(json.dumps({"hookSpecificOutput": {
                "hookEventName": "PreToolUse", "permissionDecision": "deny",
                "permissionDecisionReason": "lab guard error (see .lab/hook-errors.log); the change was not allowed. "
                                            "Tell the orchestrator.",
            }}))
            return 0
        return 1
    return 0


def _run_locked(root: Path) -> bool:
    try:
        rid = (root / ".lab" / "current").read_text(encoding="utf-8").strip()
        state = json.loads((root / ".lab" / "runs" / rid / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return bool(state.get("tests_locked")) and state.get("phase") != "DONE"


if __name__ == "__main__":
    sys.exit(main())
