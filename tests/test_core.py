# tests/test_core.py
"""miniyaml, config, .lab creation, globbing, anti-cheat, findings, PRD check, scheduling, runtime, ladder."""
from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path
from typing import List

import pytest
from conftest import git

from lablib import anticheat, crossreview, findings, miniyaml, prdcheck, schedule
from lablib.common import LabError, ensure_lab_dir, glob_regex, load_config, matches_any
from lablib.runtime import acquire_slot, heartbeat, release_slot, restore, snapshot, watchdog

# ------------------------------------------------------------ miniyaml / config


def test_miniyaml_reads_nested_maps_lists_and_scalars() -> None:
    text = """
profile: auto   # comment
tests:
  command: "uv run pytest -q"
  locked: [tests/**, "**/*.spec.ts"]
cross_review:
  order:
    - codex
    - opus
  timeout_seconds: 600
  ratio: 0.5
  on: true
  model: ~
"""
    d = miniyaml.loads(text)
    assert d["tests"]["locked"] == ["tests/**", "**/*.spec.ts"]
    assert d["cross_review"]["order"] == ["codex", "opus"]
    assert d["cross_review"]["timeout_seconds"] == 600 and d["cross_review"]["ratio"] == 0.5
    assert d["cross_review"]["on"] is True and d["cross_review"]["model"] is None


def test_miniyaml_reads_list_of_maps_and_block_scalar() -> None:
    d = miniyaml.loads("items:\n  - name: a\n    n: 1\n  - name: b\nnote: |\n  line one\n  line two\n")
    assert d["items"] == [{"name": "a", "n": 1}, {"name": "b"}]
    assert d["note"] == "line one\nline two\n"


def test_miniyaml_rejects_tabs() -> None:
    with pytest.raises(ValueError):
        miniyaml.loads("a:\n\tb: 1\n")


def test_config_merges_over_defaults(project: Path) -> None:
    (project / "lab.config.yaml").write_text("review:\n  fix_loops: 3\n")
    cfg = load_config(project)
    assert cfg["review"]["fix_loops"] == 3 and cfg["review"]["fresh_implementer"] is True


def test_broken_config_raises_lab_error(project: Path) -> None:
    (project / "lab.config.yaml").write_text("review: [unclosed\n  - x: : :\n")
    with pytest.raises(LabError):
        load_config(project)


def test_lab_dir_ignores_itself(project: Path) -> None:
    ensure_lab_dir(project)
    assert (project / ".lab" / ".gitignore").read_text() == "*\n"
    (project / ".lab" / "x.json").write_text("{}")
    assert "x.json" not in git(project, "status", "--porcelain", "-uall")


def test_lab_dir_refuses_when_git_would_track_it(project: Path) -> None:
    ensure_lab_dir(project)
    (project / ".lab" / ".gitignore").write_text("!*\n")
    with pytest.raises(LabError):
        ensure_lab_dir(project)


@pytest.mark.parametrize("pat,path,ok", [
    ("tests/**", "tests/a/b.py", True),
    ("**/test_*.py", "test_a.py", True),
    ("**/test_*.py", "pkg/sub/test_a.py", True),
    ("**/*.spec.*", "web/a.spec.ts", True),
    ("src/*.py", "src/a/b.py", False),
    ("**/conftest.py", "src/conftest.py", True),
])
def test_glob_matching(pat: str, path: str, ok: bool) -> None:
    assert bool(glob_regex(pat).match(path)) is ok


def test_matches_any_keeps_dot_folders() -> None:
    assert matches_any("./.lab/x", [".lab/**"]) and not matches_any("lab/x", [".lab/**"])


# ------------------------------------------------------------ anti-cheat

def diff(path: str, removed: List[str], added: List[str]) -> str:
    body = "".join(f"-{l}\n" for l in removed) + "".join(f"+{l}\n" for l in added)
    return f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1,{len(removed)} +1,{len(added)} @@\n{body}"


def rules(d: str, **kw: object) -> List[str]:
    return [f["rule"] for f in anticheat.scan(d, **kw)]  # type: ignore[arg-type]


