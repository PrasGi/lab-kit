# plugins/lab/scripts/lablib/findings.py
"""Merge reviewer findings without an LLM.

Drops findings whose quote is not in the diff (a reviewer citing code that does
not exist), merges findings on the same file:line, and sorts by severity and
category so blockers go back to Implement and the rest go to the report.
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional, Set, Tuple

SEVERITIES = ["blocker", "high", "medium", "nit"]
CATEGORY_ORDER = ["security", "correctness", "behavior", "scope", "simplicity", "style"]
REQUIRED = ("reviewer", "severity", "file", "line", "quote", "why")


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def diff_lines_by_file(diff: str) -> Dict[str, Set[str]]:
    """Every line shown in the diff for each file (added, removed and context), normalised."""
    from .anticheat import parse_unified_diff

    out: Dict[str, Set[str]] = {}
    for fd in parse_unified_diff(diff):
        lines = [t for _, t in fd.added] + [t for _, t in fd.removed] + fd.context
        out.setdefault(fd.path, set()).update(n for n in (_norm(x) for x in lines) if n)
    return out


SEVERITY_SYNONYMS = {"critical": "blocker", "major": "high", "moderate": "medium", "low": "nit", "minor": "nit"}
INFORMATIONAL = {"info", "informational", "none", "ok"}
INFORMATIONAL_REASON = "informational, not a finding"


def normalize(f: Dict[str, object], reviewer: str = "") -> Dict[str, object]:
    """Accept the near-misses reviewers write (`low`, `issue`, a line as a string) instead of dropping them."""
    g = dict(f)
    sev = str(g.get("severity", "")).strip().lower()
    g["severity"] = SEVERITY_SYNONYMS.get(sev, sev) if "severity" in g else g.get("severity")
    if "why" not in g:
        for alt in ("issue", "problem", "description"):
            if alt in g:
                g["why"] = g[alt]
                break
    if isinstance(g.get("line"), str) and str(g["line"]).strip().isdigit():
        g["line"] = int(str(g["line"]).strip())
    if "reviewer" not in g and reviewer:
        g["reviewer"] = reviewer
    return g


def problems(f: Dict[str, object], lines: Dict[str, Set[str]]) -> List[str]:
    """Why a finding would be dropped, after normalize; empty when it is kept."""
    if str(f.get("severity")) in INFORMATIONAL:
        return [INFORMATIONAL_REASON]
    errs = validate(f)
    if not errs and not quote_in_diff(f, lines):
        errs.append("quote not found in the diff")
    return errs


def check(items: List[object], diff: str, reviewer: str = "") -> Dict[str, object]:
    lines = diff_lines_by_file(diff)
    errors = []
    for i, f in enumerate(items):
        errs = problems(normalize(f, reviewer), lines) if isinstance(f, dict) else ["not an object"]
        if errs and errs != [INFORMATIONAL_REASON]:
            errors.append({"index": i, "errors": errs})
    return {"ok": not errors, "errors": errors}


def validate(f: Dict[str, object]) -> List[str]:
    errs = [f"missing {k}" for k in REQUIRED if k not in f]
    if f.get("severity") not in SEVERITIES:
        errs.append(f"bad severity {f.get('severity')!r}")
    line = f.get("line")
    if "line" in f and (isinstance(line, bool) or not isinstance(line, int) or line < 1):
        errs.append("line must be a positive integer")
    return errs


def quote_in_diff(f: Dict[str, object], lines: Dict[str, Set[str]]) -> bool:
    file_lines = lines.get(str(f.get("file")), set())
    quote_lines = [_norm(q) for q in str(f.get("quote", "")).splitlines() if _norm(q)]
    # a quote must carry real code, not just punctuation: at least 3 letters or digits
    if sum(len(re.sub(r"\W", "", q)) for q in quote_lines) < 3:
        return False
    return all(any(q in fl for fl in file_lines) for q in quote_lines)


def _rank(f: Dict[str, object]) -> Tuple[int, int, str, int]:
    sev = SEVERITIES.index(str(f["severity"]))
    cat = str(f.get("category") or "correctness")
    cat_rank = CATEGORY_ORDER.index(cat) if cat in CATEGORY_ORDER else len(CATEGORY_ORDER)
    return (sev, cat_rank, str(f["file"]), int(f["line"]))  # type: ignore[arg-type]


def merge(groups: List[List[Dict[str, object]]], diff: str,
          reviewers: Optional[List[str]] = None) -> Dict[str, List[Dict[str, object]]]:
    lines = diff_lines_by_file(diff)
    kept: Dict[Tuple[str, int], Dict[str, object]] = {}
    dropped: List[Dict[str, object]] = []
    for gi, group in enumerate(groups):
        reviewer = reviewers[gi] if reviewers and gi < len(reviewers) else ""
        for raw in group:
            if not isinstance(raw, dict):
                dropped.append({"finding": repr(raw)[:200], "dropped_because": "not an object"})
                continue
            f = normalize(raw, reviewer)
            errs = problems(f, lines)
            if errs:
                dropped.append({**f, "dropped_because": "; ".join(errs)})
                continue
            key = (str(f["file"]), int(f["line"]))  # type: ignore[arg-type]
            if key not in kept:
                kept[key] = {**f, "reviewers": [f["reviewer"]], "whys": [f["why"]]}
                continue
            cur = kept[key]
            cur["reviewers"] = sorted(set(cur["reviewers"]) | {f["reviewer"]})  # type: ignore[arg-type]
            cur["whys"] = list(cur["whys"]) + [f["why"]]  # type: ignore[arg-type]
            if SEVERITIES.index(str(f["severity"])) < SEVERITIES.index(str(cur["severity"])):
                cur["severity"] = f["severity"]
                cur["category"] = f.get("category", cur.get("category"))
    merged = sorted(kept.values(), key=_rank)
    return {
        "blockers": [f for f in merged if f["severity"] == "blocker"],
        "others": [f for f in merged if f["severity"] != "blocker"],
        "dropped": dropped,
    }
