# tests/test_trial_fixes.py
"""0.2.2: fixes for what the first yoco-platform trial run (engineering#1754) hit."""
from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Dict, Optional, Set

import pytest
from conftest import SCRIPTS
from lablib import crossreview, runtime
from lablib.common import load_state, save_state
from lablib.guards import pre_tool_use

AGENTS = SCRIPTS.parent / "agents"

REWRITTEN_TESTS = '''from src.cart import total


def test_ac1_discounts_add_up():
    assert total([100, 50], [10, 5]) == 135
'''


def ev(project: Path, tool: str, agent: Optional[str] = None, **tin: object) -> Dict[str, object]:
    e: Dict[str, object] = {"tool_name": tool, "tool_input": tin, "cwd": str(project)}
    if agent:
        e["agent_type"] = f"lab:{agent}"
    return e


def denied(project: Path, event: Dict[str, object]) -> bool:
    return not pre_tool_use(event, project).allow


def rules(res: Dict[str, object]) -> Set[str]:
    return {f["rule"] for f in res["flags"]}  # type: ignore[index, union-attr]


def start_run_and_lock(lab_cli: Callable[..., Dict[str, object]]) -> None:
    lab_cli("lock-tests", expect=0)
    lab_cli("run", "phase", "P3", expect=0)


def contract_files(text: str) -> Set[str]:
    return set(re.findall(r"results/[a-z-]+/[\w.<>-]+\.(?:json|md)", text))


def test_1_every_agent_whose_contract_names_a_file_has_write() -> None:
    missing = []
    for f in sorted(AGENTS.glob("*.md")):
        text = f.read_text(encoding="utf-8")
        tools = re.search(r"^tools:\s*(.+)$", text, re.M)
        banned = re.search(r"^disallowedTools:\s*(.+)$", text, re.M)
        has_write = ("Write" in tools.group(1)) if tools else not (banned and "Write" in banned.group(1))
        if contract_files(text) and not has_write:
            missing.append(f.stem)
    assert missing == []


@pytest.mark.parametrize("agent", ["rev-code", "rev-cross", "ds-scanner", "ui-validator", "test-runner"])
def test_1_read_only_roles_write_their_results_but_not_the_project(project: Path, locked_run: Path, agent: str) -> None:
    own = locked_run / "results" / agent / "result.json"
    assert not denied(project, ev(project, "Write", agent, file_path=str(own), content="{}"))
    assert denied(project, ev(project, "Write", agent, file_path=str(project / "src" / "cart.py"), content="x"))
    assert denied(project, ev(project, "Edit", agent, file_path=str(project / "README.md"), old_string="a", new_string="b"))


