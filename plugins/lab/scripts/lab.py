#!/usr/bin/env python3
# plugins/lab/scripts/lab.py
"""lab command line: the deterministic half of /lab:work.

Agents and the orchestrator call these subcommands through Bash; every one
prints JSON so the caller never has to parse prose. Stdlib only, Python 3.9+.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lablib import anticheat, crossreview, dbguard, findings, memory, prdcheck, schedule, testlock, ux  # noqa: E402
from lablib.common import (  # noqa: E402
    PHASES,
    LabError,
    ensure_lab_dir,
    epics_dir,
    load_config,
    load_state,
    new_run,
    project_root,
    run_dir,
    runs_dir,
    save_state,
)
from lablib.runtime import acquire_slot, release_slot, release_slots_of, restore, snapshot, watchdog  # noqa: E402

EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


def out(obj: object, code: int = 0) -> int:
    print(json.dumps(obj, indent=2, sort_keys=True, default=str))
    return code


def _git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=str(root), capture_output=True, text=True)


def working_diff(root: Path, base: Optional[str] = None) -> str:
    """Diff of the working tree against base (default HEAD), untracked files included."""
    ref = base or ("HEAD" if _git(root, "rev-parse", "--verify", "-q", "HEAD").returncode == 0 else EMPTY_TREE)
    diff = _git(root, "diff", ref, "--no-color", "--", ".", ":(exclude).lab").stdout
    untracked = _git(root, "ls-files", "--others", "--exclude-standard").stdout.split()
    for rel in untracked:
        part = subprocess.run(
            ["git", "diff", "--no-index", "--no-color", "/dev/null", rel], cwd=str(root), capture_output=True, text=True
        ).stdout
        diff += part.replace(f"+++ b/{rel}", f"+++ b/{rel}")
    return diff


def need_run(root: Path, run_id: Optional[str]) -> Path:
    rp = run_dir(root, run_id)
    if not rp:
        raise LabError("no current run: start one with `lab.py run new`")
    return rp


# ---------------------------------------------------------------- commands

def cmd_init_dir(a: argparse.Namespace, root: Path) -> int:
    return out({"lab_dir": str(ensure_lab_dir(root))})


def cmd_doctor(a: argparse.Namespace, root: Path) -> int:
    cfg = load_config(root)
    tools = {t: bool(shutil.which(t)) for t in ("git", "semgrep", "gitleaks", "osv-scanner", "ast-grep", "codex", "orca", "openspec", "npx")}
    probe = crossreview.default_probe()
    rungs = crossreview.choose_rungs(list(cfg["cross_review"]["order"]), probe)  # type: ignore[index]
    gpt_model, gpt_source = crossreview.resolve_model(cfg["cross_review"].get("model"))  # type: ignore[union-attr]
    in_git = _git(root, "rev-parse", "--is-inside-work-tree").stdout.strip() == "true"
    warnings: List[str] = []
    if not in_git:
        warnings.append("not a git repository: diffs and the review fingerprint need git")
    if not cfg["tests"]["command"]:  # type: ignore[index]
        warnings.append("tests.command is not set in lab.config.yaml; /lab:init can detect it")
    for t in ("semgrep", "gitleaks", "osv-scanner"):
        if not tools[t]:
            warnings.append(f"{t} not installed: rev-security will report that scan as not run")
    return out({"root": str(root), "git": in_git, "tools": tools, "cross_review": rungs, "warnings": warnings,
                "gpt_model": gpt_model, "gpt_model_source": gpt_source,
                "python": sys.version.split()[0]})


def cmd_run(a: argparse.Namespace, root: Path) -> int:
    if a.action == "new":
        rp = new_run(root, a.kind or "bug", a.title or "", a.lane or "normal")
        return out({"run_id": rp.name, "path": str(rp)})
    rp = need_run(root, a.run)
    st = load_state(rp)
    if a.action == "status":
        return out(st)
    if a.action == "phase":
        if a.value not in PHASES:
            raise LabError(f"unknown phase {a.value}; one of {PHASES}")
        if a.value == "P3" and not st.get("tests_locked") and st.get("lane") != "light":
            raise LabError("tests are not locked yet: run `lab.py lock-tests` at the end of P2")
        st["phase"] = a.value
        st.setdefault("events", []).append({"ts": time.time(), "phase": a.value})
    elif a.action == "tasks":
        tasks = json.loads(Path(a.value).read_text(encoding="utf-8")) if a.value else []
        for t in tasks:
            t.setdefault("status", "pending")
            t.setdefault("wave", 1)
        if a.append:
            known = {str(t["id"]) for t in st.get("tasks", [])}
            dup = sorted(str(t["id"]) for t in tasks if str(t["id"]) in known)
            if dup:
                raise LabError(f"tasks already exist: {', '.join(dup)}; --append adds new ids only")
            tasks = list(st.get("tasks", [])) + tasks
        st["tasks"] = tasks
    elif a.action == "reopen":
        if not a.reason:
            raise LabError("run reopen needs --reason: the user's correction, in their words")
        st["phase"] = "P2"
        st["loops"] = 0
        st.setdefault("events", []).append({"ts": time.time(), "phase": "P2", "reopen": a.reason})
    elif a.action == "claim":
        if not any(str(t["id"]) == a.value for t in st.get("tasks", [])):
            raise LabError(f"no task {a.value}")
        return out({"claimed": a.value, "note": "the hook binds your agent to this task"})
    elif a.action == "task":
        tid, status = a.value, a.status
        allowed = {"pending", "in_progress", "implemented", "failed", "blocked", "escalated"}
        if status == "passing" and a.by != "test-runner":
            raise LabError("only test-runner may set a task to passing (pass --by test-runner from that agent)")
        if status not in allowed | {"passing"}:
            raise LabError(f"bad status {status}")
        for t in st.get("tasks", []):
            if str(t["id"]) == tid:
                t["status"] = status
                if a.agent_id:
                    t["agent_id"] = a.agent_id
                break
        else:
            raise LabError(f"no task {tid}")
    elif a.action == "loop":
        st["loops"] = int(st.get("loops", 0)) + 1
        limit = int(load_config(root)["review"]["fix_loops"])  # type: ignore[index]
        save_state(rp, st)
        return out({"loops": st["loops"], "limit": limit, "escalate": st["loops"] > limit})
    save_state(rp, st)
    return out({"ok": True, "phase": st["phase"]})


def cmd_lock(a: argparse.Namespace, root: Path) -> int:
    rp = need_run(root, a.run)
    st = load_state(rp)
    if st.get("tests_locked") and not a.force:
        raise LabError("tests are already locked for this run; relocking would bless edited tests. "
                       "Use --force only after the user approved a test change.")
    res = testlock.lock(root, rp)
    st["tests_locked"] = True
    save_state(rp, st)
    return out(res)


def cmd_verify(a: argparse.Namespace, root: Path) -> int:
    rp = need_run(root, a.run)
    res = testlock.verify(root, rp)
    return out(res, 0 if res["ok"] else 1)


def _known_text(root: Path, diff: str, rp: Optional[Path], base: Optional[str]) -> str:
    """Base versions of the changed source files plus the run's contracts."""
    ref = base or "HEAD"
    parts = []
    for fd in anticheat.parse_unified_diff(diff):
        shown = _git(root, "show", f"{ref}:{fd.path}")
        if shown.returncode == 0:
            parts.append(shown.stdout)
    if rp and (rp / "contracts.md").exists():
        parts.append((rp / "contracts.md").read_text(encoding="utf-8", errors="replace"))
    return "\n".join(parts)


