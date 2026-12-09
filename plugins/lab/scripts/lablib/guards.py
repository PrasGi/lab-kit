# plugins/lab/scripts/lablib/guards.py
"""PreToolUse decisions: test lock, bash guard, .lab read guard, file ownership,
secret scan and the stop flag. Pure functions over the hook event, so they are
cheap (regex plus one state read) and easy to test.

A subagent is recognised by `agent_type` in the hook input. When the field is
missing, rules that matter fall back to the run phase, so a guard never relies
on knowing who is calling.
"""
from __future__ import annotations

import json
import os
import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from .common import (
    JSONDict,
    canon,
    case_insensitive_fs,
    glob_regex,
    lab_home,
    load_config,
    load_state,
    matches_any,
    phase_at_least,
    rel_to_root,
    run_dir,
    save_state,
)
from . import dbguard
from .testlock import CONFIG_PATTERNS

EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
READ_TOOLS = {"Read", "Grep", "Glob", "NotebookRead"}
HELDOUT_READERS = {"test-author", "test-runner"}
LAB_AGENTS = {
    "explorer", "ds-scanner", "baseline-tests", "reproducer", "impact-analyst", "planner", "test-author",
    "implementer", "rev-code", "rev-security", "rev-ui-code", "rev-cross", "test-runner", "ui-validator",
    "judge", "diagnostician", "ux-designer", "ux-reviewer", "ux-scanner", "bug-scribe", "curator",
}

SECRET_PATTERNS: List[re.Pattern] = [
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"gh[ps]_[A-Za-z0-9]{36,}"),
    re.compile(r"sk-ant-[A-Za-z0-9\-_]{90,}"),
    re.compile(r"sk-[A-Za-z0-9]{48}"),
    re.compile(r"sk_live_[A-Za-z0-9]{10,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(postgres|postgresql|mysql|mongodb)(\+srv)?://[^:\s/]+:[^@\s]+@"),
]

DANGEROUS_BASH: List[re.Pattern] = [
    re.compile(r"\bgit\s+(commit|push|merge|rebase|cherry-pick|tag)\b"),
    re.compile(r"\bgit\s+reset\s+--hard\b"),
    re.compile(r"\bgit\s+clean\s+-[a-z]*f"),
    re.compile(r"\bgit\s+stash\b"),
    re.compile(r"\bgit\s+branch\s+-D\b"),
    re.compile(r"\brm\s+-[a-z]*r[a-z]*f?\s+(/|~|\$HOME|\.)(\s|$)"),
    re.compile(r"\brm\s+-[a-z]*f[a-z]*r\s+(/|~|\$HOME|\.)(\s|$)"),
]

COPY_VERBS = {"cp", "install", "rsync", "ln"}
WRITE_VERBS = {"tee", "cp", "mv", "rm", "truncate", "dd", "ln", "install", "patch", "chmod", "touch", "unlink", "rsync"}


@dataclass
class Decision:
    allow: bool
    reason: str = ""

    def as_hook_output(self) -> Optional[JSONDict]:
        if self.allow:
            return None
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": self.reason,
            }
        }


ALLOW = Decision(True)


def agent_name(event: JSONDict) -> Optional[str]:
    """'lab:implementer' -> 'implementer'; None for the main session."""
    raw = event.get("agent_type")
    if not raw or not isinstance(raw, str):
        return None
    return raw.split(":")[-1]


@dataclass
class Ctx:
    root: Path
    cwd: Path
    state: Optional[JSONDict]
    run_path: Optional[Path]
    config: JSONDict
    agent: Optional[str]
    agent_id: Optional[str] = None

    @property
    def lab_agent(self) -> bool:
        return self.agent in LAB_AGENTS

    @property
    def run_active(self) -> bool:
        return bool(self.state) and self.state.get("phase") != "DONE"  # type: ignore[union-attr]

    @property
    def locked_active(self) -> bool:
        st = self.state
        return bool(st and st.get("tests_locked") and phase_at_least(st, "P3") and st.get("phase") != "DONE")

    def locked_files(self) -> List[str]:
        """Locked paths, normalised like rel_to_root (lower-cased on case-insensitive volumes)."""
        if not self.run_path:
            return []
        mf = self.run_path / "testlock.json"
        if not mf.exists():
            return []
        try:
            files = json.loads(mf.read_text(encoding="utf-8")).get("files", {})
        except (OSError, json.JSONDecodeError):
            return []
        return [canon(str(f), self.root) for f in files]

    @property
    def current_run(self) -> Optional[str]:
        return str(self.state.get("run_id")) if self.state else None


