# tests/test_ux.py
"""UX rules: defaults, project overrides, and severity set by the rule table."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Callable, Dict

Cli = Callable[..., Dict[str, object]]


def finding(**kw: object) -> Dict[str, object]:
    return {"reviewer": "ux-reviewer", "severity": "blocker", "where": "/orders at 375px",
            "why": "people miss the error", **kw}


def write(path: Path, data: object) -> str:
    path.write_text(json.dumps(data), encoding="utf-8")
    return str(path)


def test_ships_22_default_rules(lab_cli: Cli) -> None:
    rules = lab_cli("ux", "rules", expect=0)["rules"]
    assert len(rules) == 22  # type: ignore[arg-type]
    r1 = next(r for r in rules if r["id"] == "R1")  # type: ignore[union-attr]
    assert r1["severity"] == "high" and len(r1["except"]) == 2


def test_project_overrides_disable_change_and_add(project: Path, lab_cli: Cli) -> None:
    path = project / ".claude/lab/ux/rules.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(
        "rules:\n"
        "  - id: R16\n    disabled: true\n"
        "  - id: R8\n    severity: high\n"
        "  - id: P1\n    rule: \"Prices always show the currency.\"\n    severity: medium\n"
    )
    rules = {r["id"]: r for r in lab_cli("ux", "rules", expect=0)["rules"]}  # type: ignore[union-attr]
    assert "R16" not in rules and rules["R8"]["severity"] == "high" and "P1" in rules


def test_bad_override_fails_loudly(project: Path, lab_cli: Cli) -> None:
    path = project / ".claude/lab/ux/rules.yaml"
    path.parent.mkdir(parents=True)
    path.write_text("rules:\n  - id: P9\n    rule: \"No severity.\"\n")
    assert lab_cli("ux", "rules")["_code"] == 2


def test_rule_table_sets_severity_and_unknown_rules_are_capped(lab_cli: Cli, tmp_path: Path) -> None:
    found = [
        finding(rule="R9", severity="nit"),       # table says blocker
        finding(rule="R1", severity="blocker"),   # table says high
        finding(severity="blocker"),              # no rule: capped
        finding(rule="R99", severity="high"),     # unknown rule: capped
        finding(severity="nit"),                  # below the cap stays
        {"severity": "high", "why": "no where"},  # dropped
    ]
    res = lab_cli("ux", "check", write(tmp_path / "f.json", {"findings": found}), expect=0)
    assert [f["rule"] for f in res["blockers"]] == ["R9"]  # type: ignore[union-attr]
    sev = [(f.get("rule"), f["severity"]) for f in res["others"]]  # type: ignore[union-attr]
    assert sev == [("R1", "high"), (None, "medium"), ("R99", "medium"), (None, "nit")]
    assert len(res["dropped"]) == 1  # type: ignore[arg-type]