def cmd_anticheat(a: argparse.Namespace, root: Path) -> int:
    diff = Path(a.diff).read_text(encoding="utf-8") if a.diff else working_diff(root, a.base)
    rp = run_dir(root, a.run)
    locked: List[str] = []
    if rp and (rp / "testlock.json").exists():
        locked = list(json.loads((rp / "testlock.json").read_text(encoding="utf-8"))["files"])
        if not a.diff:
            diff = testlock.rebase_locked(diff, root, rp)
    flags = anticheat.scan(diff, locked, anticheat.read_test_sources(root, locked),
                           known_text=_known_text(root, diff, rp, a.base))
    blockers = [f for f in flags if f["severity"] == "blocker"]
    return out({"flags": flags, "blockers": len(blockers)}, 1 if blockers else 0)


def cmd_merge(a: argparse.Namespace, root: Path) -> int:
    diff = Path(a.diff).read_text(encoding="utf-8") if a.diff else working_diff(root, a.base)
    groups = []
    names = []
    for p in sorted(Path(a.results).glob("*/findings.json")):
        names.append(p.parent.name)
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            groups.append([{"reviewer": p.parent.name, "dropped_because": "findings.json is not valid JSON"}])
            continue
        groups.append(data if isinstance(data, list) else data.get("findings", []))
    res = findings.merge(groups, diff, names)
    return out({**res, "counts": {k: len(v) for k, v in res.items()}}, 1 if res["blockers"] else 0)