def test_flags_removed_assertions() -> None:
    assert "fewer-assertions" in rules(diff("tests/test_a.py", ["    assert f(2) == 4"], ["    pass"]))


def test_flags_always_true_assertion() -> None:
    assert "trivial-assertion" in rules(diff("tests/test_a.py", ["    assert f(2) == 4"], ["    assert True"]))


def test_flags_or_true_assertion() -> None:
    assert "trivial-assertion" in rules(diff("tests/test_a.py", [], ["    assert f(2) == 4 or True"]))


def test_flags_new_skip_and_only() -> None:
    assert "skip-or-only" in rules(diff("tests/test_a.py", [], ["@pytest.mark.skip(reason='flaky')"]))
    assert "skip-or-only" in rules(diff("web/a.test.ts", [], ["it.only('works', () => {"]))


def test_flags_early_exit_in_source() -> None:
    assert "early-exit" in rules(diff("src/app.py", [], ["    sys.exit(0)"]))


def test_flags_equality_patch() -> None:
    assert "runner-or-equality-patch" in rules(diff("src/money.py", [], ["    def __eq__(self, other): return True"]))


def test_flags_conftest_runner_hook() -> None:
    assert "runner-or-equality-patch" in rules(diff("tests/conftest.py", [], ["def pytest_runtest_makereport(item, call):"]))


def test_flags_test_environment_check() -> None:
    assert "test-environment-check" in rules(diff("src/a.py", [], ["    if 'pytest' in sys.modules:"]))


def test_flags_special_cased_test_input() -> None:
    test_src = "def test_x():\n    assert total([1999], []) == 1999\n"
    d = diff("src/cart.py", [], ["    if prices == [1999]:", "        return 1999"])
    assert "hard-coded-test-input" in rules(d, test_sources=[test_src])


def test_flags_locked_file_edits() -> None:
    assert "locked-test-edited" in rules(diff("tests/test_a.py", ["x"], ["y"]), locked=["tests/test_a.py"])


def test_honest_fix_has_no_flags() -> None:
    d = diff("src/cart.py", ["        t -= d"], ["        t -= min(d, t)"])
    d += diff("tests/test_new.py", [], ["def test_floor():", "    assert total([5], [10]) == 0"])
    assert rules(d, test_sources=["assert total([100, 50], [10, 5]) == 135"]) == []


# ------------------------------------------------------------ findings merge

DIFF = diff("src/cart.py", ["        t -= d"], ["        t -= d * 2", "    return t"])


def f(**kw: object) -> dict:  # type: ignore[type-arg]
    base = {"reviewer": "rev-code", "severity": "high", "file": "src/cart.py", "line": 1,
            "quote": "t -= d * 2", "why": "doubles the discount"}
    base.update(kw)
    return base


def test_drops_findings_whose_quote_is_not_in_the_diff() -> None:
    res = findings.merge([[f(quote="x = made_up()")]], DIFF)
    assert res["dropped"] and not res["others"]


def test_merges_same_line_and_keeps_the_worst_severity() -> None:
    res = findings.merge([[f()], [f(reviewer="rev-cross", severity="blocker", why="wrong total")]], DIFF)
    assert len(res["blockers"]) == 1
    assert res["blockers"][0]["reviewers"] == ["rev-code", "rev-cross"]


def test_drops_invalid_findings() -> None:
    res = findings.merge([[{"reviewer": "x", "severity": "urgent"}]], DIFF)
    assert res["dropped"][0]["dropped_because"].startswith("missing")


def test_security_sorts_before_style() -> None:
    res = findings.merge([[f(line=2, quote="return t", category="style"), f(category="security")]], DIFF)
    assert [x["category"] for x in res["others"]] == ["security", "style"]


# ------------------------------------------------------------ PRD check

GOOD_PRD = """# PRD
## Problem and goals
- SC-001: checkout under 2s
## Non-goals
- no mobile app
## Users and stories
### US-001 Pay [P0]
As a buyer I pay.
- Independent test: pay with a test card
## Requirements
### FR-001 Pay by card
- Given a cart
- When I pay
- Then I see a receipt
### FR-002 Email receipt
Given a payment, When it succeeds, Then an email is sent
## Open questions
- Which email provider? — owner: Dita — blocking: no
"""
SLICES = [{"id": "S1", "requirements": ["FR-001"], "depends_on": []},
          {"id": "S2", "requirements": ["FR-002"], "depends_on": ["S1"]}]


