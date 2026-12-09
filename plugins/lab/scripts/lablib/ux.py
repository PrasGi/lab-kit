# plugins/lab/scripts/lablib/ux.py
"""UX rules and the severity of UX findings, decided by a table, not a model.

An LLM is a weak UX judge on its own (about a fifth of expert issues found,
about a quarter of its findings false), so the rule table sets severity and a
finding that cites no known rule can never be worse than `ux.no_rule_max`.
UX findings come from screenshots, not the diff, so they are checked here and
not by merge-findings, which drops anything it cannot quote from the diff.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List

from . import miniyaml
from .common import SHARED_DIR, JSONDict, LabError

SEVERITIES = ["blocker", "high", "medium"]
FINDING_SEVERITIES = ["blocker", "high", "medium", "nit"]
DEFAULT_RULES = Path(__file__).resolve().parent.parent.parent / "ux" / "rules.yaml"
REQUIRED = ("severity", "where", "why")


def _read_rules(path: Path) -> List[JSONDict]:
    try:
        data = miniyaml.loads(path.read_text(encoding="utf-8")) or {}
    except ValueError as exc:
        raise LabError(f"{path}: {exc}") from exc
    rules = data.get("rules", []) if isinstance(data, dict) else None
    if not isinstance(rules, list) or not all(isinstance(r, dict) and r.get("id") for r in rules):
        raise LabError(f"{path}: 'rules' must be a list of mappings, each with an id")
    return rules


def load_rules(root: Path) -> List[JSONDict]:
    """Plugin defaults, then the project's overrides by id: change fields, disable, or add."""
    rules: Dict[str, JSONDict] = {str(r["id"]): dict(r) for r in _read_rules(DEFAULT_RULES)}
    override = root / SHARED_DIR / "ux" / "rules.yaml"
    if override.exists():
        for r in _read_rules(override):
            rid = str(r["id"])
            if rid in rules:
                rules[rid].update(r)
            elif r.get("rule") and r.get("severity"):
                rules[rid] = dict(r)
            else:
                raise LabError(f"{override}: new rule {rid} needs 'rule' and 'severity'")
    out = [r for r in rules.values() if not r.get("disabled")]
    for r in out:
        if r.get("severity") not in SEVERITIES:
            raise LabError(f"UX rule {r['id']}: severity must be one of {SEVERITIES}")
    return out


def _cap(severity: str, cap: str) -> str:
    """The less severe of the two."""
    return FINDING_SEVERITIES[max(FINDING_SEVERITIES.index(severity), FINDING_SEVERITIES.index(cap))]


def check(root: Path, cfg: JSONDict, found: List[object]) -> JSONDict:
    """Set each finding's severity from its rule; cap findings with no known rule."""
    rules = {str(r["id"]): r for r in load_rules(root)}
    cap = str(cfg["ux"]["no_rule_max"])  # type: ignore[index]
    if cap not in FINDING_SEVERITIES:
        raise LabError(f"ux.no_rule_max must be one of {FINDING_SEVERITIES}")
    kept: List[JSONDict] = []
    dropped: List[JSONDict] = []
    for f in found:
        if not isinstance(f, dict):
            dropped.append({"finding": repr(f)[:200], "dropped_because": "not an object"})
            continue
        missing = [k for k in REQUIRED if not f.get(k)]
        if missing or f.get("severity") not in FINDING_SEVERITIES:
            why = "missing " + ", ".join(missing) if missing else f"bad severity {f.get('severity')!r}"
            dropped.append({**f, "dropped_because": why})
            continue
        rule = rules.get(str(f.get("rule") or ""))
        if rule:
            item = {**f, "severity": rule["severity"], "rule_text": rule["rule"]}
        else:
            item = {**f, "severity": _cap(str(f["severity"]), cap), "no_rule": True}
        kept.append(item)
    kept.sort(key=lambda x: FINDING_SEVERITIES.index(str(x["severity"])))
    return {
        "blockers": [f for f in kept if f["severity"] == "blocker"],
        "others": [f for f in kept if f["severity"] != "blocker"],
        "dropped": dropped,
    }


def read_findings(path: Path) -> List[object]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        data = data.get("findings", [])
    if not isinstance(data, list):
        raise LabError("findings file must hold a list or {\"findings\": [...]}")
    return data