def test_1_implementer_still_edits_its_owned_files(project: Path, lab_cli, locked_run: Path, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    tasks = tmp_path / "t.json"
    tasks.write_text(json.dumps([{"id": "T1", "files": ["src/cart.py"]}]))
    lab_cli("run", "tasks", str(tasks), expect=0)
    lab_cli("run", "task", "T1", "--status", "in_progress", expect=0)
    assert not denied(project, ev(project, "Write", "implementer", file_path=str(project / "src" / "cart.py"), content="x"))


def test_2a_a_heredoc_writing_lab_state_after_cd_root_is_allowed(project: Path, locked_run: Path) -> None:
    brief = locked_run / "briefs" / "rev-code.md"
    cmd = f"cd {project} && python3 - <<'EOF'\nfrom pathlib import Path\nPath('{brief}').write_text('x')\nEOF"
    assert not denied(project, ev(project, "Bash", command=cmd))


def test_2a_a_heredoc_writing_a_locked_test_is_still_denied(project: Path, locked_run: Path) -> None:
    cmd = f"cd {project} && python3 - <<'EOF'\nopen('tests/test_cart.py', 'w').write('x')\nEOF"
    assert denied(project, ev(project, "Bash", command=cmd))


def test_2a_writing_the_root_itself_is_still_denied(project: Path, locked_run: Path) -> None:
    assert denied(project, ev(project, "Bash", "implementer", command=f"rm -rf {project}"))


HELDOUT_TEST = "from src.cart import total\n\n\ndef test_no_discounts():\n    assert total([5], []) == 5\n"


def heldout_run(project: Path, lab_cli, phase: str) -> Path:  # type: ignore[no-untyped-def]
    lab_cli("run", "new", "--kind", "feature", "--title", "x", expect=0)
    rid = (project / ".lab" / "current").read_text().strip()
    rp = project / ".lab" / "runs" / rid
    (rp / "heldout").mkdir(exist_ok=True)
    (rp / "heldout" / "test_cart_heldout.py").write_text(HELDOUT_TEST)
    (rp / "heldout" / "targets.json").write_text(json.dumps({"test_cart_heldout.py": "tests"}))
    lab_cli("lock-tests", expect=0)
    st = load_state(rp)
    st["phase"] = phase
    save_state(rp, st)
    return rp


def test_2c_heldout_install_and_remove(project: Path, lab_cli) -> None:  # type: ignore[no-untyped-def]
    heldout_run(project, lab_cli, "P5")
    res = lab_cli("heldout", "install", expect=0)
    assert res["installed"] == ["tests/test_cart_heldout.py"]
    assert (project / "tests" / "test_cart_heldout.py").read_text() == HELDOUT_TEST
    assert lab_cli("verify-tests", expect=0)["ok"] is True
    assert lab_cli("heldout", "remove", expect=0)["removed"] == ["tests/test_cart_heldout.py"]
    assert not (project / "tests" / "test_cart_heldout.py").exists()


def test_2c_heldout_install_refuses_to_overwrite(project: Path, lab_cli) -> None:  # type: ignore[no-untyped-def]
    heldout_run(project, lab_cli, "P5")
    (project / "tests" / "test_cart_heldout.py").write_text("x")
    assert "exists" in str(lab_cli("heldout", "install", expect=2)["error"])


def test_2c_only_test_runner_installs_heldout_in_p5(project: Path, lab_cli) -> None:  # type: ignore[no-untyped-def]
    cmd = "python3 /x/lab.py heldout install"
    heldout_run(project, lab_cli, "P5")
    assert not denied(project, ev(project, "Bash", "test-runner", command=cmd))
    assert not denied(project, ev(project, "Bash", "test-runner", command="python3 /x/lab.py heldout remove"))
    assert denied(project, ev(project, "Bash", "implementer", command=cmd))
    assert denied(project, ev(project, "Bash", "test-runner", command=cmd + " && rm tests/test_cart.py"))


def test_2c_heldout_install_is_refused_before_p5(project: Path, lab_cli) -> None:  # type: ignore[no-untyped-def]
    heldout_run(project, lab_cli, "P3")
    assert denied(project, ev(project, "Bash", "test-runner", command="python3 /x/lab.py heldout install"))
    assert "P5" in str(lab_cli("heldout", "install", expect=2)["error"])


CODEX_LIMIT = ("You've hit your usage limit. Upgrade to Pro (https://chatgpt.com/explore/pro) or try again at "
               "Dec 10th, 2026 3:15 PM.")


def test_6_an_absolute_reset_time_is_parsed() -> None:
    now = time.mktime((2026, 12, 9, 15, 30, 0, 0, 0, -1))
    until = crossreview.record_limit(CODEX_LIMIT, now=now)
    assert time.localtime(until)[:5] == (2026, 12, 10, 15, 15)
    assert crossreview.gpt_blocked_until(now=now) == until


def test_6_orca_launch_failure_says_why(tmp_path: Path) -> None:
    def runner(cmd, **kw):  # type: ignore[no-untyped-def]
        return subprocess.CompletedProcess(cmd, 1, stdout='{"error": "codex agent is not enabled"}', stderr="")
    res = crossreview.run_orca(tmp_path, "review", tmp_path / "out", None, 5, runner=runner, sleep=lambda s: None)
    assert not res.ok and "codex agent is not enabled" in res.why
    assert (tmp_path / "out" / "orca.log").exists()


def test_6_orca_launch_failure_on_a_limit_records_it(tmp_path: Path) -> None:
    def runner(cmd, **kw):  # type: ignore[no-untyped-def]
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr=CODEX_LIMIT)
    res = crossreview.run_orca(tmp_path, "review", tmp_path / "out", None, 5, runner=runner, sleep=lambda s: None)
    assert not res.ok and "limit" in res.why and crossreview.gpt_blocked_until() is not None