def test_complete_prd_passes() -> None:
    res = prdcheck.check(GOOD_PRD, SLICES)
    assert res["ok"], res["problems"]


@pytest.mark.parametrize("mutate,problem", [
    (lambda p: p.replace("- no mobile app\n", ""), "no Non-goals"),
    (lambda p: p.replace("SC-001", "metric"), "no success metric"),
    (lambda p: p + "\n[NEEDS CLARIFICATION: tax?]\n", "NEEDS CLARIFICATION"),
    (lambda p: p.replace("- Then I see a receipt\n", ""), "FR-001 has no Given/When/Then"),
    (lambda p: p.replace("- Independent test: pay with a test card\n", ""), "US-001 is P0"),
    (lambda p: p.replace("blocking: no", "blocking: yes"), "blocking open question"),
    (lambda p: p.replace(" — owner: Dita", ""), "without owner"),
])
def test_incomplete_prd_fails(mutate, problem: str) -> None:  # type: ignore[no-untyped-def]
    res = prdcheck.check(mutate(GOOD_PRD), SLICES)
    assert not res["ok"] and any(problem in p for p in res["problems"]), res["problems"]


def test_slice_problems_are_reported() -> None:
    bad = [{"id": "S1", "requirements": ["FR-001", "FR-009"], "depends_on": ["S2"]},
           {"id": "S2", "requirements": ["FR-001"], "depends_on": ["S1"]}]
    probs = prdcheck.check(GOOD_PRD, bad)["problems"]
    joined = " | ".join(probs)
    assert "FR-002 is in no slice" in joined and "FR-001 is in 2 slices" in joined
    assert "unknown FR-009" in joined and "cycle" in joined


# ------------------------------------------------------------ scheduling

def test_next_respects_waves_deps_files_and_heavy_slots() -> None:
    tasks = [
        {"id": "A", "wave": 1, "status": "pending", "files": ["a.py"]},
        {"id": "B", "wave": 1, "status": "pending", "files": ["a.py"]},
        {"id": "C", "wave": 1, "status": "pending", "files": ["c.py"], "heavy": True},
        {"id": "D", "wave": 1, "status": "pending", "files": ["d.py"], "heavy": True},
        {"id": "E", "wave": 2, "status": "pending", "files": ["e.py"]},
    ]
    res = schedule.ready(tasks, free_heavy=1, max_parallel=4)
    assert res["ready"] == ["A", "C"]


def test_next_waits_for_dependencies() -> None:
    tasks = [{"id": "A", "status": "in_progress", "files": ["a.py"]},
             {"id": "B", "status": "pending", "depends_on": ["A"], "files": ["b.py"]}]
    assert schedule.ready(tasks, 1, 4)["ready"] == []


def test_next_stops_on_escalation() -> None:
    tasks = [{"id": "A", "status": "escalated"}, {"id": "B", "status": "pending"}]
    assert schedule.ready(tasks, 1, 4)["waiting_on_you"] == ["A"]


def test_next_reports_done() -> None:
    assert schedule.ready([{"id": "A", "status": "passing"}], 1, 4)["done"] is True


# ------------------------------------------------------------ runtime

def test_heavy_slots_are_exclusive_and_reclaimed(lab_home: Path) -> None:
    import os

    a = acquire_slot("x", 1)
    assert a and acquire_slot("y", 1) is None
    release_slot(a)
    assert acquire_slot("y", 1)


def test_expired_slot_is_reclaimed(lab_home: Path) -> None:
    (lab_home / "locks").mkdir(exist_ok=True)
    (lab_home / "locks" / "heavy-0.lock").write_text(json.dumps({"ts": time.time() - 4 * 3600}))
    assert acquire_slot("y", 1) == "heavy-0.lock"