def cmd_heldout(a: argparse.Namespace, root: Path) -> int:
    rp = need_run(root, a.run)
    if a.action == "install":
        return out(testlock.heldout_install(root, rp, str(load_state(rp).get("phase"))))
    return out(testlock.heldout_remove(root, rp))


def cmd_findings(a: argparse.Namespace, root: Path) -> int:
    diff = Path(a.diff).read_text(encoding="utf-8") if a.diff else working_diff(root, a.base)
    path = Path(a.file)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return out({"ok": False, "errors": [{"index": None, "errors": [f"cannot read {path}: {exc}"]}]}, 1)
    items = data if isinstance(data, list) else data.get("findings", []) if isinstance(data, dict) else []
    res = findings.check(items, diff, path.parent.name)
    return out(res, 0 if res["ok"] else 1)


def cmd_prd_check(a: argparse.Namespace, root: Path) -> int:
    d = epics_dir(root) / a.epic
    prd = (d / "prd.md").read_text(encoding="utf-8")
    slices = None
    if (d / "slices.json").exists():
        slices = json.loads((d / "slices.json").read_text(encoding="utf-8"))
    res = prdcheck.check(prd, slices)
    return out(res, 0 if res["ok"] else 1)


def cmd_next(a: argparse.Namespace, root: Path) -> int:
    rp = need_run(root, a.run)
    st = load_state(rp)
    cfg = load_config(root)
    free = a.free_heavy if a.free_heavy is not None else int(cfg["slots"]["heavy"])  # type: ignore[index]
    res = schedule.ready(st.get("tasks", []), free, a.max_parallel)
    if res.get("done") and st.get("phase") == "P3":
        res["reason"] = "every task is implemented: run `run phase P4` and spawn the reviewers"
    return out(res)


def cmd_slot(a: argparse.Namespace, root: Path) -> int:
    if a.action == "acquire":
        slots = int(load_config(root)["slots"]["heavy"])  # type: ignore[index]
        ttl = int(load_config(root)["slots"].get("ttl_minutes", 90)) * 60  # type: ignore[union-attr]
        name = acquire_slot(a.owner or "lab", slots, ttl_seconds=ttl)
        return out({"slot": name}, 0 if name else 3)
    if a.name:
        return out({"released": release_slot(a.name)})
    if a.owner:
        return out({"released": release_slots_of(a.owner)})
    raise LabError("slot release needs --name <lock name> or --owner <the owner used at acquire>")


def cmd_watchdog(a: argparse.Namespace, root: Path) -> int:
    alerts = watchdog(root, load_config(root))
    return out({"alerts": alerts}, 1 if alerts else 0)


def cmd_snapshot(a: argparse.Namespace, root: Path) -> int:
    rp = need_run(root, a.run)
    if a.action == "take":
        return out(snapshot(root, rp, a.task, a.files))
    return out(restore(root, rp, a.task))


def cmd_cross(a: argparse.Namespace, root: Path) -> int:
    cfg = load_config(root)["cross_review"]
    rp = need_run(root, a.run)
    prompt = Path(a.prompt_file).read_text(encoding="utf-8")
    plan = crossreview.choose_rungs(list(cfg["order"]), crossreview.default_probe())  # type: ignore[index]
    model, source = crossreview.resolve_model(cfg.get("model"))  # type: ignore[arg-type]
    log = {"skipped": plan["skipped"], "tried": [], "model": model, "model_source": source}
    out_dir = rp / "results" / "rev-cross"
    for rung in plan["try"]:  # type: ignore[union-attr]
        if rung == "opus":
            log["ran"] = "opus"
            log["note"] = "spawn the rev-cross agent (Opus, fresh context) with the same brief"
            break
        fn = crossreview.run_orca if rung == "orca" else crossreview.run_codex
        res = fn(root, prompt, out_dir, model, int(cfg.get("timeout_seconds", 900)))  # type: ignore[union-attr]
        log["tried"].append({"rung": rung, "ok": res.ok, "why": res.why})
        if res.ok:
            (out_dir / "findings.json").write_text(json.dumps(res.findings, indent=2), encoding="utf-8")
            log["ran"] = rung
            break
    back = crossreview.gpt_blocked_until()
    if back:
        log["gpt_back_at"] = time.strftime("%Y-%m-%d %H:%M", time.localtime(back))
    (out_dir).mkdir(parents=True, exist_ok=True)
    (out_dir / "ladder.json").write_text(json.dumps(log, indent=2), encoding="utf-8")
    return out(log)