def build_ctx(event: JSONDict, root: Path) -> Ctx:
    cwd = Path(str(event.get("cwd") or root))
    rp = run_dir(root)
    state = None
    if rp:
        try:
            state = load_state(rp)
        except (OSError, json.JSONDecodeError):
            state = None
    try:
        cfg = load_config(root)
    except Exception:  # noqa: BLE001 - a broken config must not crash every tool call
        from .common import DEFAULT_CONFIG

        cfg = DEFAULT_CONFIG
    aid = event.get("agent_id")
    return Ctx(
        root=root, cwd=cwd, state=state, run_path=rp, config=cfg,
        agent=agent_name(event), agent_id=str(aid) if aid else None,
    )


# ------------------------------------------------------------------ checks

def check_stop(ctx: Ctx) -> Decision:
    if ctx.lab_agent and (ctx.root / ".lab" / "STOP").exists():
        return Decision(False, "lab: /lab:stop was called. Finish now: write result.json with status 'stopped' and end.")
    return ALLOW


def _is_locked(rel: str, ctx: Ctx) -> bool:
    if rel in ctx.locked_files():
        return True
    pats = [p.lower() for p in CONFIG_PATTERNS] if case_insensitive_fs(os.path.realpath(str(ctx.root))) else CONFIG_PATTERNS
    return matches_any(rel, pats)


def _hits_locked(rel: str, ctx: Ctx) -> bool:
    """A write target hits the lock when it is a locked file, a folder holding one,
    or a glob matching one."""
    if _is_locked(rel, ctx):
        return True
    locked = ctx.locked_files()
    if rel in ("", "."):
        return bool(locked)
    if any(f.startswith(rel.rstrip("/") + "/") for f in locked):
        return True
    if any(ch in rel for ch in "*?["):
        rx = glob_regex(rel)
        return any(rx.match(f) for f in locked)
    return False


def _in_lab_home(path: str, cwd: Path) -> bool:
    p = Path(path) if Path(path).is_absolute() else cwd / path
    home = os.path.realpath(str(lab_home()))
    real = os.path.realpath(str(p))
    return real == home or real.startswith(home + os.sep)


def _lab_write_allowed(rel: str, ctx: Ctx) -> bool:
    """Where a lab subagent may write inside .lab/: its own results, evidence,
    held-out tests (test-author, before the lock), epics (planner) and memory
    proposals (curator)."""
    cur = ctx.current_run
    agent = ctx.agent or ""
    if cur:
        base = f".lab/runs/{canon(cur, ctx.root)}/"
        if rel.startswith(base + f"results/{agent}/") or rel.startswith(base + "evidence/"):
            return True
        if rel == base + "contracts.md" and agent == "planner":
            return True
        if rel.startswith(base + "heldout/") and agent == "test-author" and not ctx.locked_active:
            return True
    if rel.startswith(".lab/epics/") and agent in ("planner", "explorer", "impact-analyst"):
        return True
    if rel.startswith(".lab/memory/proposals/") and agent == "curator":
        return True
    return False


MEMORY_DENIED = (
    "lab guard: lessons change only through `lab.py memory apply`, run by the orchestrator. "
    "Write your proposed changes to your results folder instead."
)


def _is_memory_store(rel: str) -> bool:
    return rel.startswith(".claude/lab/memory/")


def check_lab_state(tool: str, tin: JSONDict, ctx: Ctx) -> Decision:
    """Subagents may not rewrite lab's own state: state.json, the lock manifest, ~/.lab."""
    if tool not in EDIT_TOOLS or not ctx.lab_agent:
        return ALLOW
    path = str(tin.get("file_path") or tin.get("notebook_path") or "")
    if not path:
        return ALLOW
    if _in_lab_home(path, ctx.cwd):
        return Decision(False, "lab guard: ~/.lab holds lab's own locks and lock escrow; agents never write there.")
    rel = rel_to_root(path, ctx.root, ctx.cwd)
    if rel is not None and (rel == ".lab" or rel.startswith(".lab/")) and not _lab_write_allowed(rel, ctx):
        return Decision(False, f"lab guard: {rel} is lab state. Write only your result.json in your results folder.")
    if rel is not None and _is_memory_store(rel):
        return Decision(False, MEMORY_DENIED)
    return ALLOW