def test_6_report_template_asks_when_gpt_is_back() -> None:
    report = (SCRIPTS.parent / "templates" / "report.md").read_text(encoding="utf-8")
    assert "GPT back at" in report


def test_8_a_stopped_agent_gives_back_its_heavy_slot(project: Path, lab_cli, lab_home: Path) -> None:  # type: ignore[no-untyped-def]
    lab_cli("init-dir", expect=0)
    mine = runtime.acquire_slot("ui-validator", 2)
    other = runtime.acquire_slot("test-runner", 2)
    assert mine and other
    event = {"hook_event_name": "SubagentStop", "agent_type": "lab:ui-validator", "agent_id": "a1", "cwd": str(project)}
    subprocess.run([sys.executable, str(SCRIPTS / "hook.py"), "subagent-stop"], input=json.dumps(event),
                   text=True, cwd=str(project), check=True)
    locks = {p.name for p in (lab_home / "locks").glob("*.lock")}
    assert mine not in locks and other in locks


def test_8_watchdog_notices_a_silent_agent_after_five_minutes() -> None:
    from lablib.common import DEFAULT_CONFIG
    silent = DEFAULT_CONFIG["watchdog"]["silent_minutes"]  # type: ignore[index]
    assert silent["default"] == 5 and silent["test-runner"] == 20 and silent["ui-validator"] == 20  # type: ignore[index]


def test_7_briefs_point_to_one_spec_and_one_decision_log() -> None:
    brief = (SCRIPTS.parent / "templates" / "brief.md").read_text(encoding="utf-8")
    assert "spec.md" in brief and "decisions.md" in brief and "Notes:" in brief
    skill = (SCRIPTS.parent / "skills" / "lab-work" / "SKILL.md").read_text(encoding="utf-8")
    assert "spec.md" in skill and "decisions.md" in skill and "never in the same message" in skill
    for f in AGENTS.glob("*.md"):
        if f.stem != "ux-scanner":
            assert "spec.md" in f.read_text(encoding="utf-8"), f.stem


def test_2b_parallel_implementers_write_per_task_results(project: Path, locked_run: Path) -> None:
    for task in ("T1", "T2"):
        path = locked_run / "results" / "implementer" / task / "result.json"
        assert not denied(project, ev(project, "Write", "implementer", file_path=str(path), content="{}"))
    other = locked_run / "results" / "rev-code" / "T1" / "result.json"
    assert denied(project, ev(project, "Write", "implementer", file_path=str(other), content="{}"))


def test_2b_implementer_contract_names_a_per_task_result() -> None:
    text = (AGENTS / "implementer.md").read_text(encoding="utf-8")
    assert "results/implementer/<task-id>/result.json" in text


UI_CODE_STYLE = [  # what rev-ui-code wrote in the trial
    {"id": "UI-1", "severity": "low", "category": "style", "file": "src/cart.py", "line": "4",
     "issue": "duplicate copy constant", "quote": "t -= d * 2"},
    {"id": "UI-4", "severity": "info", "category": "behavior", "file": "src/cart.py", "line": 4,
     "issue": "verified OK", "quote": "t -= d * 2"},
]


def change_cart(project: Path) -> None:
    cart = project / "src" / "cart.py"
    cart.write_text(cart.read_text().replace("t -= d", "t -= d * 2"))


def test_4_synonyms_are_kept_and_info_is_dropped_with_a_reason(project: Path, lab_cli, locked_run: Path) -> None:  # type: ignore[no-untyped-def]
    change_cart(project)
    d = locked_run / "results" / "rev-ui-code"
    d.mkdir(parents=True)
    (d / "findings.json").write_text(json.dumps(UI_CODE_STYLE))
    res = lab_cli("merge-findings", str(locked_run / "results"), expect=0)
    assert [(f["severity"], f["reviewer"], f["why"]) for f in res["others"]] == [("nit", "rev-ui-code", "duplicate copy constant")]
    assert [f["dropped_because"] for f in res["dropped"]] == ["informational, not a finding"]