def cmd_flag(a: argparse.Namespace, root: Path) -> int:
    flag = ensure_lab_dir(root) / "STOP"
    if a.action == "stop":
        flag.write_text(time.strftime("%Y-%m-%d %H:%M:%S") + "\n", encoding="utf-8")
        return out({"stopped": True})
    if flag.exists():
        flag.unlink()
    return out({"stopped": False})


def cmd_clean(a: argparse.Namespace, root: Path) -> int:
    cfg = load_config(root)["retention"]
    keep_n, keep_days = int(cfg["runs"]), int(cfg["days"])  # type: ignore[index]
    runs = sorted((p for p in runs_dir(root).iterdir() if p.is_dir()), key=lambda p: p.name, reverse=True)
    cutoff = time.time() - keep_days * 86400
    current = (root / ".lab" / "current").read_text().strip() if (root / ".lab" / "current").exists() else None
    removable = [p for i, p in enumerate(runs) if i >= keep_n and p.stat().st_mtime < cutoff and p.name != current]
    if not a.yes:
        return out({"would_remove": [p.name for p in removable], "note": "rerun with --yes to delete"})
    for p in removable:
        shutil.rmtree(p)
    return out({"removed": [p.name for p in removable]})


def cmd_lane(a: argparse.Namespace, root: Path) -> int:
    th = load_config(root)["lanes"]["suggest_prd"]  # type: ignore[index]
    sig = json.loads(a.signals)
    reasons = []
    if int(sig.get("areas", 1)) > int(th["areas"]) - 1 and int(sig.get("areas", 1)) > 1:
        reasons.append(f"{sig['areas']} areas")
    if sig.get("migration"):
        reasons.append("a migration or new data model")
    if int(sig.get("files", 0)) >= int(th["files"]):
        reasons.append(f"about {sig['files']} files")
    if int(sig.get("waves", 1)) > int(th["waves"]):
        reasons.append(f"{sig['waves']} waves")
    if sig.get("product_decision"):
        reasons.append("an open product decision")
    if int(sig.get("open_questions", 0)) >= int(th["open_questions"]):
        reasons.append(f"{sig['open_questions']} open questions")
    if sig.get("has_prd"):
        reasons.append("you have a PRD")
    light = int(sig.get("files", 1)) <= 1 and not sig.get("behavior_change", True)
    lane = "prd" if reasons else ("light" if light else "normal")
    return out({"suggest": lane, "reasons": reasons, "ask_user": lane == "prd"})


def cmd_memory(a: argparse.Namespace, root: Path) -> int:
    cfg = load_config(root)
    if a.action == "ingest":
        if not a.file:
            raise LabError("memory ingest needs the incidents file (bug-scribe's incidents.json)")
        rp = run_dir(root, a.run)
        return out(memory.ingest(root, memory.read_items(Path(a.file)), rp.name if rp else None))
    if a.action == "brief":
        return out(memory.brief(root, cfg, list(a.files)))
    if a.action == "pending":
        return out(memory.pending(root, cfg))
    if a.action == "apply":
        if not a.file:
            raise LabError("memory apply needs the curator's ops file")
        return out(memory.apply(root, cfg, memory.read_payload(Path(a.file))))
    return out(memory.status(root))


def cmd_db(a: argparse.Namespace, root: Path) -> int:
    if a.action == "revoke":
        return out(dbguard.revoke(root))
    if a.action == "status":
        grant = dbguard.active_grant(root)
        return out({"granted": bool(grant), "evidence": (grant or {}).get("evidence", [])})
    cfg = load_config(root)
    databases = [s.strip() for s in a.databases.split(",") if s.strip()]
    minutes = a.minutes if a.minutes is not None else float(cfg["db"]["grant_minutes"])  # type: ignore[index]
    return out(dbguard.allow_write(root, cfg, databases, minutes))


