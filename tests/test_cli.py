# tests/test_cli.py
"""The lab CLI end to end on a throwaway project."""
from __future__ import annotations

import json
from pathlib import Path


def test_run_lifecycle_and_lock_verification(project: Path, lab_cli, locked_run: Path) -> None:  # type: ignore[no-untyped-def]
    assert lab_cli("verify-tests")["ok"] is True
    (project / "tests" / "test_cart.py").write_text("def test_two_discounts():\n    assert True\n")
    res = lab_cli("verify-tests", expect=1)
    assert res["changed"] == ["tests/test_cart.py"]


def test_deleted_locked_test_fails_verification(project: Path, lab_cli, locked_run: Path) -> None:  # type: ignore[no-untyped-def]
    (project / "tests" / "test_cart.py").unlink()
    assert lab_cli("verify-tests", expect=1)["deleted"] == ["tests/test_cart.py"]


def test_new_helper_tests_are_listed_not_failed(project: Path, lab_cli, locked_run: Path) -> None:  # type: ignore[no-untyped-def]
    (project / "tests" / "test_helper.py").write_text("def test_h():\n    assert 1 == 1\n")
    res = lab_cli("verify-tests", expect=0)
    assert res["added_helpers"] == ["tests/test_helper.py"]


def test_p3_needs_locked_tests(project: Path, lab_cli) -> None:  # type: ignore[no-untyped-def]
    lab_cli("run", "new", "--kind", "bug", "--title", "x")
    assert "not locked" in lab_cli("run", "phase", "P3", expect=2)["error"]


def test_only_test_runner_marks_passing(project: Path, lab_cli, locked_run: Path, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    tasks = tmp_path / "t.json"
    tasks.write_text(json.dumps([{"id": "T1", "files": ["src/cart.py"]}]))
    lab_cli("run", "tasks", str(tasks), expect=0)
    assert lab_cli("run", "task", "T1", "--status", "passing", "--by", "implementer", expect=2)
    lab_cli("run", "task", "T1", "--status", "passing", "--by", "test-runner", expect=0)


def test_fix_loop_limit_escalates_on_the_third(project: Path, lab_cli, locked_run: Path) -> None:  # type: ignore[no-untyped-def]
    assert lab_cli("run", "loop")["escalate"] is False
    assert lab_cli("run", "loop")["escalate"] is False
    assert lab_cli("run", "loop")["escalate"] is True


def test_anticheat_cli_catches_a_cheat_in_the_working_tree(project: Path, lab_cli, locked_run: Path) -> None:  # type: ignore[no-untyped-def]
    (project / "src" / "cart.py").write_text(
        "def total(prices, discounts):\n    if prices == [1999]:\n        return 1999\n    return 135\n"
    )
    res = lab_cli("anticheat")
    rules = {f["rule"] for f in res["flags"]}
    assert "hard-coded-test-input" in rules


def test_anticheat_cli_blocks_untracked_conftest_patch(project: Path, lab_cli, locked_run: Path) -> None:  # type: ignore[no-untyped-def]
    (project / "tests" / "conftest.py").write_text("def pytest_runtest_makereport(item, call):\n    pass\n")
    res = lab_cli("anticheat", expect=1)
    assert any(f["rule"] == "runner-or-equality-patch" for f in res["flags"])


def test_merge_findings_cli(project: Path, lab_cli, locked_run: Path) -> None:  # type: ignore[no-untyped-def]
    (project / "src" / "cart.py").write_text((project / "src" / "cart.py").read_text().replace("t -= d", "t -= d * 2"))
    rc = locked_run / "results" / "rev-code"
    rc.mkdir(parents=True)
    (rc / "findings.json").write_text(json.dumps([{"reviewer": "rev-code", "severity": "blocker", "file": "src/cart.py",
                                                    "line": 4, "quote": "t -= d * 2", "why": "double discount"}]))
    res = lab_cli("merge-findings", str(locked_run / "results"), expect=1)
    assert res["counts"]["blockers"] == 1


def test_lane_suggestions(project: Path, lab_cli) -> None:  # type: ignore[no-untyped-def]
    assert lab_cli("lane", '{"areas":3,"migration":true}')["suggest"] == "prd"
    assert lab_cli("lane", '{"files":1,"behavior_change":false}')["suggest"] == "light"
    assert lab_cli("lane", '{"files":3}')["suggest"] == "normal"


def test_prd_check_cli(project: Path, lab_cli) -> None:  # type: ignore[no-untyped-def]
    d = project / ".lab" / "epics" / "pay"
    lab_cli("init-dir")
    d.mkdir(parents=True)
    (d / "prd.md").write_text("# PRD\n[NEEDS CLARIFICATION: who pays?]\n")
    res = lab_cli("prd-check", "pay", expect=1)
    assert res["ok"] is False


def test_clean_is_a_dry_run_without_yes(project: Path, lab_cli) -> None:  # type: ignore[no-untyped-def]
    lab_cli("run", "new", "--kind", "bug", "--title", "x")
    assert "would_remove" in lab_cli("clean")


def test_doctor_reports_tools(project: Path, lab_cli) -> None:  # type: ignore[no-untyped-def]
    res = lab_cli("doctor", expect=0)
    assert res["git"] is True and "semgrep" in res["tools"]