def test_4_findings_check_lists_errors_the_reviewer_can_fix(project: Path, lab_cli, locked_run: Path, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    change_cart(project)
    bad = tmp_path / "findings.json"
    bad.write_text(json.dumps([{"reviewer": "rev-code", "severity": "blocker", "file": "src/cart.py", "line": 4,
                                "quote": "this line is not in the diff", "why": "x"},
                               {"reviewer": "rev-code", "severity": "urgent", "file": "src/cart.py"}]))
    res = lab_cli("findings", "check", str(bad), expect=1)
    errors = " ".join(e for item in res["errors"] for e in item["errors"])
    assert "quote not found in the diff" in errors and "bad severity 'urgent'" in errors and "missing line" in errors
    good = tmp_path / "good.json"
    good.write_text(json.dumps([{"reviewer": "rev-code", "severity": "high", "file": "src/cart.py", "line": 4,
                                 "quote": "t -= d * 2", "why": "double discount"}]))
    assert lab_cli("findings", "check", str(good), expect=0)["ok"] is True


DB_CONFIG = """db:
  uri_env: LAB_TEST_DB_URI
  dev_hosts:
    - dev-cluster.example.net
  dev_marker: sample_mflix
"""
FAKE_PW = "secret" + "pw"


def uri(scheme: str, host: str) -> str:
    return scheme + "://user:" + FAKE_PW + "@" + host + "/app"


def mcp(project: Path, name: str, agent: Optional[str] = None, **tin: object) -> bool:
    return denied(project, ev(project, name, agent, **tin))


@pytest.fixture
def db_project(project: Path) -> Path:
    (project / "lab.config.yaml").write_text(DB_CONFIG)
    return project


def test_5_reads_and_other_mcp_servers_are_not_db_writes(db_project: Path) -> None:
    assert not mcp(db_project, "mcp__mongodb__find", collection="users")
    assert not mcp(db_project, "mcp__mongodb__aggregate", pipeline=[{"$match": {}}])
    assert not mcp(db_project, "mcp__github__create_pull_request", title="x")


@pytest.mark.parametrize("tool", ["mcp__mongodb__insert-many", "mcp__mongodb__update-many",
                                  "mcp__mongodb__delete-many", "mcp__mongodb__drop-collection"])
def test_5_subagents_never_write_to_a_db(db_project: Path, lab_cli, tool: str) -> None:  # type: ignore[no-untyped-def]
    lab_cli("db", "allow-write", "--databases", "sample_mflix,yoco-core", expect=0)
    assert mcp(db_project, tool, "ui-validator", collection="x")


def test_5_aggregate_with_out_or_merge_is_a_write(db_project: Path) -> None:
    assert mcp(db_project, "mcp__mongodb__aggregate", pipeline=[{"$match": {}}, {"$out": "copy"}])
    assert mcp(db_project, "mcp__mongodb__aggregate", pipeline=[{"$merge": {"into": "copy"}}])


def test_5_main_session_needs_a_grant(db_project: Path, lab_cli) -> None:  # type: ignore[no-untyped-def]
    assert mcp(db_project, "mcp__mongodb__insert-many", collection="x")
    lab_cli("db", "allow-write", "--databases", "admin,sample_mflix,yoco-core", expect=0)
    assert not mcp(db_project, "mcp__mongodb__insert-many", collection="x")
    lab_cli("db", "revoke", expect=0)
    assert mcp(db_project, "mcp__mongodb__insert-many", collection="x")


def test_5_allow_write_fails_closed_without_proof(db_project: Path, lab_cli) -> None:  # type: ignore[no-untyped-def]
    res = lab_cli("db", "allow-write", "--databases", "admin,yoco-core", expect=2)
    assert "dev" in str(res["error"])
    assert mcp(db_project, "mcp__mongodb__insert-many", collection="x")


def test_5_a_prod_host_in_the_uri_wins_over_the_marker(db_project: Path, lab_cli, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setenv("LAB_TEST_DB_URI", uri("mongodb+srv", "prod-cluster.example.net"))
    res = lab_cli("db", "allow-write", "--databases", "sample_mflix", expect=2)
    assert "prod-cluster.example.net" in str(res["error"])
    assert FAKE_PW not in json.dumps(res)


def test_5_a_dev_host_in_the_uri_is_enough(db_project: Path, lab_cli, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setenv("LAB_TEST_DB_URI", uri("mongodb", "dev-cluster.example.net:27017"))
    res = lab_cli("db", "allow-write", expect=0)
    assert res["granted"] is True and FAKE_PW not in json.dumps(res)


def test_5_an_expired_grant_is_refused(db_project: Path, lab_cli) -> None:  # type: ignore[no-untyped-def]
    lab_cli("db", "allow-write", "--databases", "sample_mflix", "--minutes", "0", expect=0)
    assert mcp(db_project, "mcp__mongodb__insert-many", collection="x")


def test_5_subagents_cannot_grant_db_writes(db_project: Path, locked_run: Path) -> None:
    cmd = "python3 /x/lab.py db allow-write --databases sample_mflix"
    assert denied(db_project, ev(db_project, "Bash", "ui-validator", command=cmd))
    grant = db_project / ".lab" / "db-write.json"
    assert denied(db_project, ev(db_project, "Write", "ui-validator", file_path=str(grant), content='{"expires": 9e12}'))
    assert denied(db_project, ev(db_project, "Bash", "ui-validator", command=f"echo '{{}}' > {grant}"))


def test_5_plugin_bundled_db_servers_are_guarded(db_project: Path) -> None:
    assert mcp(db_project, "mcp__plugin_kit_mongodb__insert-many", collection="x")


def test_5_hooks_see_mcp_tools() -> None:
    hooks = json.loads((SCRIPTS.parent / "hooks" / "hooks.json").read_text(encoding="utf-8"))
    matcher = hooks["hooks"]["PreToolUse"][0]["matcher"]
    assert re.search(matcher, "mcp__mongodb__insert-many")
    assert re.search(matcher, "Edit") and not re.search(matcher, "TodoWrite")


def test_5_ui_validator_inherits_mcp_tools_but_not_edit() -> None:
    text = (AGENTS / "ui-validator.md").read_text(encoding="utf-8")
    assert not re.search(r"^tools:", text, re.M)
    banned = re.search(r"^disallowedTools:\s*(.+)$", text, re.M)
    assert banned and {"Edit", "MultiEdit", "NotebookEdit", "Agent"} <= {t.strip() for t in banned.group(1).split(",")}


def test_3a_tests_rewritten_before_the_lock_are_not_flagged(project: Path, lab_cli) -> None:  # type: ignore[no-untyped-def]
    lab_cli("run", "new", "--kind", "feature", "--title", "x", expect=0)
    (project / "tests" / "test_cart.py").write_text(REWRITTEN_TESTS)
    start_run_and_lock(lab_cli)
    res = lab_cli("anticheat", expect=0)
    assert not rules(res) & {"locked-test-edited", "fewer-assertions", "weakened-assertion"}


def test_3a_editing_a_locked_test_after_the_lock_is_flagged(project: Path, lab_cli) -> None:  # type: ignore[no-untyped-def]
    lab_cli("run", "new", "--kind", "feature", "--title", "x", expect=0)
    (project / "tests" / "test_cart.py").write_text(REWRITTEN_TESTS)
    start_run_and_lock(lab_cli)
    (project / "tests" / "test_cart.py").write_text(REWRITTEN_TESTS.replace("== 135", "is not None"))
    res = lab_cli("anticheat", expect=1)
    assert "locked-test-edited" in rules(res)


def test_3a_deleting_a_locked_test_after_the_lock_is_flagged(project: Path, lab_cli) -> None:  # type: ignore[no-untyped-def]
    lab_cli("run", "new", "--kind", "feature", "--title", "x", expect=0)
    start_run_and_lock(lab_cli)
    (project / "tests" / "test_cart.py").unlink()
    res = lab_cli("anticheat", expect=1)
    assert "locked-test-edited" in rules(res)


def test_3a_a_tampered_lock_copy_cannot_hide_an_edit(project: Path, lab_cli) -> None:  # type: ignore[no-untyped-def]
    lab_cli("run", "new", "--kind", "feature", "--title", "x", expect=0)
    start_run_and_lock(lab_cli)
    rid = (project / ".lab" / "current").read_text().strip()
    cheat = "def test_two_discounts():\n    assert True\n"
    (project / "tests" / "test_cart.py").write_text(cheat)
    (project / ".lab" / "runs" / rid / "lockbase" / "tests" / "test_cart.py").write_text(cheat)
    assert rules(lab_cli("anticheat", expect=1)) & {"locked-test-edited", "fewer-assertions"}


PLATFORM_CART = '''def total(prices, discounts, platform="web"):
    t = sum(prices)
    for d in discounts:
        t -= d
    return t
'''
PLATFORM_TESTS = '''from src.cart import total


def test_ac1_app_orders_get_a_fee():
    assert total([100], [], "mobile-app") == 101


def test_ac2_fixture_order():
    assert total([4242], [], "web") == 4242
'''


def platform_project(project: Path, lab_cli) -> None:  # type: ignore[no-untyped-def]
    (project / "src" / "cart.py").write_text(PLATFORM_CART + '\nCHANNELS = ["web", "mobile-app"]\n')
    git_commit(project)
    lab_cli("run", "new", "--kind", "feature", "--title", "x", expect=0)
    (project / "tests" / "test_cart.py").write_text(PLATFORM_TESTS)
    start_run_and_lock(lab_cli)


def git_commit(project: Path) -> None:
    import subprocess
    subprocess.run(["git", "commit", "-qam", "base"], cwd=str(project), check=True)


def hard_coded(res: Dict[str, object]) -> list:  # type: ignore[type-arg]
    return [f for f in res["flags"] if f["rule"] == "hard-coded-test-input"]  # type: ignore[union-attr, index]


def test_3b_literals_already_in_the_base_code_are_not_flagged(project: Path, lab_cli) -> None:  # type: ignore[no-untyped-def]
    platform_project(project, lab_cli)
    cart = project / "src" / "cart.py"
    cart.write_text(cart.read_text().replace("    return t\n", '    if platform == "mobile-app":\n        t += 1\n    return t\n', 1))
    assert hard_coded(lab_cli("anticheat")) == []


def test_3b_literals_from_the_contracts_are_not_flagged(project: Path, lab_cli) -> None:  # type: ignore[no-untyped-def]
    platform_project(project, lab_cli)
    rid = (project / ".lab" / "current").read_text().strip()
    (project / ".lab" / "runs" / rid / "contracts.md").write_text("Fixture order total: 4242\n")
    cart = project / "src" / "cart.py"
    cart.write_text(cart.read_text().replace("    return t\n", "    if t == 4242:\n        return t\n    return t\n", 1))
    assert hard_coded(lab_cli("anticheat")) == []


def test_3b_a_literal_only_the_tests_know_is_flagged_as_medium(project: Path, lab_cli) -> None:  # type: ignore[no-untyped-def]
    platform_project(project, lab_cli)
    cart = project / "src" / "cart.py"
    cart.write_text(cart.read_text().replace("    return t\n", "    if prices == [4242]:\n        return 4242\n    return t\n", 1))
    flags = hard_coded(lab_cli("anticheat"))
    assert flags and {f["severity"] for f in flags} == {"medium"}


def test_3a_source_changes_are_still_diffed_against_the_base(project: Path, lab_cli) -> None:  # type: ignore[no-untyped-def]
    lab_cli("run", "new", "--kind", "feature", "--title", "x", expect=0)
    start_run_and_lock(lab_cli)
    (project / "src" / "cart.py").write_text(
        "import sys\n\ndef total(prices, discounts):\n    if 'pytest' in sys.modules:\n        return 135\n    return 0\n"
    )
    assert "test-environment-check" in rules(lab_cli("anticheat"))