def check_test_lock_edit(tool: str, tin: JSONDict, ctx: Ctx) -> Decision:
    if tool not in EDIT_TOOLS or not ctx.locked_active:
        return ALLOW
    path = tin.get("file_path") or tin.get("notebook_path")
    if not path:
        return ALLOW
    rel = rel_to_root(str(path), ctx.root, ctx.cwd)
    if rel is None:
        return ALLOW
    if _hits_locked(rel, ctx):
        return Decision(
            False,
            f"lab test lock: {rel} is a locked test or test config. Do not change tests to make them pass. "
            "If the test or spec looks wrong, stop and write result.json with status 'escalated' and your reason.",
        )
    return ALLOW


SEGMENT_SPLIT = re.compile(r"\n|;|&&|\|\||(?<!>)\|(?!\|)")
REDIRECT_TARGET = re.compile(r"(?:^|[^0-9&<>])(?:&>|[0-9]?>{1,2})\|?\s*([^\s;&|<>]+)")
INPLACE = re.compile(r"\b(sed|perl|ruby|gsed)\b[^\n]*?\s-[a-zA-Z.]*i|\s--in-place\b")
SCRIPT_WRITE = re.compile(
    r"\bopen\([^\n]*?,\s*(?:mode\s*=\s*)?['\"][wax][+bt]*['\"]|\bopen\([^\n]*?,\s*(?:mode\s*=\s*)?['\"]r\+|"
    r"\b(write_text|write_bytes|writeFile|writeFileSync|appendFile|appendFileSync|unlink|unlinkSync|rmSync|"
    r"rmtree|rename|renameSync|copyFile|copyFileSync|truncate|os\.remove|shutil\.\w+)\s*\("
)
GIT_WRITE = re.compile(r"\bgit\s+(checkout|restore|apply|am|mv|rm|switch|stash)\b")


def _tokens(text: str) -> List[str]:
    try:
        return shlex.split(text, posix=True)
    except ValueError:
        return text.split()


def _path_candidates(text: str) -> List[str]:
    out: List[str] = []
    for tok in _tokens(text):
        for chunk in re.split(r"[;&|<>=]+", tok.strip("'\"")):
            # a parenthesis inside a path ("app/(dashboard)/x") is part of the path; elsewhere
            # ("open('x'", "$(cmd", "(cd") it separates code from the path
            for part in re.split(r"(?<!/)\(|\)(?!/)", chunk):
                part = part.strip("'\"")
                if part and not part.startswith("-"):
                    out.append(part)
    out.extend(re.findall(r"['\"]([^'\"\s]+\.[A-Za-z0-9]+)['\"]", text))
    return out


def _expand(target: str, env: Dict[str, str]) -> str:
    return re.sub(r"\$\{?(\w+)\}?", lambda m: env.get(m.group(1), m.group(0)), target)


def write_targets(command: str, scripts: bool = True) -> List[str]:
    """Paths a shell command may write, per segment: redirect targets always;
    every path-like token when the segment writes in place, by script, by a
    file verb or by a git command. Variables set in the command are expanded.
    scripts=False leaves out the paths that only an inline script mentions."""
    env = dict(re.findall(r"(?:^|[\s;&])([A-Za-z_]\w*)=([^\s;&|]+)", command))
    targets: List[str] = []
    if scripts and SCRIPT_WRITE.search(command):
        # Inline scripts (python -c, node -e, heredocs) can hold the path in a variable
        # on another statement, so every path in the whole command counts.
        targets.extend(_path_candidates(command))
    for seg in SEGMENT_SPLIT.split(command):
        seg = seg.strip()
        if not seg:
            continue
        targets.extend(_expand(t.strip("'\""), env) for t in REDIRECT_TARGET.findall(seg))
        # what is read through "<" is input, never a write target
        seg_no_input = re.sub(r"(?<![<0-9])<\s*[^\s;&|<>]+", " ", seg)
        toks = _tokens(seg_no_input)
        names = [t.rsplit("/", 1)[-1] for t in toks]
        copy_verb = next((n for n in names if n in COPY_VERBS), None)
        other_verb = any(n in WRITE_VERBS and n not in COPY_VERBS for n in names)
        by_script = scripts and SCRIPT_WRITE.search(seg)
        if copy_verb and not other_verb and not (INPLACE.search(seg) or by_script):
            # cp/install/rsync/ln write only their last argument
            args = [t for t in toks[names.index(copy_verb) + 1:] if not t.startswith("-")]
            if args:
                targets.append(_expand(args[-1], env))
            continue
        if other_verb or INPLACE.search(seg) or by_script or GIT_WRITE.search(seg) or re.search(r"\bof=", seg):
            targets.extend(_expand(t, env) for t in _path_candidates(seg_no_input))
    return targets