def cmd_ux(a: argparse.Namespace, root: Path) -> int:
    if a.action == "rules":
        return out({"rules": ux.load_rules(root)})
    if not a.file:
        raise LabError("ux check needs the findings file (ux-reviewer's findings.json)")
    return out(ux.check(root, load_config(root), ux.read_findings(Path(a.file))))


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="lab")
    p.add_argument("--root", help="project root (default: git top level of cwd)")
    p.add_argument("--run", help="run id (default: current)")
    sub = p.add_subparsers(dest="cmd", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--run", default=argparse.SUPPRESS, help="run id (default: current)")
    _orig = sub.add_parser

    def add_parser(name: str, **kw: object) -> argparse.ArgumentParser:
        return _orig(name, parents=[common], **kw)  # type: ignore[arg-type]

    sub.add_parser = add_parser  # type: ignore[method-assign]
    sub.add_parser("init-dir")
    sub.add_parser("doctor")
    r = sub.add_parser("run")
    r.add_argument("action", choices=["new", "status", "phase", "tasks", "task", "loop", "reopen", "claim"])
    r.add_argument("--append", action="store_true", help="tasks: add new tasks, keep the existing ones")
    r.add_argument("--reason", help="reopen: the user's correction that reopens the run")
    r.add_argument("value", nargs="?")
    r.add_argument("--kind")
    r.add_argument("--title")
    r.add_argument("--lane")
    r.add_argument("--status")
    r.add_argument("--by")
    r.add_argument("--agent-id")
    lk = sub.add_parser("lock-tests")
    lk.add_argument("--force", action="store_true")
    sub.add_parser("verify-tests")
    ac = sub.add_parser("anticheat")
    ac.add_argument("--diff")
    ac.add_argument("--base")
    m = sub.add_parser("merge-findings")
    m.add_argument("results")
    m.add_argument("--diff")
    m.add_argument("--base")
    ho = sub.add_parser("heldout")
    ho.add_argument("action", choices=["install", "remove"])
    fc = sub.add_parser("findings")
    fc.add_argument("action", choices=["check"])
    fc.add_argument("file")
    fc.add_argument("--diff")
    fc.add_argument("--base")
    pc = sub.add_parser("prd-check")
    pc.add_argument("epic")
    n = sub.add_parser("next")
    n.add_argument("--free-heavy", type=int)
    n.add_argument("--max-parallel", type=int, default=4)
    s = sub.add_parser("slot")
    s.add_argument("action", choices=["acquire", "release"])
    s.add_argument("--owner")
    s.add_argument("--name")
    sub.add_parser("watchdog")
    sn = sub.add_parser("snapshot")
    sn.add_argument("action", choices=["take", "restore"])
    sn.add_argument("task")
    sn.add_argument("files", nargs="*")
    c = sub.add_parser("cross-review")
    c.add_argument("prompt_file")
    f = sub.add_parser("flag")
    f.add_argument("action", choices=["stop", "resume"])
    cl = sub.add_parser("clean")
    cl.add_argument("--yes", action="store_true")
    ln = sub.add_parser("lane")
    ln.add_argument("signals", help='JSON, e.g. {"areas":3,"migration":true,"files":12}')
    mem = sub.add_parser("memory")
    mem.add_argument("action", choices=["ingest", "brief", "pending", "apply", "status"])
    mem.add_argument("file", nargs="?", help="ingest: incidents.json; apply: ops.json")
    mem.add_argument("--files", nargs="*", default=[], help="brief: the task's owned files")
    d = sub.add_parser("db")
    d.add_argument("action", choices=["allow-write", "revoke", "status"])
    d.add_argument("--databases", default="", help="comma-separated names from a read-only list-databases call")
    d.add_argument("--minutes", type=float, help="how long the grant lasts (default: db.grant_minutes)")
    u = sub.add_parser("ux")
    u.add_argument("action", choices=["rules", "check"])
    u.add_argument("file", nargs="?", help="check: ux-reviewer findings.json")
    return p


HANDLERS = {
    "init-dir": cmd_init_dir, "doctor": cmd_doctor, "run": cmd_run, "lock-tests": cmd_lock,
    "verify-tests": cmd_verify, "anticheat": cmd_anticheat, "merge-findings": cmd_merge, "findings": cmd_findings,
    "heldout": cmd_heldout,
    "prd-check": cmd_prd_check, "next": cmd_next, "slot": cmd_slot, "watchdog": cmd_watchdog,
    "snapshot": cmd_snapshot, "cross-review": cmd_cross, "flag": cmd_flag, "clean": cmd_clean,
    "lane": cmd_lane, "memory": cmd_memory, "ux": cmd_ux, "db": cmd_db,
}


def main(argv: Optional[List[str]] = None) -> int:
    a = parser().parse_args(argv)
    root = Path(a.root).resolve() if a.root else project_root()
    try:
        return HANDLERS[a.cmd](a, root)
    except LabError as exc:
        return out({"error": str(exc)}, 2)


if __name__ == "__main__":
    sys.exit(main())
