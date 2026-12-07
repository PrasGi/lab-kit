# plugins/lab/scripts/lablib/crossreview.py
"""rev-cross ladder: GPT via Orca, then GPT via Codex CLI, then Opus.

The run never waits for GPT. A missing tool, a failed launch, a timeout or a
usage limit drops to the next rung, and the report records which rung ran and
why. A GPT rung that changed the working tree is discarded: review is read-only.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional

from .common import JSONDict, lab_home

LIMIT_RE = re.compile(
    r"(usage limit|rate limit|rate-limited|too many requests|\b429\b|quota exceeded|insufficient_quota|"
    r"you've hit your|try again (at|in) )",
    re.I,
)
RESET_RE = re.compile(r"try again (?:in|after)\s+(\d+)\s*(second|minute|hour)s?", re.I)


@dataclass
class Probe:
    orca: Callable[[], bool]
    codex: Callable[[], bool]


def default_probe() -> Probe:
    def orca_ok() -> bool:
        if not shutil.which("orca"):
            return False
        try:
            out = subprocess.run(["orca", "status", "--json"], capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            return False
        if out.returncode != 0:
            return False
        try:
            runtime = json.loads(out.stdout).get("result", {}).get("runtime", {})
        except json.JSONDecodeError:
            return False
        # Whether the codex agent is enabled is only known when worker-start runs;
        # a refusal there drops to the next rung.
        return bool(runtime.get("reachable"))

    def codex_ok() -> bool:
        if not shutil.which("codex"):
            return False
        try:
            out = subprocess.run(["codex", "login", "status"], capture_output=True, text=True, timeout=15)
        except (OSError, subprocess.TimeoutExpired):
            return False
        return out.returncode == 0 and "logged in" in (out.stdout + out.stderr).lower()

    return Probe(orca=orca_ok, codex=codex_ok)


def _limits_path() -> Path:
    return lab_home() / "limits.json"


def gpt_blocked_until(now: Optional[float] = None) -> Optional[float]:
    p = _limits_path()
    if not p.exists():
        return None
    try:
        until = float(json.loads(p.read_text(encoding="utf-8")).get("gpt_reset_at", 0))
    except (OSError, ValueError, json.JSONDecodeError):
        return None
    return until if until > (time.time() if now is None else now) else None


def record_limit(output: str, now: Optional[float] = None) -> float:
    """Save when GPT may be tried again (default: one hour)."""
    now = time.time() if now is None else now
    wait = 3600.0
    m = RESET_RE.search(output)
    if m:
        n, unit = int(m.group(1)), m.group(2).lower()
        wait = n * {"second": 1, "minute": 60, "hour": 3600}[unit]
    until = now + wait
    _limits_path().write_text(json.dumps({"gpt_reset_at": until}), encoding="utf-8")
    return until


def hit_limit(output: str) -> bool:
    return bool(LIMIT_RE.search(output))


def choose_rungs(order: List[str], probe: Probe, now: Optional[float] = None) -> Dict[str, object]:
    """Rungs to try in order, with the reason each skipped rung was skipped."""
    skipped: List[Dict[str, str]] = []
    plan: List[str] = []
    blocked = gpt_blocked_until(now)
    for rung in order:
        if rung in ("orca", "codex") and blocked:
            skipped.append({"rung": rung, "why": f"GPT usage limit, resets at {time.strftime('%H:%M', time.localtime(blocked))}"})
            continue
        if rung == "orca" and not probe.orca():
            skipped.append({"rung": rung, "why": "Orca not running or codex agent not enabled"})
            continue
        if rung == "codex" and not probe.codex():
            skipped.append({"rung": rung, "why": "Codex CLI missing or not signed in"})
            continue
        plan.append(rung)
    if "opus" not in plan:
        plan.append("opus")
    return {"try": plan, "skipped": skipped}


def tree_fingerprint(root: Path) -> str:
    """Hash of git status, the tracked diff and every untracked file's bytes,
    to prove a reviewer changed nothing."""
    h = hashlib.sha256()
    for args in (["status", "--porcelain=v1", "-uall"], ["diff", "--binary"]):
        try:
            out = subprocess.run(["git", *args], cwd=str(root), capture_output=True, timeout=60)
            h.update(out.stdout)
        except (OSError, subprocess.TimeoutExpired):
            h.update(b"?")
    try:
        out = subprocess.run(["git", "ls-files", "-o", "--exclude-standard", "-z"], cwd=str(root),
                             capture_output=True, timeout=60)
        for rel in sorted(p for p in out.stdout.decode("utf-8", "replace").split("\0") if p):
            h.update(rel.encode())
            try:
                h.update(hashlib.sha256((root / rel).read_bytes()).digest())
            except OSError:
                h.update(b"?")
    except (OSError, subprocess.TimeoutExpired):
        h.update(b"?")
    return h.hexdigest()


@dataclass
class RungResult:
    rung: str
    ok: bool
    why: str = ""
    findings: List[JSONDict] = field(default_factory=list)


def _parse_findings(text: str) -> Optional[List[JSONDict]]:
    text = text.strip()
    m = re.search(r"(\[.*\]|\{.*\})", text, re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(1))
    except json.JSONDecodeError:
        return None
    if isinstance(data, dict):
        data = data.get("findings", [])
    if not isinstance(data, list):
        return None
    for f in data:
        if isinstance(f, dict):
            f.setdefault("reviewer", "rev-cross")
    return [f for f in data if isinstance(f, dict)]


def run_codex(root: Path, prompt: str, out_dir: Path, model: Optional[str], timeout: int,
              runner: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> RungResult:
    out_dir.mkdir(parents=True, exist_ok=True)
    last = out_dir / "codex-last.txt"
    cmd = ["codex", "exec", "-s", "read-only", "--skip-git-repo-check", "-C", str(root), "-o", str(last)]
    if model:
        cmd += ["-m", model]
    cmd.append(prompt)
    before = tree_fingerprint(root)
    try:
        proc = runner(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return RungResult("codex", False, f"no result within {timeout}s")
    except OSError as exc:
        return RungResult("codex", False, f"launch failed: {exc}")
    log = (proc.stdout or "") + (proc.stderr or "")
    (out_dir / "codex.log").write_text(log, encoding="utf-8")
    if tree_fingerprint(root) != before:
        return RungResult("codex", False, "reviewer changed the working tree; result discarded")
    text = last.read_text(encoding="utf-8") if last.exists() else (proc.stdout or "")
    findings = _parse_findings(text) if proc.returncode == 0 else None
    if findings is None:
        # Only a run that produced no findings can be a limit; a finding that mentions
        # "429" or "rate limit" is review content, not a quota error.
        if hit_limit(proc.stderr or "") or hit_limit(text):
            record_limit((proc.stderr or "") + text)
            return RungResult("codex", False, "GPT usage limit hit; partial output discarded")
        if proc.returncode != 0:
            return RungResult("codex", False, f"codex exited {proc.returncode}")
        return RungResult("codex", False, "output was not findings JSON")
    return RungResult("codex", True, "", findings)


def run_orca(root: Path, prompt: str, out_dir: Path, model: Optional[str], timeout: int,
             runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
             sleep: Callable[[float], None] = time.sleep) -> RungResult:
    """Start a supervised Codex worker; it must write findings.json to out_dir."""
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / "orca-findings.json"
    target.unlink(missing_ok=True)  # never pick up a previous loop's findings
    tmp = out_dir / "orca-findings.json.tmp"
    spec = (prompt + f"\n\nDo not edit any project file. Write the JSON array of findings to {tmp}, "
            f"then rename it to {target} (mv), then stop.")
    cmd = ["orca", "orchestration", "worker-start", "--spec", spec, "--agent", "codex",
           "--worktree", "current", "--task-title", "lab rev-cross", "--json"]
    if model:
        cmd += ["--model", model]
    before = tree_fingerprint(root)
    try:
        proc = runner(cmd, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return RungResult("orca", False, f"launch failed: {exc}")
    if proc.returncode != 0:
        return RungResult("orca", False, f"worker-start exited {proc.returncode}: {(proc.stderr or '')[:200]}")
    deadline = time.time() + timeout
    while time.time() < deadline and not target.exists():
        sleep(5)
    if not target.exists():
        return RungResult("orca", False, f"no findings within {timeout}s")
    sleep(5)  # let the worker finish before checking it changed nothing
    text = target.read_text(encoding="utf-8")
    if tree_fingerprint(root) != before:
        return RungResult("orca", False, "reviewer changed the working tree; result discarded")
    findings = _parse_findings(text)
    if findings is None:
        if hit_limit(text):
            record_limit(text)
            return RungResult("orca", False, "GPT usage limit hit")
        return RungResult("orca", False, "output was not findings JSON")
    return RungResult("orca", True, "", findings)