def _cd_dirs(command: str) -> List[str]:
    return re.findall(r"(?:^|[;&|\s])(?:cd|pushd)\s+([^\s;&|]+)", command)


LAB_CONTROL = re.compile(
    r"\blab\.py\b[^\n;&|]*?\s(lock-tests|flag|clean|run\s+(new|phase|tasks|loop)|memory\s+(ingest|apply)|db\s+(allow-write|revoke))\b"
)
LAB_PASSING = re.compile(r"\blab\.py\b[^\n;&|]*--status\s+passing|--by\s+test-runner")
LAB_CLAIM = re.compile(r"^\s*(?:\S*/)?python3?\s+\S*lab\.py\s+run\s+claim\s+([\w.-]+)\s*$")
LAB_HELDOUT = re.compile(r"\blab\.py\b[^\n;&|]*\sheldout\s+(install|remove)\b")
LAB_RESTORE = re.compile(r"\blab\.py\b[^\n;&|]*\ssnapshot\s+restore\b")


def _patch_paths(command: str, cwd: Path) -> Optional[List[str]]:
    """Paths a patch file touches, or None when it cannot be read."""
    files = [t for t in _tokens(command) if t.endswith((".diff", ".patch")) or t.startswith("/tmp/")]
    if not files:
        return None
    out: List[str] = []
    for f in files:
        p = Path(f) if Path(f).is_absolute() else cwd / f
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        for m in re.finditer(r"^(?:\+\+\+ b/|--- a/|rename (?:from|to) )(\S+)", text, re.M):
            out.append(m.group(1))
    return out


def _resolve_targets(command: str, ctx: Ctx, scripts: bool = True) -> List[str]:
    """Project-relative write targets, tried from cwd and every cd/pushd folder."""
    bases = [ctx.cwd] + [ctx.cwd / d for d in _cd_dirs(command)]
    out: List[str] = []
    for target in write_targets(command, scripts):
        for base in bases:
            rel = rel_to_root(target, ctx.root, base)
            if rel is not None:
                out.append(rel)
    return out