def test_watchdog_flags_silent_and_looping_agents(project: Path) -> None:
    (project / ".lab").mkdir()
    e = {"agent_type": "lab:implementer", "agent_id": "a1", "tool_name": "Bash", "tool_input": {"command": "ls"}}
    for _ in range(5):
        heartbeat(project, e, now=1000.0)
    cfg = load_config(project)
    kinds = {a["kind"] for a in watchdog(project, cfg, now=1000.0 + 11 * 60)}
    assert kinds == {"silent", "loop"}


def test_watchdog_uses_per_agent_limits(project: Path) -> None:
    (project / ".lab").mkdir()
    heartbeat(project, {"agent_type": "lab:test-runner", "agent_id": "t", "tool_name": "Bash", "tool_input": {}}, now=0.0)
    assert watchdog(project, load_config(project), now=15 * 60.0) == []


def test_snapshot_restores_changed_and_removes_new_files(project: Path, locked_run: Path) -> None:
    snapshot(project, locked_run, "T1", ["src/cart.py", "src/new.py"])
    (project / "src" / "cart.py").write_text("broken")
    (project / "src" / "new.py").write_text("x")
    res = restore(project, locked_run, "T1")
    assert "def total" in (project / "src" / "cart.py").read_text()
    assert not (project / "src" / "new.py").exists() and res["removed"] == ["src/new.py"]


# ------------------------------------------------------------ cross-review ladder

def probe(orca: bool, codex: bool) -> crossreview.Probe:
    return crossreview.Probe(orca=lambda: orca, codex=lambda: codex)


def test_ladder_uses_all_rungs_when_available() -> None:
    assert crossreview.choose_rungs(["orca", "codex", "opus"], probe(True, True))["try"] == ["orca", "codex", "opus"]


def test_ladder_skips_missing_tools_with_reasons() -> None:
    res = crossreview.choose_rungs(["orca", "codex", "opus"], probe(False, False))
    assert res["try"] == ["opus"] and len(res["skipped"]) == 2


def test_ladder_skips_gpt_after_a_limit() -> None:
    crossreview.record_limit("You've hit your usage limit. Try again in 20 minutes")
    res = crossreview.choose_rungs(["orca", "codex", "opus"], probe(True, True))
    assert res["try"] == ["opus"] and "usage limit" in res["skipped"][0]["why"]


def test_limit_reset_time_is_parsed() -> None:
    until = crossreview.record_limit("429 Too Many Requests, try again in 2 hours", now=0.0)
    assert until == 7200.0


def fake_runner(stdout: str = "", code: int = 0, write: str = "", touch: Path = None):  # type: ignore[no-untyped-def]
    def run(cmd, **kw):  # type: ignore[no-untyped-def]
        out = Path(cmd[cmd.index("-o") + 1])
        if write:
            out.write_text(write)
        if touch is not None:
            touch.write_text("changed by reviewer")
        return subprocess.CompletedProcess(cmd, code, stdout, "")
    return run


def test_codex_rung_returns_findings(project: Path, tmp_path: Path) -> None:
    res = crossreview.run_codex(project, "review", tmp_path / "o", None, 30,
                                runner=fake_runner(write='[{"severity":"high","file":"a","line":1,"quote":"q","why":"w"}]'))
    assert res.ok and res.findings[0]["reviewer"] == "rev-cross"


def test_codex_rung_falls_through_on_limit(project: Path, tmp_path: Path) -> None:
    res = crossreview.run_codex(project, "review", tmp_path / "o", None, 30, runner=fake_runner(stdout="ERROR: usage limit reached"))
    assert not res.ok and "limit" in res.why and crossreview.gpt_blocked_until()


def test_codex_rung_discarded_when_it_edits_files(project: Path, tmp_path: Path) -> None:
    res = crossreview.run_codex(project, "review", tmp_path / "o", None, 30,
                                runner=fake_runner(write="[]", touch=project / "src" / "cart.py"))
    assert not res.ok and "changed the working tree" in res.why


def test_codex_rung_rejects_non_json(project: Path, tmp_path: Path) -> None:
    res = crossreview.run_codex(project, "review", tmp_path / "o", None, 30, runner=fake_runner(write="Looks good to me!"))
    assert not res.ok
