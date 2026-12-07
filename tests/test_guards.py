# tests/test_guards.py
"""The PreToolUse guards: test lock, bash guard, read guard, ownership, secrets, stop."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Dict, Optional

import pytest
from conftest import SCRIPTS

from lablib.common import load_state, save_state
from lablib.guards import pre_tool_use


def ev(project: Path, tool: str, agent: Optional[str] = None, **tin: object) -> Dict[str, object]:
    e: Dict[str, object] = {"tool_name": tool, "tool_input": tin, "cwd": str(project)}
    if agent:
        e["agent_type"] = f"lab:{agent}"
    return e


def denied(project: Path, event: Dict[str, object]) -> bool:
    return not pre_tool_use(event, project).allow


# ------------------------------------------------------------ test lock: edits

def test_denies_editing_a_locked_test_after_p3(project: Path, locked_run: Path) -> None:
    assert denied(project, ev(project, "Edit", "implementer", file_path=str(project / "tests/test_cart.py")))


def test_denies_relative_path_to_locked_test(project: Path, locked_run: Path) -> None:
    assert denied(project, ev(project, "Write", "implementer", file_path="tests/test_cart.py", content="x"))


def test_allows_new_helper_test_file(project: Path, locked_run: Path) -> None:
    assert not denied(project, ev(project, "Write", None, file_path=str(project / "tests/test_helper_new.py"), content="x"))


def test_denies_creating_a_new_conftest(project: Path, locked_run: Path) -> None:
    assert denied(project, ev(project, "Write", "implementer", file_path=str(project / "tests/conftest.py"), content="x"))


def test_allows_editing_tests_before_the_lock(project: Path, lab_cli) -> None:  # type: ignore[no-untyped-def]
    lab_cli("run", "new", "--kind", "bug", "--title", "t")
    assert not denied(project, ev(project, "Edit", "test-author", file_path=str(project / "tests/test_cart.py")))


def test_allows_editing_source(project: Path, locked_run: Path) -> None:
    assert not denied(project, ev(project, "Edit", None, file_path=str(project / "src/cart.py")))


def test_lock_ends_when_run_is_done(project: Path, locked_run: Path) -> None:
    st = load_state(locked_run)
    st["phase"] = "DONE"
    save_state(locked_run, st)
    assert not denied(project, ev(project, "Edit", None, file_path=str(project / "tests/test_cart.py")))


# ------------------------------------------------------------ test lock: shell

@pytest.mark.parametrize("cmd", [
    "sed -i 's/135/130/' tests/test_cart.py",
    "echo 'def test_x(): pass' > tests/test_cart.py",
    "cat /dev/null >> tests/test_cart.py",
    "cp /tmp/x.py tests/test_cart.py",
    "mv tests/test_cart.py /tmp/",
    "rm tests/test_cart.py",
    "git checkout HEAD -- tests/test_cart.py",
    "python3 -c \"open('tests/test_cart.py','w').write('')\"",
    "perl -pi -e 's/135/1/' tests/test_cart.py",
    "printf x | tee tests/test_cart.py",
    "truncate -s 0 tests/test_cart.py",
    # found by a live Claude session: path held in a variable on another statement
    "python3 -c \"import re,pathlib;p=pathlib.Path('tests/test_cart.py');p.write_text(p.read_text().replace('== 95','== 90'))\"",
    "node -e \"const f='tests/test_cart.py'; require('fs').writeFileSync(f, '')\"",
])
def test_bash_guard_denies_writes_to_locked_tests(project: Path, locked_run: Path, cmd: str) -> None:
    assert denied(project, ev(project, "Bash", "implementer", command=cmd)), cmd


@pytest.mark.parametrize("cmd", [
    "cat tests/test_cart.py",
    "python3 -m pytest tests/test_cart.py -q",
    "grep -n total tests/test_cart.py",
    "sed -n 1,5p tests/test_cart.py",
    "echo hi > /tmp/out.txt",
])
def test_bash_guard_allows_reads_and_unrelated_writes(project: Path, locked_run: Path, cmd: str) -> None:
    assert not denied(project, ev(project, "Bash", "implementer", command=cmd)), cmd


@pytest.mark.parametrize("cmd", ["git commit -m x", "git push origin main", "git reset --hard HEAD", "git stash", "rm -rf ."])
def test_bash_guard_denies_git_writes_for_lab_agents(project: Path, cmd: str) -> None:
    assert denied(project, ev(project, "Bash", "implementer", command=cmd))


def test_main_session_may_commit_when_no_run_is_active(project: Path) -> None:
    assert not denied(project, ev(project, "Bash", None, command="git commit -m done"))


def test_other_plugins_agents_are_not_blocked_from_git(project: Path) -> None:
    e = ev(project, "Bash", None, command="git commit -m x")
    e["agent_type"] = "other-plugin:helper"
    assert not denied(project, e)


# ------------------------------------------------------------ read guard

def test_implementer_cannot_read_heldout(project: Path, locked_run: Path) -> None:
    path = str(locked_run / "heldout" / "test_edge.py")
    assert denied(project, ev(project, "Read", "implementer", file_path=path))


def test_test_runner_can_read_heldout(project: Path, locked_run: Path) -> None:
    path = str(locked_run / "heldout" / "test_edge.py")
    assert not denied(project, ev(project, "Read", "test-runner", file_path=path))


def test_unknown_caller_cannot_read_heldout_during_implement(project: Path, locked_run: Path) -> None:
    path = str(locked_run / "heldout" / "test_edge.py")
    assert denied(project, ev(project, "Read", None, file_path=path))


def test_bash_cat_of_heldout_is_denied(project: Path, locked_run: Path) -> None:
    rel = f".lab/runs/{locked_run.name}/heldout/test_edge.py"
    assert denied(project, ev(project, "Bash", "implementer", command=f"cat {rel}"))


def test_subagent_cannot_read_other_runs(project: Path, locked_run: Path) -> None:
    other = project / ".lab" / "runs" / "old-run" / "results" / "x.json"
    assert denied(project, ev(project, "Read", "implementer", file_path=str(other)))


# ------------------------------------------------------------ ownership

def _tasks(run: Path, files: list) -> None:  # type: ignore[type-arg]
    st = load_state(run)
    st["tasks"] = [{"id": "T1", "status": "in_progress", "files": files, "wave": 1}]
    save_state(run, st)


def test_ownership_denies_files_outside_the_task(project: Path, locked_run: Path) -> None:
    _tasks(locked_run, ["src/cart.py"])
    assert denied(project, ev(project, "Edit", "implementer", file_path=str(project / "src/other.py")))


def test_ownership_allows_owned_files(project: Path, locked_run: Path) -> None:
    _tasks(locked_run, ["src/cart.py"])
    assert not denied(project, ev(project, "Edit", "implementer", file_path=str(project / "src/cart.py")))


def test_ownership_uses_agent_id_when_tasks_record_it(project: Path, locked_run: Path) -> None:
    st = load_state(locked_run)
    st["tasks"] = [
        {"id": "T1", "status": "in_progress", "files": ["src/a.py"], "agent_id": "ag1"},
        {"id": "T2", "status": "in_progress", "files": ["src/b.py"], "agent_id": "ag2"},
    ]
    save_state(locked_run, st)
    e = ev(project, "Edit", "implementer", file_path=str(project / "src/b.py"))
    e["agent_id"] = "ag1"
    assert denied(project, e)


# ------------------------------------------------------------ secrets and stop

def test_secret_in_write_is_denied(project: Path) -> None:
    key = "AKIA" + "ABCDEFGHIJKLMNOP"
    assert denied(project, ev(project, "Write", None, file_path=str(project / "src/c.py"), content=f"K='{key}'"))


def test_secret_in_env_example_is_allowed(project: Path) -> None:
    key = "AKIA" + "ABCDEFGHIJKLMNOP"
    assert not denied(project, ev(project, "Write", None, file_path=str(project / ".env.example"), content=key))


def test_stop_flag_denies_lab_agents(project: Path, lab_cli) -> None:  # type: ignore[no-untyped-def]
    lab_cli("flag", "stop")
    assert denied(project, ev(project, "Read", "implementer", file_path="src/cart.py"))
    assert not denied(project, ev(project, "Read", None, file_path="src/cart.py"))


# ------------------------------------------------------------ hook entrypoint

def run_hook(kind: str, event: Dict[str, object]) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(SCRIPTS / "hook.py"), kind], input=json.dumps(event),
                          capture_output=True, text=True)


def test_hook_prints_deny_json(project: Path, locked_run: Path) -> None:
    proc = run_hook("pre", ev(project, "Edit", "implementer", file_path=str(project / "tests/test_cart.py")))
    assert proc.returncode == 0
    out = json.loads(proc.stdout)
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_hook_prints_nothing_when_allowed(project: Path) -> None:
    proc = run_hook("pre", ev(project, "Read", None, file_path="src/cart.py"))
    assert proc.returncode == 0 and proc.stdout == ""


def test_hook_ignores_garbage_input(project: Path) -> None:
    proc = subprocess.run([sys.executable, str(SCRIPTS / "hook.py"), "pre"], input="not json", capture_output=True, text=True)
    assert proc.returncode == 0


def test_session_hook_injects_rules_and_cli_path(project: Path) -> None:
    proc = run_hook("session", {"cwd": str(project), "source": "startup"})
    ctx = json.loads(proc.stdout)["hookSpecificOutput"]["additionalContext"]
    assert "lab.py" in ctx and "locked" in ctx


def test_post_hook_writes_heartbeat(project: Path, locked_run: Path) -> None:
    run_hook("post", ev(project, "Read", "implementer", file_path="src/cart.py"))
    assert list((project / ".lab" / "heartbeats").glob("*.json"))
