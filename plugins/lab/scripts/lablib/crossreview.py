# plugins/lab/scripts/lablib/crossreview.py
"""rev-cross ladder: GPT via Orca, then GPT via Codex CLI, then Opus.

The run never waits for GPT. A missing tool, a failed launch, a timeout or a
usage limit drops to the next rung, and the report records which rung ran and
why. A GPT rung that changed the working tree is discarded: review is read-only.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from .common import JSONDict, lab_home

LIMIT_RE = re.compile(
    r"(usage limit|rate limit|rate-limited|too many requests|\b429\b|quota exceeded|insufficient_quota|"
    r"you've hit your|try again (at|in) )",
    re.I,
)
RESET_RE = re.compile(r"try again (?:in|after)\s+(\d+)\s*(second|minute|hour)s?", re.I)
RESET_AT_RE = re.compile(
    r"try again at\s+([A-Z][a-z]{2})[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4}),?\s+(\d{1,2}):(\d{2})\s*([AP]M)?",
    re.I,
)
MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]


def _reset_at(output: str) -> Optional[float]:
    """An absolute reset time, as Codex prints it ("try again at Dec 10th, 2026 3:15 PM"), in local time."""
    m = RESET_AT_RE.search(output)
    if not m or m.group(1).lower() not in MONTHS:
        return None
    hour, minute = int(m.group(4)), int(m.group(5))
    ampm = (m.group(6) or "").upper()
    if ampm == "PM" and hour < 12:
        hour += 12
    if ampm == "AM" and hour == 12:
        hour = 0
    month = MONTHS.index(m.group(1).lower()) + 1
    return time.mktime((int(m.group(3)), month, int(m.group(2)), hour, minute, 0, 0, 0, -1))


LATEST_PREFIX = "latest-"


def codex_models_cache() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "models_cache.json"


def _version(text: str) -> Tuple[int, ...]:
    return tuple(int(n) for n in text.split("."))


def resolve_model(setting: Optional[str], cache: Optional[Path] = None) -> Tuple[Optional[str], str]:
    """Turn `cross_review.model` into the model id to pass, and say where it came from.

    `latest-<tier>` (default `latest-sol`) picks the highest `gpt-<version>-<tier>`
    in Codex's own model list, so a new GPT release is used without editing config.
    An explicit id is passed as is; none, or no list on disk, leaves Codex's default.
    """
    if not setting:
        return None, "Codex default (cross_review.model is empty)"
    if not setting.startswith(LATEST_PREFIX):
        return setting, "pinned in lab.config.yaml"
    tier = setting[len(LATEST_PREFIX):]
    path = cache or codex_models_cache()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, f"Codex default ({path.name} not readable, so {setting} could not be resolved)"
    items = data.get("models", data) if isinstance(data, dict) else data
    pattern = re.compile(rf"^gpt-(\d+(?:\.\d+)*)-{re.escape(tier)}$")
    found: List[Tuple[Tuple[int, ...], str]] = []
    for item in items if isinstance(items, list) else []:
        slug = str(item.get("slug") or item.get("id") or "") if isinstance(item, dict) else str(item)
        m = pattern.match(slug)
        if m:
            found.append((_version(m.group(1)), slug))
    if not found:
        return None, f"Codex default (no gpt-*-{tier} model in {path.name})"
    return max(found)[1], f"{setting} from Codex's model list"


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
    absolute = _reset_at(output)
    if absolute and absolute > now:
        until = absolute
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
    written = out_dir / "findings.json"
    written.unlink(missing_ok=True)  # never pick up a previous loop's findings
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
    if findings is None and proc.returncode == 0 and written.exists():
        # The reviewer followed the brief and wrote findings.json itself, then ended with a summary.
        findings = _parse_findings(written.read_text(encoding="utf-8"))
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
        said = ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip()
        (out_dir / "orca.log").write_text(said, encoding="utf-8")
        if hit_limit(said):
            record_limit(said)
            return RungResult("orca", False, "GPT usage limit hit when starting the worker")
        return RungResult("orca", False, f"worker-start exited {proc.returncode}: {said[:300] or 'no output'}")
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