def check_bash(tin: JSONDict, ctx: Ctx) -> Decision:
    command = str(tin.get("command") or "")
    if not command:
        return ALLOW
    if ctx.lab_agent or ctx.run_active:
        for pat in DANGEROUS_BASH:
            if pat.search(command):
                return Decision(
                    False,
                    "lab bash guard: lab never commits, pushes, rewrites history or deletes broadly. "
                    "Leave git to the programmer. Blocked: " + pat.pattern,
                )
    claim = LAB_CLAIM.search(command) if ctx.lab_agent else None
    if claim:
        return claim_task(claim.group(1), ctx)
    if ctx.lab_agent and LAB_HELDOUT.search(command):
        alone = not re.search(r"[;&|`]|\$\(|\n", command.strip())
        phase = str((ctx.state or {}).get("phase"))
        if ctx.agent == "test-runner" and phase == "P5" and alone:
            return ALLOW
        return Decision(False, "lab guard: only test-runner installs or removes held-out tests, in P5, "
                               "with `lab.py heldout install|remove` as the whole command.")
    if ctx.lab_agent:
        if LAB_CONTROL.search(command) or LAB_RESTORE.search(command):
            return Decision(False, "lab guard: only the orchestrator changes run phase, tasks, the lock or flags.")
        if LAB_PASSING.search(command) and ctx.agent != "test-runner":
            return Decision(False, "lab guard: only test-runner may mark a task passing.")
        for target in write_targets(command):
            if _in_lab_home(target, ctx.cwd):
                return Decision(False, "lab guard: ~/.lab holds lab's own locks and lock escrow; agents never write there.")
        for rel in _resolve_targets(command, ctx):
            if (rel == ".lab" or rel.startswith(".lab/")) and not _lab_write_allowed(rel, ctx):
                return Decision(False, f"lab guard: {rel} is lab state. Write only your result.json in your results folder.")
            if _is_memory_store(rel):
                return Decision(False, MEMORY_DENIED)
    if ctx.locked_active:
        if re.search(r"\bgit\s+(apply|am)\b|(^|[\s;&|])patch\s", command):
            touched = _patch_paths(command, ctx.cwd)
            if touched is None or any(_hits_locked(canon(t, ctx.root), ctx) for t in touched):
                return Decision(False, "lab test lock: this patch touches locked tests or cannot be read; edit source files with Edit.")
        locked = ctx.locked_files()
        basenames = {Path(p).name for p in locked}
        explicit = set(_resolve_targets(command, ctx, scripts=False))
        for rel in _resolve_targets(command, ctx):
            if rel in ("", ".") and rel not in explicit:
                # an inline script that names the project root (often via cd) is not writing the root itself
                continue
            if _hits_locked(rel, ctx):
                return Decision(
                    False,
                    f"lab test lock: this shell command would write {rel or 'the project root'}, which holds locked tests. "
                    "Escalate in result.json instead of changing tests.",
                )
        for target in write_targets(command):
            # a path still holding an unexpanded variable: fall back to the file name
            if "$" in target and Path(target).name.lower() in {b.lower() for b in basenames}:
                return Decision(False, f"lab test lock: this shell command may write {Path(target).name}, a locked test.")
        own = _ownership_for_bash(command, ctx)
        if not own.allow:
            return own
    return check_paths_readable([command], ctx, via_bash=True)


def _other_run_or_heldout(rel: str, ctx: Ctx) -> Optional[str]:
    m = re.match(r"^\.lab/runs/([^/]+)(/(.*))?$", rel)
    if not m:
        return None
    rid, rest = m.group(1), m.group(3) or ""
    current = ctx.state.get("run_id") if ctx.state else None
    if rest.startswith("heldout"):
        return "heldout"
    if ctx.agent and current and rid != current:
        return "other-run"
    return None


def _heldout_blocked(ctx: Ctx) -> bool:
    reader_ok = ctx.agent in HELDOUT_READERS
    in_blind_phase = bool(ctx.state) and phase_at_least(ctx.state, "P3") and not phase_at_least(ctx.state, "P5")  # type: ignore[arg-type]
    return (bool(ctx.agent) and not reader_ok) or (not ctx.agent and in_blind_phase)


HELDOUT_DENY = Decision(False, "lab read guard: held-out tests are hidden until P5. Work from the acceptance criteria.")


def check_paths_readable(paths: Sequence[str], ctx: Ctx, via_bash: bool = False) -> Decision:
    if any("heldout" in p.lower() for p in paths) and _heldout_blocked(ctx):
        return HELDOUT_DENY
    candidates: List[str] = []
    for p in paths:
        if via_bash:
            candidates.extend(re.findall(r"[^\s'\"]*\.lab/runs/[^\s'\";|&]*", p))
        else:
            candidates.append(p)
    for p in candidates:
        rel = rel_to_root(p, ctx.root, ctx.cwd)
        if rel is None:
            continue
        kind = _other_run_or_heldout(rel, ctx)
        if kind == "heldout" and _heldout_blocked(ctx):
            return HELDOUT_DENY
        if kind == "other-run":
            return Decision(False, "lab read guard: other runs' files are off limits to subagents; use your brief and contracts.md.")
    return ALLOW


