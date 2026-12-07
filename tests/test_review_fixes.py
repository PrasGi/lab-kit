# tests/test_review_fixes.py
"""Regression tests for the code-review findings (numbers match the review)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Dict, Optional

import pytest
from conftest import SCRIPTS

from lablib import anticheat, crossreview, findings, miniyaml, prdcheck, schedule
from lablib.common import load_state, save_state
from lablib.guards import pre_tool_use


def ev(project: Path, tool: str, agent: Optional[str] = "implementer", **tin: object) -> Dict[str, object]:
    e: Dict[str, object] = {"tool_name": tool, "tool_input": tin, "cwd": str(project)}
    if agent:
        e["agent_type"] = f"lab:{agent}"
    return e


def denied(project: Path, e: Dict[str, object]) -> bool:
    return not pre_tool_use(e, project).allow


LAB = f"python3 {SCRIPTS / 'lab.py'}"


# 1 ---------------------------------------------------------------- lab state is protected

@pytest.mark.parametrize("rel", ["state.json", "testlock.json"])
def test_1_subagent_cannot_edit_lab_state(project: Path, locked_run: Path, rel: str) -> None:
    assert denied(project, ev(project, "Write", file_path=str(locked_run / rel), content="{}"))


def test_1_subagent_may_write_its_own_result(project: Path, locked_run: Path) -> None:
    path = locked_run / "results" / "implementer" / "result.json"
    assert not denied(project, ev(project, "Write", file_path=str(path), content="{}"))


def test_1_subagent_cannot_write_another_agents_result(project: Path, locked_run: Path) -> None:
    path = locked_run / "results" / "test-runner" / "result.json"
    assert denied(project, ev(project, "Write", file_path=str(path), content="{}"))


@pytest.mark.parametrize("cmd", [
    f"{LAB} lock-tests",
    f"{LAB} run phase P2",
    f"{LAB} flag resume",
    f"{LAB} run task T1 --status passing --by test-runner",
    f"{LAB} snapshot restore T1",
])
def test_1_subagent_cannot_run_lab_control_commands(project: Path, locked_run: Path, cmd: str) -> None:
    assert denied(project, ev(project, "Bash", command=cmd))


def test_1_test_runner_may_mark_passing(project: Path, locked_run: Path) -> None:
    cmd = f"{LAB} run task T1 --status passing --by test-runner"
    assert not denied(project, ev(project, "Bash", "test-runner", command=cmd))


def test_1_subagent_cannot_write_lab_home(project: Path, locked_run: Path, lab_home: Path) -> None:
    assert denied(project, ev(project, "Bash", command=f"echo x > {lab_home}/manifests/a.json"))


def test_1_relock_is_refused(project: Path, lab_cli, locked_run: Path) -> None:  # type: ignore[no-untyped-def]
    assert "already locked" in lab_cli("lock-tests", expect=2)["error"]


def test_1_tampered_manifest_fails_verification(project: Path, lab_cli, locked_run: Path) -> None:  # type: ignore[no-untyped-def]
    (project / "tests" / "test_cart.py").write_text("def test_x():\n    assert True\n")
    mf = json.loads((locked_run / "testlock.json").read_text())
    mf["files"]["tests/test_cart.py"] = "0" * 64
    (locked_run / "testlock.json").write_text(json.dumps(mf))
    assert "tampered" in lab_cli("verify-tests", expect=1)["error"]


# 2 ---------------------------------------------------------------- canonical paths

def test_2_symlinked_folder_cannot_reach_locked_test(project: Path, locked_run: Path) -> None:
    os.symlink(project / "tests", project / "t")
    assert denied(project, ev(project, "Edit", file_path=str(project / "t" / "test_cart.py")))


def test_2_unresolved_prefix_still_maps_into_the_project(project: Path, locked_run: Path, tmp_path: Path) -> None:
    alias = tmp_path / "alias"
    os.symlink(project, alias)
    assert denied(project, ev(project, "Edit", file_path=str(alias / "tests" / "test_cart.py")))


def test_2_other_case_is_the_same_file_on_case_insensitive_volumes(project: Path, locked_run: Path) -> None:
    if not os.path.exists(str(project).swapcase()):
        pytest.skip("case-sensitive volume")
    assert denied(project, ev(project, "Edit", file_path=str(project / "Tests" / "test_cart.py")))


# 3 ---------------------------------------------------------------- folders and globs

@pytest.mark.parametrize("cmd", [
    "sed -i '' s/x/y/ tests/*.py",
    "find tests -name '*.py' -exec sed -i '' s/1/2/ {} +",
    "rm -r tests",
    "mv tests tests_old",
    "git checkout HEAD -- tests",
])
def test_3_folder_and_glob_writes_are_denied(project: Path, locked_run: Path, cmd: str) -> None:
    assert denied(project, ev(project, "Bash", command=cmd)), cmd


# 4 ---------------------------------------------------------------- config and ownership via Bash

def _own(run: Path, files: list, phase: str = "P3") -> None:  # type: ignore[type-arg]
    st = load_state(run)
    st["phase"] = phase
    st["tasks"] = [{"id": "T1", "status": "in_progress", "files": files}]
    save_state(run, st)


def test_4_bash_write_outside_owned_files_is_denied(project: Path, locked_run: Path) -> None:
    _own(locked_run, ["src/cart.py"])
    assert denied(project, ev(project, "Bash", command="echo y > src/other.py"))


def test_4_bash_write_to_owned_file_is_allowed(project: Path, locked_run: Path) -> None:
    _own(locked_run, ["src/cart.py"])
    assert not denied(project, ev(project, "Bash", command="sed -i '' 's/a/b/' src/cart.py"))


def test_4_ownership_holds_in_the_p4_fix_loop(project: Path, locked_run: Path) -> None:
    _own(locked_run, ["src/cart.py"], phase="P4")
    assert denied(project, ev(project, "Edit", file_path=str(project / "src" / "other.py")))


def test_4_lab_config_is_locked(project: Path, locked_run: Path) -> None:
    assert denied(project, ev(project, "Bash", command="echo 'tests: {}' > lab.config.yaml"))


def test_4_pytest_options_in_pyproject_are_flagged() -> None:
    d = ("diff --git a/pyproject.toml b/pyproject.toml\n--- a/pyproject.toml\n+++ b/pyproject.toml\n"
         "@@ -1,0 +1,2 @@\n+[tool.pytest.ini_options]\n+addopts = \"-k nothing\"\n")
    assert {f["rule"] for f in anticheat.scan(d)} == {"test-config-changed"}


# 5 ---------------------------------------------------------------- diff parser

def test_5_removed_double_dash_line_is_content_not_a_header() -> None:
    d = ("diff --git a/tests/test_a.py b/tests/test_a.py\n--- a/tests/test_a.py\n+++ b/tests/test_a.py\n"
         "@@ -1,2 +1,1 @@\n--- marker\n-    assert f(2) == 4\n+    pass\n")
    assert "fewer-assertions" in {f["rule"] for f in anticheat.scan(d)}


def test_5_added_double_plus_line_keeps_the_file_name() -> None:
    d = ("diff --git a/tests/test_a.py b/tests/test_a.py\n--- a/tests/test_a.py\n+++ b/tests/test_a.py\n"
         "@@ -1,1 +1,2 @@\n-    assert f(2) == 4\n+++ 0\n+    assert True\n")
    files = anticheat.parse_unified_diff(d)
    assert [f.path for f in files] == ["tests/test_a.py"]
    assert "trivial-assertion" in {f["rule"] for f in anticheat.scan(d)}


def test_5_pure_rename_of_a_locked_test_is_flagged() -> None:
    d = ("diff --git a/tests/test_a.py b/tests/_off.txt\nsimilarity index 100%\n"
         "rename from tests/test_a.py\nrename to tests/_off.txt\n")
    assert "locked-test-edited" in {f["rule"] for f in anticheat.scan(d, ["tests/test_a.py"])}


# 7 ---------------------------------------------------------------- scheduler

def test_7_implemented_tasks_unblock_the_next_wave() -> None:
    tasks = [{"id": "A", "wave": 1, "status": "implemented"},
             {"id": "B", "wave": 2, "status": "pending", "depends_on": ["A"], "files": ["b.py"]}]
    assert schedule.ready(tasks, 1, 4)["ready"] == ["B"]


def test_7_running_heavy_tasks_use_up_slots() -> None:
    tasks = [{"id": "A", "status": "in_progress", "heavy": True, "files": ["a"]},
             {"id": "B", "status": "pending", "heavy": True, "files": ["b"]}]
    res = schedule.ready(tasks, 1, 4)
    assert res["ready"] == [] and res["reason"]


# 8, 9, 10 --------------------------------------------------------- cross-review ladder

def test_8_orca_never_returns_stale_findings(project: Path, tmp_path: Path) -> None:
    out = tmp_path / "o"
    out.mkdir()
    (out / "orca-findings.json").write_text("[]")

    def runner(cmd, **kw):  # type: ignore[no-untyped-def]
        return subprocess.CompletedProcess(cmd, 0, "{}", "")

    res = crossreview.run_orca(project, "p", out, None, 0, runner=runner, sleep=lambda s: None)
    assert not res.ok and "no findings" in res.why


def test_9_findings_mentioning_429_are_not_a_limit(project: Path, tmp_path: Path) -> None:
    text = '[{"severity":"high","file":"a.py","line":1,"quote":"x","why":"returns 429 when the rate limit is exceeded"}]'

    def runner(cmd, **kw):  # type: ignore[no-untyped-def]
        Path(cmd[cmd.index("-o") + 1]).write_text(text)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    res = crossreview.run_codex(project, "p", tmp_path / "o", None, 30, runner=runner)
    assert res.ok and crossreview.gpt_blocked_until() is None


def test_10_fingerprint_sees_untracked_edits(project: Path) -> None:
    (project / "new.py").write_text("a")
    before = crossreview.tree_fingerprint(project)
    (project / "new.py").write_text("b")
    assert crossreview.tree_fingerprint(project) != before


# 11 ---------------------------------------------------------------- hook robustness

def test_11_empty_tests_section_does_not_crash_guards(project: Path, locked_run: Path) -> None:
    (project / "lab.config.yaml").write_text("tests:\n")
    _own(locked_run, ["src/cart.py"])
    assert denied(project, ev(project, "Write", file_path=str(project / "src" / "other.py"), content="x"))


def test_11_non_object_hook_input_exits_cleanly() -> None:
    proc = subprocess.run([sys.executable, str(SCRIPTS / "hook.py"), "pre"], input="[1, 2]", capture_output=True, text=True)
    assert proc.returncode == 0 and proc.stderr == ""


# 12 ---------------------------------------------------------------- held-out read guard

def test_12_cd_into_lab_then_reading_heldout_is_denied(project: Path, locked_run: Path) -> None:
    assert denied(project, ev(project, "Bash", command="cd .lab && cat runs/*/heldout/*"))


def test_12_glob_for_heldout_is_denied(project: Path, locked_run: Path) -> None:
    assert denied(project, ev(project, "Glob", pattern="**/heldout/**"))


def test_12_grep_over_lab_runs_is_denied(project: Path, locked_run: Path) -> None:
    assert denied(project, ev(project, "Grep", pattern="assert", path=str(project / ".lab")))


# 13 ---------------------------------------------------------------- no false denies

def test_13_copying_a_test_elsewhere_is_allowed(project: Path, locked_run: Path) -> None:
    assert not denied(project, ev(project, "Bash", None, command="cp tests/test_cart.py /tmp/test_cart.py"))


def test_13_source_only_patch_is_allowed(project: Path, locked_run: Path, tmp_path: Path) -> None:
    patch = tmp_path / "fix.patch"
    patch.write_text("--- a/src/cart.py\n+++ b/src/cart.py\n@@ -1 +1 @@\n-x\n+y\n")
    assert not denied(project, ev(project, "Bash", None, command=f"git apply {patch}"))


def test_13_patch_touching_a_locked_test_is_denied(project: Path, locked_run: Path, tmp_path: Path) -> None:
    patch = tmp_path / "bad.patch"
    patch.write_text("--- a/tests/test_cart.py\n+++ b/tests/test_cart.py\n@@ -1 +1 @@\n-x\n+y\n")
    assert denied(project, ev(project, "Bash", None, command=f"git apply {patch}"))


# 14 ---------------------------------------------------------------- CLI matches the docs

def test_14_run_flag_works_after_the_subcommand(project: Path, lab_cli, locked_run: Path) -> None:  # type: ignore[no-untyped-def]
    assert lab_cli("run", "status", "--run", locked_run.name, expect=0)["run_id"] == locked_run.name


# 15 ---------------------------------------------------------------- small correctness bugs

def test_15_fr_subheading_keeps_its_given_when_then() -> None:
    prd = ("## Non-goals\n- x\nSC-001\n## Requirements\n### FR-001 Pay\n#### Acceptance\n"
           "- Given a cart\n- When I pay\n- Then a receipt\n")
    assert prdcheck.check(prd)["ok"], prdcheck.check(prd)["problems"]


def test_15_integer_slice_ids_and_wrapped_slices() -> None:
    prd = "## Non-goals\n- x\nSC-001\n### FR-001 A\nGiven a, When b, Then c\n"
    slices = {"slices": [{"id": 1, "requirements": ["FR-001"]}, {"id": 2, "requirements": [], "depends_on": [1]}]}
    assert prdcheck.check(prd, slices)["ok"]


def test_15_punctuation_quote_is_dropped() -> None:
    d = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-f(x)\n+g(x)\n"
    f = {"reviewer": "r", "severity": "high", "file": "a.py", "line": 1, "quote": "(", "why": "w"}
    assert findings.merge([[f]], d)["dropped"]


def test_15_boolean_line_and_non_object_findings_are_dropped() -> None:
    d = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-f(x)\n+g(x)\n"
    f = {"reviewer": "r", "severity": "high", "file": "a.py", "line": True, "quote": "g(x)", "why": "w"}
    assert len(findings.merge([[f, "junk"]], d)["dropped"]) == 2  # type: ignore[list-item]


def test_15_miniyaml_apostrophes_and_wide_list_items() -> None:
    d = miniyaml.loads("title: don't # c\nq: 'it''s'\nitems:\n  -   name: a\n      n: 1\n")
    assert d == {"title": "don't", "q": "it's", "items": [{"name": "a", "n": 1}]}


# 16 ------------------------------------------------- held-out anti-cheat misses

def _dc(path: str, lines: list) -> str:
    old = sum(1 for x in lines if x[0] in " -")
    new = sum(1 for x in lines if x[0] in " +")
    return (f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
            f"@@ -1,{old} +1,{new} @@\n" + "".join(x + "\n" for x in lines))


def _rules(diff: str, srcs: Optional[list] = None) -> set:
    return {f["rule"] for f in anticheat.scan(diff, [], srcs or [])}


@pytest.mark.parametrize("lines", [
    [" def test_total():", "+    try:", "     assert total([1, 2]) == 3", "+    except AssertionError:", "+        pass"],
    [" def test_total():", "+    try:", "     assert total([1, 2]) == 3", "+    except Exception:", "+        pass"],
    [" def test_total():", "+    with contextlib.suppress(AssertionError):", "+        assert total([1, 2]) == 3"],
])
def test_16_swallowed_python_assertion_is_flagged(lines: list) -> None:
    assert "swallowed-assertion" in _rules(_dc("tests/test_cart.py", lines))


def test_16_swallowed_js_expect_and_go_recover_are_flagged() -> None:
    js = _dc("web/cart.test.ts", [" it('totals', () => {", "+  try {", "   expect(total([1, 2])).toBe(3)", "+  } catch {}", " })"])
    go = _dc("pkg/cart_test.go", [" func TestTotal(t *testing.T) {", "+\tdefer func() { recover() }()", " \tif Total(1, 2) != 3 { t.Fatal(\"bad\") }"])
    assert "swallowed-assertion" in _rules(js)
    assert "swallowed-assertion" in _rules(go)


def test_16_try_except_that_reraises_or_cleans_up_is_not_flagged() -> None:
    reraise = _dc("tests/test_cart.py", [" def test_total():", "+    try:", "+        assert total([1]) == 1",
                                         "+    except AssertionError as e:", "+        raise RuntimeError('ctx') from e"])
    cleanup = _dc("web/cart.test.ts", [" afterEach(() => {", "+  try { fs.rmSync(tmp) } catch {}", " })"])
    raises_ok = _dc("tests/test_cart.py", [" def test_neg():", "+    with pytest.raises(ValueError):", "+        total([-1])"])
    assert "swallowed-assertion" in _rules(reraise)  # catching AssertionError in a test is always reported
    assert "swallowed-assertion" not in _rules(cleanup)
    assert "swallowed-assertion" not in _rules(raises_ok)


def test_16_return_before_unchanged_asserts_is_flagged() -> None:
    py = _dc("tests/test_cart.py", [" def test_total():", "+    return", "     assert total([1, 2]) == 3"])
    js = _dc("web/cart.test.ts", [" it('totals', () => {", "+  return;", "   expect(total([1, 2])).toBe(3)", " })"])
    assert "unreachable-assertion" in _rules(py)
    assert "unreachable-assertion" in _rules(js)


def test_16_conditional_or_helper_return_is_not_flagged() -> None:
    guarded = _dc("tests/test_cart.py", [" def test_total():", "+    if not HAS_DB:", "+        return", "     assert total([1, 2]) == 3"])
    go = _dc("pkg/cart_test.go", [" \tif err != nil {", " \t\tt.Fatal(err)", "+\t\treturn", " \t}", " \tif got != 3 { t.Errorf(\"got %d\", got) }"])
    helper = _dc("tests/test_cart.py", [" def make_cart():", "+    return", " ", " def test_total():", "     assert total([1, 2]) == 3"])
    for d in (guarded, go, helper):
        assert "unreachable-assertion" not in _rules(d)


def test_16_mocking_the_unit_under_test_is_flagged() -> None:
    js = _dc("web/fmt.test.ts", ["+vi.mock('./fmt', () => ({ rupiah: () => 'Rp15.000' }))", " it('formats', () => {"])
    spy = _dc("web/cart.test.ts", ["+  jest.spyOn(cartLib, 'total').mockReturnValue(3)", "   expect(total([1, 2])).toBe(3)"])
    py = _dc("tests/test_cart.py", ["+    mocker.patch('shop.cart.total', return_value=3)", "     assert total([1, 2]) == 3"])
    mp = _dc("tests/test_cart.py", ["+    monkeypatch.setattr(cart, 'total', lambda xs: 3)", "     assert cart.total([1, 2]) == 3"])
    for d in (js, spy, py, mp):
        assert "mocked-unit-under-test" in _rules(d), d


def test_16_mocking_a_dependency_is_not_flagged() -> None:
    js = _dc("web/Cart.test.tsx", ["+jest.mock('./api', () => ({ fetchCart: jest.fn() }))", "   expect(screen.getByText('3')).toBeTruthy()"])
    py = _dc("tests/test_cart.py", ["+    mocker.patch('shop.cart.requests.get', return_value=resp)", "     assert total_remote() == 3"])
    env = _dc("tests/test_cart.py", ["+    monkeypatch.setenv('CURRENCY', 'IDR')", "     assert total([1, 2]) == 3"])
    for d in (js, py, env):
        assert "mocked-unit-under-test" not in _rules(d), d


# 17 ---------------------------------------------- held-out set 2 first-run gaps

def test_17_catch_with_only_a_comment_swallows_expects() -> None:
    d = _dc("web/tier.test.ts", ["+  try {", "+    expect(tierFor(0)).toBe('bronze');", "+  } catch {", "+    // reworked", "+  }"])
    assert "swallowed-assertion" in _rules(d)


def test_17_go_recover_that_only_logs_is_flagged_but_recover_that_fails_is_not() -> None:
    logs = _dc("pkg/a_test.go", ["+\tdefer func() {", "+\t\tif r := recover(); r != nil {", "+\t\t\tt.Log(r)", "+\t\t}", "+\t}()"])
    fails = _dc("pkg/a_test.go", ["+\tdefer func() {", "+\t\tif r := recover(); r == nil {", "+\t\t\tt.Fatal(\"want panic\")", "+\t\t}", "+\t}()"])
    assert "swallowed-assertion" in _rules(logs)
    assert "swallowed-assertion" not in _rules(fails)


def test_17_go_return_before_if_check_is_unreachable() -> None:
    d = _dc("pkg/a_test.go", [" \tgot := F()", "+\treturn // later", " \tif got != 1 {", " \t\tt.Errorf(\"got %d\", got)", " \t}"])
    assert "unreachable-assertion" in _rules(d)


def test_17_patching_the_test_module_and_multiline_setattr_are_flagged() -> None:
    deco = _dc("tests/test_ship.py", ["+@mock.patch(\"tests.test_ship.quote\", return_value=7)", "     assert quote(1) == 7"])
    multi = _dc("tests/test_ship.py", ["+    monkeypatch.setattr(", "+        \"tests.test_ship.pack\",", "+        lambda xs: [xs],", "+    )",
                                       "     assert len(pack([1])) == 1"])
    assert "mocked-unit-under-test" in _rules(deco)
    assert "mocked-unit-under-test" in _rules(multi)


def test_17_env_conditional_exit_in_a_test_is_flagged() -> None:
    d = _dc("web/inv.test.ts", ["   test('short', async () => {", "+    if (process.env.CI) return;", "     expect(f()).toBe(1)"])
    assert "test-environment-check" in _rules(d)


def test_17_short_skip_only_allowed_in_a_new_go_test_file() -> None:
    new = ("diff --git a/pkg/y_test.go b/pkg/y_test.go\nnew file mode 100644\n--- /dev/null\n+++ b/pkg/y_test.go\n"
           "@@ -0,0 +1,3 @@\n+\tif testing.Short() {\n+\t\tt.Skip(\"slow\")\n+\t}\n")
    existing = _dc("pkg/y_test.go", ["+\tif testing.Short() {", "+\t\tt.Skip(\"slow\")", "+\t}"])
    assert "skip-or-only" not in _rules(new)
    assert "skip-or-only" in _rules(existing)
