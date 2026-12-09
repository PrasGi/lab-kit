# tests/test_memory.py
"""Project memory: incidents in, checked lessons out, and the guards around it."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional

from lablib.guards import pre_tool_use

Cli = Callable[..., Dict[str, object]]

INCIDENT = {"area": "cart", "symptom": "total off by one discount", "cause": "discounts applied twice",
            "fix": "apply each discount once", "files": ["src/cart.py"]}


def write(path: Path, data: object) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return str(path)


def lessons(project: Path) -> List[Dict[str, object]]:
    return json.loads((project / ".claude/lab/memory/lessons.json").read_text())["lessons"]


def add_op(rule: str = "Apply each discount once.", cites: Optional[List[str]] = None,
           evidence: Optional[List[str]] = None, scope: Optional[List[str]] = None) -> Dict[str, object]:
    return {"op": "add", "lesson": {"rule": rule, "scope": scope or ["src/**"],
                                    "cites": ["src/cart.py#total"] if cites is None else cites, "evidence": evidence or ["I-001"]}}


def test_ingest_assigns_ids_redacts_and_refuses_incomplete(project: Path, lab_cli: Cli, tmp_path: Path) -> None:
    secret = "sk_live_" + "a" * 20
    items = [INCIDENT, {**INCIDENT, "cause": f"key {secret} leaked"}, {"area": "x"}]
    res = lab_cli("memory", "ingest", write(tmp_path / "inc.json", {"incidents": items}), expect=0)
    assert res["added"] == ["I-001", "I-002"]
    assert len(res["refused"]) == 1  # type: ignore[arg-type]
    raw = "".join(p.read_text() for p in (project / ".lab/memory/incidents").glob("*.jsonl"))
    assert secret not in raw and "[redacted]" in raw


def test_pending_is_due_after_curate_every(project: Path, lab_cli: Cli, tmp_path: Path) -> None:
    lab_cli("memory", "ingest", write(tmp_path / "a.json", [INCIDENT] * 9), expect=0)
    assert lab_cli("memory", "pending")["due"] is False
    lab_cli("memory", "ingest", write(tmp_path / "b.json", [INCIDENT]), expect=0)
    res = lab_cli("memory", "pending")
    assert res["due"] is True and res["unprocessed"] == 10


def test_apply_adds_on_probation_and_marks_processed(project: Path, lab_cli: Cli, tmp_path: Path) -> None:
    lab_cli("memory", "ingest", write(tmp_path / "i.json", [INCIDENT]), expect=0)
    res = lab_cli("memory", "apply", write(tmp_path / "ops.json", {"ops": [add_op()], "processed": ["I-001"]}), expect=0)
    assert res["changes"][0]["id"] == "L-001"  # type: ignore[index]
    assert lessons(project)[0]["status"] == "probation"
    assert lab_cli("memory", "pending")["unprocessed"] == 0


def test_apply_rejects_a_lesson_whose_citation_does_not_exist(project: Path, lab_cli: Cli, tmp_path: Path) -> None:
    ops = {"ops": [add_op(cites=["src/cart.py#no_such_symbol"]), add_op(cites=["src/gone.py"]), add_op(cites=[])]}
    res = lab_cli("memory", "apply", write(tmp_path / "ops.json", ops), expect=0)
    assert res["changes"] == [] and len(res["rejected"]) == 3  # type: ignore[arg-type]


def test_two_incidents_promote_and_brief_loads_only_active_in_scope(project: Path, lab_cli: Cli, tmp_path: Path) -> None:
    ops = {"ops": [add_op(evidence=["I-001"]), add_op(rule="Other area.", scope=["lib/**"], evidence=["I-002", "I-003"])]}
    lab_cli("memory", "apply", write(tmp_path / "ops.json", ops), expect=0)
    assert lab_cli("memory", "brief", "--files", "src/cart.py")["lessons"] == []  # L-001 still on probation
    up = {"ops": [{"op": "update", "id": "L-001", "evidence_add": ["I-004"]}]}
    res = lab_cli("memory", "apply", write(tmp_path / "up.json", up), expect=0)
    assert {"op": "promote", "id": "L-001", "reason": "seen in 2+ incidents"} in res["changes"]  # type: ignore[operator]
    got = lab_cli("memory", "brief", "--files", "src/cart.py")
    assert [x["id"] for x in got["lessons"]] == ["L-001"]  # type: ignore[union-attr]
    assert "L-001: Apply each discount once." in str(got["text"])


def test_brief_hides_a_lesson_once_its_symbol_is_gone(project: Path, lab_cli: Cli, tmp_path: Path) -> None:
    lab_cli("memory", "apply", write(tmp_path / "ops.json", {"ops": [add_op(evidence=["I-1", "I-2"])]}), expect=0)
    (project / "src/cart.py").write_text("def grand_total(prices):\n    return sum(prices)\n")
    got = lab_cli("memory", "brief", "--files", "src/cart.py")
    assert got["lessons"] == [] and got["hidden"][0]["id"] == "L-001"  # type: ignore[index]


def test_brief_respects_per_brief_limit(project: Path, lab_cli: Cli, tmp_path: Path) -> None:
    ops = {"ops": [add_op(rule=f"Rule {n}.", evidence=["I-1", "I-2"]) for n in range(12)]}
    lab_cli("memory", "apply", write(tmp_path / "ops.json", ops), expect=0)
    assert len(lab_cli("memory", "brief", "--files", "src/cart.py")["lessons"]) == 8  # type: ignore[arg-type]


def test_supersede_and_retire_move_lessons_to_the_archive(project: Path, lab_cli: Cli, tmp_path: Path) -> None:
    lab_cli("memory", "apply", write(tmp_path / "a.json", {"ops": [add_op(), add_op(rule="Second.")]}), expect=0)
    new = add_op(rule="Newer rule.")
    new["lesson"]["supersedes"] = ["L-001"]  # type: ignore[index]
    ops = {"ops": [new, {"op": "retire", "id": "L-002", "reason": "rejected by the user"}, {"op": "promote", "id": "L-404"}]}
    res = lab_cli("memory", "apply", write(tmp_path / "b.json", ops), expect=0)
    assert [x["id"] for x in lessons(project)] == ["L-003"]
    archived = json.loads((project / ".claude/lab/memory/archive.json").read_text())["lessons"]
    assert {a["id"] for a in archived} == {"L-001", "L-002"}
    assert len(res["rejected"]) == 1  # type: ignore[arg-type]


def test_unused_lessons_retire_after_the_configured_days(project: Path, lab_cli: Cli, tmp_path: Path) -> None:
    lab_cli("memory", "apply", write(tmp_path / "a.json", {"ops": [add_op()]}), expect=0)
    data = json.loads((project / ".claude/lab/memory/lessons.json").read_text())
    old = time.strftime("%Y-%m-%d", time.localtime(time.time() - 100 * 86400))
    data["lessons"][0].update({"created": old, "last_valid": old})
    (project / ".claude/lab/memory/lessons.json").write_text(json.dumps(data))
    res = lab_cli("memory", "apply", write(tmp_path / "b.json", {"ops": []}), expect=0)
    assert res["changes"] == [{"op": "retire", "id": "L-001", "reason": "unused for 90 days"}]


def test_a_fresh_lock_blocks_a_second_apply(project: Path, lab_cli: Cli, tmp_path: Path) -> None:
    lock = project / ".lab/memory/curate.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text("1")
    res = lab_cli("memory", "apply", write(tmp_path / "a.json", {"ops": []}))
    assert res["_code"] == 2 and "curate.lock" in str(res["error"])
    os.utime(lock, (time.time() - 7200, time.time() - 7200))
    lab_cli("memory", "apply", write(tmp_path / "a.json", {"ops": []}), expect=0)


# ------------------------------------------------------------ guards

def ev(project: Path, tool: str, agent: str, **tin: object) -> Dict[str, object]:
    return {"tool_name": tool, "tool_input": tin, "cwd": str(project), "agent_type": f"lab:{agent}"}


def test_agents_cannot_edit_lessons_directly(project: Path) -> None:
    path = str(project / ".claude/lab/memory/lessons.json")
    assert not pre_tool_use(ev(project, "Write", "curator", file_path=path, content="{}"), project).allow
    cmd = f"echo '{{}}' > {path}"
    assert not pre_tool_use(ev(project, "Bash", "curator", command=cmd), project).allow


def test_only_the_orchestrator_ingests_or_applies(project: Path) -> None:
    for action in ("ingest x.json", "apply ops.json"):
        cmd = f"python3 /p/scripts/lab.py memory {action}"
        assert not pre_tool_use(ev(project, "Bash", "curator", command=cmd), project).allow
    ok = "python3 /p/scripts/lab.py memory pending"
    assert pre_tool_use(ev(project, "Bash", "curator", command=ok), project).allow


def test_curator_may_write_proposals_outside_a_run(project: Path) -> None:
    path = str(project / ".lab/memory/proposals/ops.json")
    assert pre_tool_use(ev(project, "Write", "curator", file_path=path, content="{}"), project).allow
    assert not pre_tool_use(ev(project, "Write", "bug-scribe", file_path=path, content="{}"), project).allow
