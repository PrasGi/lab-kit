# tests/test_trial2_fixes.py
"""0.2.3: fixes for what the second yoco-platform trial run (engineering#1754) hit."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Callable, Dict, List, Optional

from conftest import git
from lablib import crossreview, runtime
from lablib.common import load_state
from lablib.guards import pre_tool_use

LAB = "python3 /x/lab.py"


def ev(project: Path, tool: str, agent: Optional[str] = None, agent_id: Optional[str] = None,
       **tin: object) -> Dict[str, object]:
    e: Dict[str, object] = {"tool_name": tool, "tool_input": tin, "cwd": str(project)}
    if agent:
        e["agent_type"] = f"lab:{agent}"
    if agent_id:
        e["agent_id"] = agent_id
    return e


def denied(project: Path, event: Dict[str, object]) -> bool:
    return not pre_tool_use(event, project).allow


def run_path(project: Path) -> Path:
    return project / ".lab" / "runs" / (project / ".lab" / "current").read_text().strip()


def set_tasks(lab_cli: Callable[..., Dict[str, object]], tmp_path: Path, tasks: List[Dict[str, object]]) -> None:
    f = tmp_path / "tasks.json"
    f.write_text(json.dumps(tasks))
    lab_cli("run", "tasks", str(f), expect=0)


# 1 ---------------------------------------------------------------- planner writes contracts.md

def test_1_planner_writes_the_run_contracts(project: Path, lab_cli) -> None:  # type: ignore[no-untyped-def]
    lab_cli("run", "new", "--kind", "feature", "--title", "x", expect=0)
    rp = run_path(project)
    assert not denied(project, ev(project, "Write", "planner", file_path=str(rp / "contracts.md"), content="x"))
    assert denied(project, ev(project, "Write", "planner", file_path=str(rp / "state.json"), content="{}"))
    assert denied(project, ev(project, "Write", "implementer", file_path=str(rp / "contracts.md"), content="x"))


# 2 ---------------------------------------------------------------- slot release by owner

def test_2_slot_release_by_owner(project: Path, lab_cli, lab_home: Path) -> None:  # type: ignore[no-untyped-def]
    name = runtime.acquire_slot("implementer-T3", 1)
    assert name
    res = lab_cli("slot", "release", "--owner", "implementer-T3", expect=0)
    assert res["released"] == [name]
    assert not list((lab_home / "locks").glob("*.lock"))


def test_2_slot_release_without_name_or_owner_is_a_clear_error(project: Path, lab_cli) -> None:  # type: ignore[no-untyped-def]
    err = str(lab_cli("slot", "release", expect=2)["error"])
    assert "--name" in err and "--owner" in err


# 3 ---------------------------------------------------------------- codex wrote findings.json itself

FINDINGS = [{"reviewer": "rev-cross", "severity": "medium", "file": "src/cart.py", "line": 4,
             "quote": "t -= d", "why": "x"}]


def test_3_codex_findings_written_to_the_results_folder_are_used(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"

    def runner(cmd, **kw):  # type: ignore[no-untyped-def]
        (out_dir / "findings.json").write_text(json.dumps(FINDINGS))
        return subprocess.CompletedProcess(cmd, 0, stdout="Completed the review: 1 medium finding.", stderr="")

    res = crossreview.run_codex(tmp_path, "review", out_dir, None, 5, runner=runner)
    assert res.ok and res.findings and res.findings[0]["why"] == "x"


def test_3_a_stale_findings_file_from_an_earlier_loop_is_not_used(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    (out_dir / "findings.json").write_text(json.dumps(FINDINGS))

    def runner(cmd, **kw):  # type: ignore[no-untyped-def]
        return subprocess.CompletedProcess(cmd, 0, stdout="I could not finish.", stderr="")

    assert not crossreview.run_codex(tmp_path, "review", out_dir, None, 5, runner=runner).ok


# 4 ---------------------------------------------------------------- parentheses in paths

def route_project(project: Path) -> None:
    folder = project / "app" / "(dashboard)" / "kols"
    folder.mkdir(parents=True)
    (folder / "page.tsx").write_text("export default 1\n")
    (folder / "page.test.tsx").write_text("it('x', () => {})\n")
    git(project, "add", ".")
    git(project, "commit", "-qm", "route")


def test_4_a_path_with_parentheses_is_one_path(project: Path, lab_cli) -> None:  # type: ignore[no-untyped-def]
    route_project(project)
    lab_cli("run", "new", "--kind", "feature", "--title", "x", expect=0)
    lab_cli("lock-tests", expect=0)
    lab_cli("run", "phase", "P3", expect=0)
    cmd = f"cd {project} && python3 -c 'print(1)' && {LAB} snapshot take T1 \"app/(dashboard)/kols/page.tsx\""
    assert not denied(project, ev(project, "Bash", command=cmd))
    cmd = f"cd {project} && python3 -c \"open('app/(dashboard)/kols/page.test.tsx', 'w').write('x')\""
    assert denied(project, ev(project, "Bash", command=cmd))


# 5 ---------------------------------------------------------------- implementers claim their task

def two_tasks_in_progress(project: Path, lab_cli, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    (project / "src" / "other.py").write_text("x = 1\n")
    lab_cli("run", "new", "--kind", "feature", "--title", "x", expect=0)
    lab_cli("lock-tests", expect=0)
    lab_cli("run", "phase", "P3", expect=0)
    set_tasks(lab_cli, tmp_path, [{"id": "T1", "files": ["src/cart.py"]}, {"id": "T2", "files": ["src/other.py"]}])
    lab_cli("run", "task", "T1", "--status", "in_progress", expect=0)
    lab_cli("run", "task", "T2", "--status", "in_progress", expect=0)


def write(project: Path, rel: str, agent_id: str) -> bool:
    return denied(project, ev(project, "Write", "implementer", agent_id, file_path=str(project / rel), content="x"))


def test_5_an_unclaimed_implementer_is_refused_when_two_tasks_run(project: Path, lab_cli, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    two_tasks_in_progress(project, lab_cli, tmp_path)
    decision = pre_tool_use(ev(project, "Write", "implementer", "agent-a", file_path=str(project / "src/cart.py"),
                               content="x"), project)
    assert not decision.allow and "run claim" in decision.reason


def test_5_a_claim_binds_the_agent_to_its_task_only(project: Path, lab_cli, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    two_tasks_in_progress(project, lab_cli, tmp_path)
    claim = ev(project, "Bash", "implementer", "agent-a", command=f"{LAB} run claim T1")
    assert not denied(project, claim)
    assert not write(project, "src/cart.py", "agent-a")
    assert write(project, "src/other.py", "agent-a")
    assert [t.get("agent_id") for t in load_state(run_path(project))["tasks"]] == ["agent-a", None]


def test_5_a_task_claimed_by_another_agent_cannot_be_taken(project: Path, lab_cli, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    two_tasks_in_progress(project, lab_cli, tmp_path)
    assert not denied(project, ev(project, "Bash", "implementer", "agent-a", command=f"{LAB} run claim T1"))
    assert denied(project, ev(project, "Bash", "implementer", "agent-b", command=f"{LAB} run claim T1"))


def test_5_one_task_in_progress_needs_no_claim(project: Path, lab_cli, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    lab_cli("run", "new", "--kind", "feature", "--title", "x", expect=0)
    lab_cli("lock-tests", expect=0)
    lab_cli("run", "phase", "P3", expect=0)
    set_tasks(lab_cli, tmp_path, [{"id": "T1", "files": ["src/cart.py"]}])
    lab_cli("run", "task", "T1", "--status", "in_progress", expect=0)
    assert not write(project, "src/cart.py", "agent-a")


def test_5_the_cli_accepts_a_claim(project: Path, lab_cli, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    two_tasks_in_progress(project, lab_cli, tmp_path)
    assert lab_cli("run", "claim", "T1", expect=0)["claimed"] == "T1"
    assert "no task" in str(lab_cli("run", "claim", "T9", expect=2)["error"])


# 6 ---------------------------------------------------------------- reopen and append

def test_6_reopen_goes_back_to_p2_and_keeps_tasks(project: Path, lab_cli, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    lab_cli("run", "new", "--kind", "feature", "--title", "x", expect=0)
    lab_cli("lock-tests", expect=0)
    set_tasks(lab_cli, tmp_path, [{"id": "T1", "files": ["src/cart.py"], "status": "passing"}])
    lab_cli("run", "phase", "DONE", expect=0)
    res = lab_cli("run", "reopen", "--reason", "user: the summary looks like a prototype", expect=0)
    st = load_state(run_path(project))
    assert res["phase"] == "P2" and st["phase"] == "P2"
    assert st["tasks"][0]["status"] == "passing"
    assert st["events"][-1]["reopen"] == "user: the summary looks like a prototype"


def test_6_reopen_needs_a_reason(project: Path, lab_cli) -> None:  # type: ignore[no-untyped-def]
    lab_cli("run", "new", "--kind", "feature", "--title", "x", expect=0)
    assert "--reason" in str(lab_cli("run", "reopen", expect=2)["error"])


def test_6_tasks_append_adds_without_dropping(project: Path, lab_cli, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    lab_cli("run", "new", "--kind", "feature", "--title", "x", expect=0)
    set_tasks(lab_cli, tmp_path, [{"id": "T1", "files": ["src/cart.py"], "status": "passing"}])
    more = tmp_path / "more.json"
    more.write_text(json.dumps([{"id": "T2", "files": ["src/other.py"]}]))
    lab_cli("run", "tasks", str(more), "--append", expect=0)
    st = load_state(run_path(project))
    assert [(t["id"], t["status"]) for t in st["tasks"]] == [("T1", "passing"), ("T2", "pending")]
    assert "T1" in str(lab_cli("run", "tasks", str(tmp_path / "tasks.json"), "--append", expect=2)["error"])


# 7 ---------------------------------------------------------------- next says what phase comes next

def test_7_next_says_to_move_on_when_every_task_is_implemented(project: Path, lab_cli, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    lab_cli("run", "new", "--kind", "feature", "--title", "x", expect=0)
    lab_cli("lock-tests", expect=0)
    lab_cli("run", "phase", "P3", expect=0)
    set_tasks(lab_cli, tmp_path, [{"id": "T1", "files": ["src/cart.py"], "status": "implemented"}])
    res = lab_cli("next", expect=0)
    assert res.get("done") is True and "P4" in str(res.get("reason"))


def test_7_skill_moves_to_p5_before_the_test_runner() -> None:
    from conftest import SCRIPTS
    skill = (SCRIPTS.parent / "skills" / "lab-work" / "SKILL.md").read_text(encoding="utf-8")
    p5 = skill[skill.index("## P5"):]
    assert "`LAB run phase P5`" in p5.split("Spawn test-runner")[0] or "already in P5" in p5