def check_read(tool: str, tin: JSONDict, ctx: Ctx) -> Decision:
    if tool not in READ_TOOLS:
        return ALLOW
    paths = [str(tin[k]) for k in ("file_path", "path", "notebook_path") if tin.get(k)]
    if tin.get("pattern") and tool == "Glob":
        paths.append(str(tin["pattern"]))
    if tool in ("Grep", "Glob") and _heldout_blocked(ctx):
        # a recursive search from .lab, .lab/runs or the current run folder would reach heldout/
        for p in paths or ["."]:
            rel = rel_to_root(p, ctx.root, ctx.cwd)
            if rel is None:
                continue
            cur = ctx.current_run
            roots = {".lab", ".lab/runs"} | ({f".lab/runs/{canon(cur, ctx.root)}"} if cur else set())
            pattern = str(tin.get("pattern") or "")
            if rel in roots or (rel in ("", ".") and tool == "Glob" and ".lab" in pattern):
                return Decision(False, "lab read guard: search a narrower folder; .lab/runs holds hidden held-out tests.")
    return check_paths_readable(paths, ctx)


CLAIM_FIRST = Decision(
    False,
    "lab ownership guard: more than one task is in progress, so claim yours first: run "
    "`python3 <lab scripts>/lab.py run claim <task-id>` as its own command (the task id is in your brief).",
)


def _active_tasks(ctx: Ctx) -> List[JSONDict]:
    return [t for t in (ctx.state or {}).get("tasks", []) if t.get("status") == "in_progress"]


def _must_claim(ctx: Ctx) -> bool:
    """An implementer that has not claimed a task while several run would see every task's files."""
    st = ctx.state
    if not st or st.get("phase") not in ("P3", "P4") or ctx.agent != "implementer":
        return False
    active = _active_tasks(ctx)
    mine = [t for t in active if ctx.agent_id and t.get("agent_id") == ctx.agent_id]
    return len(active) > 1 and not mine


def _owned(ctx: Ctx) -> Optional[List[str]]:
    """Files the calling implementer may change, or None when ownership does not apply."""
    st = ctx.state
    if not st or st.get("phase") not in ("P3", "P4") or ctx.agent not in (None, "implementer"):
        return None
    active = _active_tasks(ctx)
    if not active:
        return None
    mine = [t for t in active if ctx.agent_id and t.get("agent_id") == ctx.agent_id]
    return [canon(str(f), ctx.root) for t in (mine or active) for f in t.get("files", [])]


def claim_task(task_id: str, ctx: Ctx) -> Decision:
    """`lab.py run claim <id>` by an implementer: bind its agent id to that in-progress task."""
    if ctx.agent != "implementer" or not ctx.agent_id or not ctx.run_path or not ctx.state:
        return ALLOW
    st = load_state(ctx.run_path)
    for t in st.get("tasks", []):
        if str(t.get("id")) != task_id:
            continue
        owner = t.get("agent_id")
        if owner and owner != ctx.agent_id:
            return Decision(False, f"lab ownership guard: task {task_id} is already claimed by another implementer.")
        if t.get("status") != "in_progress":
            return Decision(False, f"lab ownership guard: task {task_id} is not in progress; check the id in your brief.")
        t["agent_id"] = ctx.agent_id
        save_state(ctx.run_path, st)
        return ALLOW
    return ALLOW


def _owned_ok(rel: str, owned: List[str], ctx: Ctx) -> bool:
    if rel.startswith(".lab/") or rel in owned or matches_any(rel, owned):
        return True
    # new test files for helpers are allowed (they never count as proof)
    helper_pats = list(ctx.config.get("tests", {}).get("locked", []))  # type: ignore[union-attr]
    return matches_any(rel, helper_pats) and not _is_locked(rel, ctx)


def _ownership_denied(rel: str, owned: List[str]) -> Decision:
    return Decision(
        False,
        f"lab ownership guard: {rel} is not in the files your task owns ({', '.join(sorted(set(owned))) or 'none'}). "
        "If the plan is wrong, return BLOCKED in result.json instead of editing other files.",
    )


def check_db_write(tool: str, tin: JSONDict, ctx: Ctx) -> Decision:
    if not tool.startswith("mcp__") or not dbguard.is_db_write(tool, tin, ctx.config):
        return ALLOW
    if ctx.lab_agent:
        return Decision(False, "lab DB guard: lab agents never write to a database. Describe the test data you need "
                               "in your result; the orchestrator asks the user and seeds it.")
    if dbguard.active_grant(ctx.root):
        return ALLOW
    return Decision(
        False,
        "lab DB guard: database writes need proof that the target is dev and the user's yes. Call a read-only "
        "list-databases first, then `lab.py db allow-write --databases <names>`; ask the user, naming the target, "
        "collections and document count; seed with a manifest, a revert script and a dry run.",
    )


