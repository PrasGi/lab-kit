# plugins/lab/scripts/lablib/prdcheck.py
"""Completeness check for a PRD and its slice map, run before Gate P.

The format is the lab-prd template: SC-xxx metrics, '## Non-goals', stories as
'### US-xxx ... [P0]' with an 'Independent test:' line, requirements as
'### FR-xxx' with Given/When/Then, '## Open questions' bullets carrying
'owner:' and 'blocking: yes|no', and slices.json mapping FRs to slices.
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional

FR_HEAD = re.compile(r"^#{2,4}\s+(FR-\d{3})\b.*$", re.M)
US_HEAD = re.compile(r"^#{2,4}\s+(US-\d{3})\b(.*)$", re.M)
ANY_HEAD = re.compile(r"^#{1,4}\s+", re.M)


def _section(text: str, title: str) -> Optional[str]:
    m = re.search(rf"^##\s+{re.escape(title)}\b.*$", text, re.M | re.I)
    if not m:
        return None
    nxt = re.search(r"^##\s+", text[m.end():], re.M)
    return text[m.end(): m.end() + nxt.start()] if nxt else text[m.end():]


def _blocks(text: str, head: "re.Pattern[str]") -> Dict[str, str]:
    """Each block runs to the next heading of the same or a higher level,
    so '#### Acceptance' under '### FR-001' stays inside FR-001."""
    out: Dict[str, str] = {}
    for m in head.finditer(text):
        level = len(m.group(0)) - len(m.group(0).lstrip("#"))
        rest = text[m.end():]
        nxt = re.search(rf"^#{{1,{level}}}\s+", rest, re.M)
        body = rest[: nxt.start()] if nxt else rest
        out[m.group(1)] = m.group(0) + body
    return out


def check(prd: str, slices: object = None) -> Dict[str, object]:
    problems: List[str] = []
    if isinstance(slices, dict):
        slices = slices.get("slices")
    if slices is not None and not (isinstance(slices, list) and all(isinstance(x, dict) for x in slices)):
        return {"ok": False, "problems": ["slices.json must be a list of objects (or {\"slices\": [...]})"], "requirements": []}
    if "[NEEDS CLARIFICATION" in prd:
        n = prd.count("[NEEDS CLARIFICATION")
        problems.append(f"{n} [NEEDS CLARIFICATION] marker(s) left")

    ng = _section(prd, "Non-goals")
    if ng is None or not re.search(r"^\s*[-*]\s+\S", ng, re.M):
        problems.append("no Non-goals listed")
    if not re.search(r"\bSC-\d{3}\b", prd):
        problems.append("no success metric (SC-xxx)")

    frs = _blocks(prd, FR_HEAD)
    if not frs:
        problems.append("no requirements (### FR-xxx)")
    for fid, body in frs.items():
        if not (re.search(r"\bGiven\b", body) and re.search(r"\bWhen\b", body) and re.search(r"\bThen\b", body)):
            problems.append(f"{fid} has no Given/When/Then")

    for sid, body in _blocks(prd, US_HEAD).items():
        if "[P0]" in body.splitlines()[0] and not re.search(r"^\s*[-*]?\s*Independent test:\s*\S", body, re.M | re.I):
            problems.append(f"{sid} is P0 but has no 'Independent test:'")

    oq = _section(prd, "Open questions") or ""
    for line in re.findall(r"^\s*[-*]\s+(.+)$", oq, re.M):
        low = line.lower()
        if "none" == low.strip(" .") :
            continue
        if re.search(r"blocking:\s*yes", low):
            problems.append(f"blocking open question: {line.strip()[:80]}")
        elif "owner:" not in low:
            problems.append(f"open question without owner: {line.strip()[:80]}")

    if slices is not None:
        problems.extend(check_slices(list(frs), slices))

    return {"ok": not problems, "problems": problems, "requirements": sorted(frs)}


def check_slices(fr_ids: List[str], slices: List[Dict[str, object]]) -> List[str]:
    problems: List[str] = []
    ids = [str(s.get("id")) for s in slices]
    if len(ids) != len(set(ids)):
        problems.append("duplicate slice ids")
    owner: Dict[str, List[str]] = {}
    for s in slices:
        for fr in s.get("requirements", []) or []:  # type: ignore[union-attr]
            owner.setdefault(str(fr), []).append(str(s.get("id")))
        for dep in s.get("depends_on", []) or []:  # type: ignore[union-attr]
            if str(dep) not in ids:
                problems.append(f"slice {s.get('id')} depends on unknown {dep}")
    for fr in fr_ids:
        n = len(owner.get(fr, []))
        if n == 0:
            problems.append(f"{fr} is in no slice")
        elif n > 1:
            problems.append(f"{fr} is in {n} slices: {', '.join(owner[fr])}")
    for fr in owner:
        if fr not in fr_ids:
            problems.append(f"slice references unknown {fr}")
    # cycle check
    graph = {str(s.get("id")): [str(d) for d in (s.get("depends_on") or [])] for s in slices}  # type: ignore[union-attr]
    state: Dict[str, int] = {}

    def visit(n: str) -> bool:
        if state.get(n) == 1:
            return True
        if state.get(n) == 2:
            return False
        state[n] = 1
        if any(visit(d) for d in graph.get(n, []) if d in graph):
            return True
        state[n] = 2
        return False

    if any(visit(n) for n in graph):
        problems.append("slice dependencies have a cycle")
    return problems