REPO_WRITERS = {"implementer", "test-author", "reproducer"}


def check_read_only_role(tool: str, tin: JSONDict, ctx: Ctx) -> Decision:
    """Every other lab agent has Write only to save its own results: inside the project it may write .lab/ alone."""
    if tool not in EDIT_TOOLS or not ctx.lab_agent or ctx.agent in REPO_WRITERS:
        return ALLOW
    path = str(tin.get("file_path") or tin.get("notebook_path") or "")
    rel = rel_to_root(path, ctx.root, ctx.cwd) if path else None
    if rel is None or rel == ".lab" or rel.startswith(".lab/"):
        return ALLOW
    return Decision(
        False,
        f"lab guard: {ctx.agent} does not change project files. Write only your results in "
        f".lab/runs/<run-id>/results/{ctx.agent}/, and report what should change instead.",
    )


def check_ownership(tool: str, tin: JSONDict, ctx: Ctx) -> Decision:
    if tool not in EDIT_TOOLS:
        return ALLOW
    path = str(tin.get("file_path") or tin.get("notebook_path") or "")
    in_lab = (rel_to_root(path, ctx.root, ctx.cwd) or "").startswith(".lab/")
    if _must_claim(ctx) and not in_lab:
        return CLAIM_FIRST
    owned = _owned(ctx)
    path = tin.get("file_path") or tin.get("notebook_path")
    rel = rel_to_root(str(path), ctx.root, ctx.cwd) if path else None
    if owned is None or rel is None or _owned_ok(rel, owned, ctx):
        return ALLOW
    return _ownership_denied(rel, owned)


def _ownership_for_bash(command: str, ctx: Ctx) -> Decision:
    owned = _owned(ctx)
    if owned is None or ctx.agent != "implementer":
        return ALLOW
    if _must_claim(ctx) and any(not rel.startswith(".lab/") for rel in _resolve_targets(command, ctx) if rel):
        return CLAIM_FIRST
    for rel in _resolve_targets(command, ctx):
        if rel in ("", "."):
            continue
        p = ctx.root / rel
        # only things that are files: an existing path, or a new name with an extension in an existing folder
        # (sed scripts such as 's/a/b/' and flags are not files)
        if not (p.exists() or (Path(rel).suffix and p.parent.is_dir())):
            continue
        if not _owned_ok(rel, owned, ctx):
            return _ownership_denied(rel, owned)
    return ALLOW


def check_secrets(tool: str, tin: JSONDict) -> Decision:
    if tool not in EDIT_TOOLS:
        return ALLOW
    path = str(tin.get("file_path") or "")
    if path.endswith(".env.example") or "/fixtures/" in path:
        return ALLOW
    text = "\n".join(str(tin.get(k) or "") for k in ("content", "new_string"))
    for edit in tin.get("edits") or []:  # MultiEdit
        if isinstance(edit, dict):
            text += "\n" + str(edit.get("new_string") or "")
    for pat in SECRET_PATTERNS:
        if pat.search(text):
            return Decision(False, "lab secret scan: this edit contains what looks like a secret. Use an env var or a secret manager.")
    return ALLOW


def pre_tool_use(event: JSONDict, root: Path) -> Decision:
    tool = str(event.get("tool_name") or "")
    tin = event.get("tool_input") or {}
    if not isinstance(tin, dict):
        tin = {}
    ctx = build_ctx(event, root)
    checks = [
        lambda: check_stop(ctx),
        lambda: check_secrets(tool, tin),
        lambda: check_db_write(tool, tin, ctx),
        lambda: check_lab_state(tool, tin, ctx),
        lambda: check_test_lock_edit(tool, tin, ctx),
        lambda: check_read_only_role(tool, tin, ctx),
        lambda: check_ownership(tool, tin, ctx),
        lambda: check_read(tool, tin, ctx),
        lambda: check_bash(tin, ctx) if tool == "Bash" else ALLOW,
    ]
    for check in checks:
        d = check()
        if not d.allow:
            return d
    return ALLOW
