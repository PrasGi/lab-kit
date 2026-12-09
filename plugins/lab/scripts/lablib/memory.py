# plugins/lab/scripts/lablib/memory.py
"""Project memory: raw incidents in, a small set of checked lessons out.

Two layers. Incidents (.lab/memory/incidents/YYYY-MM.jsonl) are local, append
only and never loaded into a brief, so their volume costs nothing. Lessons
(.claude/lab/memory/lessons.json) are curated, committed and loaded by scope,
a few per brief, each only after its code citations still check out.

Agents never write here: bug-scribe and curator write proposals to their
results folder, and the orchestrator applies them with `lab.py memory`.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import List, Optional, Tuple

from .common import (
    SHARED_DIR,
    JSONDict,
    LabError,
    ensure_lab_dir,
    matches_any,
    rel_to_root,
)

INCIDENT_FIELDS = ("area", "symptom", "cause", "fix")
INCIDENT_KINDS = {"bug", "found", "correction", "ux"}
STATUSES = ("probation", "active")
LOCK_STALE_SECONDS = 3600
REDACTED = "[redacted]"


# ---------------------------------------------------------------- paths and io

def memory_dir(root: Path) -> Path:
    path = ensure_lab_dir(root) / "memory"
    (path / "incidents").mkdir(parents=True, exist_ok=True)
    return path


def store_dir(root: Path) -> Path:
    return root / SHARED_DIR / "memory"


def _today() -> str:
    return time.strftime("%Y-%m-%d")


def _read_json(path: Path, default: JSONDict) -> JSONDict:
    if not path.exists():
        return json.loads(json.dumps(default))
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise LabError(f"{path.name} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise LabError(f"{path.name} must hold a JSON object")
    return data


def _write_json(path: Path, data: JSONDict) -> None:
    """Atomic write, so a crash never leaves half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def load_lessons(root: Path) -> List[JSONDict]:
    return list(_read_json(store_dir(root) / "lessons.json", {"lessons": []}).get("lessons", []))  # type: ignore[arg-type]


def _save_lessons(root: Path, lessons: List[JSONDict]) -> None:
    _write_json(store_dir(root) / "lessons.json", {"version": 1, "lessons": lessons})


def _load_usage(root: Path) -> JSONDict:
    return _read_json(memory_dir(root) / "usage.json", {})


# ---------------------------------------------------------------- incidents

def redact(text: str) -> str:
    from .guards import SECRET_PATTERNS

    for pat in SECRET_PATTERNS:
        text = pat.sub(REDACTED, text)
    return text


def _incident_files(root: Path) -> List[Path]:
    return sorted((memory_dir(root) / "incidents").glob("*.jsonl"))


def load_incidents(root: Path) -> List[JSONDict]:
    items: List[JSONDict] = []
    for path in _incident_files(root):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    items.append(json.loads(line))
                except ValueError:
                    continue  # a torn line never blocks the rest
    return items


def _clean_incident(raw: object) -> Tuple[Optional[JSONDict], str]:
    if not isinstance(raw, dict):
        return None, "not an object"
    missing = [k for k in INCIDENT_FIELDS if not str(raw.get(k) or "").strip()]
    if missing:
        return None, "missing " + ", ".join(missing)
    kind = str(raw.get("kind") or "bug")
    if kind not in INCIDENT_KINDS:
        return None, f"kind must be one of {sorted(INCIDENT_KINDS)}"
    item: JSONDict = {k: redact(str(raw[k]).strip()) for k in INCIDENT_FIELDS}
    item["kind"] = kind
    item["caught_by"] = redact(str(raw.get("caught_by") or ""))
    item["severity"] = str(raw.get("severity") or "medium")
    files = raw.get("files") or []
    item["files"] = [str(f) for f in files] if isinstance(files, list) else []
    return item, ""


def ingest(root: Path, raw_items: List[object], run_id: Optional[str]) -> JSONDict:
    """Append valid incidents to this month's file; return their ids and what was refused."""
    existing = len(load_incidents(root))
    added: List[str] = []
    refused: List[JSONDict] = []
    path = memory_dir(root) / "incidents" / f"{time.strftime('%Y-%m')}.jsonl"
    with path.open("a", encoding="utf-8") as fh:
        for raw in raw_items:
            item, why = _clean_incident(raw)
            if item is None:
                refused.append({"incident": raw, "refused_because": why})
                continue
            existing += 1
            iid = f"I-{existing:03d}"
            item.update({"id": iid, "ts": time.time(), "run": run_id or "", "processed": False})
            fh.write(json.dumps(item, ensure_ascii=False) + "\n")
            added.append(iid)
    return {"added": added, "refused": refused}


def _mark_processed(root: Path, ids: List[str]) -> int:
    wanted = set(ids)
    done = 0
    for path in _incident_files(root):
        lines = path.read_text(encoding="utf-8").splitlines()
        changed = False
        for i, line in enumerate(lines):
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if item.get("id") in wanted and not item.get("processed"):
                item["processed"] = True
                lines[i] = json.dumps(item, ensure_ascii=False)
                changed = True
                done += 1
        if changed:
            tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
            tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
            os.replace(tmp, path)
    return done


def pending(root: Path, cfg: JSONDict) -> JSONDict:
    mcfg = cfg["memory"]  # type: ignore[index]
    open_items = [i for i in load_incidents(root) if not i.get("processed")]
    batch = open_items[: int(mcfg["curate_batch"])]  # type: ignore[index]
    return {"unprocessed": len(open_items), "due": len(open_items) >= int(mcfg["curate_every"]),  # type: ignore[index]
            "batch": batch}


# ---------------------------------------------------------------- citations

def check_cite(root: Path, cite: str) -> Optional[str]:
    """None when the citation still holds, else the reason it does not.

    A citation is `path` or `path#symbol`; the symbol must appear in the file
    as a whole word. No LLM, so it is cheap and cannot be argued with.
    """
    path_part, _, symbol = cite.partition("#")
    rel = rel_to_root(path_part, root)
    if not path_part or rel is None:
        return f"{cite}: outside the project"
    target = root / path_part
    if not target.is_file():
        return f"{cite}: file not found"
    if symbol:
        try:
            text = target.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return f"{cite}: unreadable ({exc.strerror})"
        if not re.search(rf"(?<![\w$]){re.escape(symbol)}(?![\w$])", text):
            return f"{cite}: symbol not found"
    return None


def _cite_problems(root: Path, lesson: JSONDict) -> List[str]:
    cites = lesson.get("cites") or []
    return [p for p in (check_cite(root, str(c)) for c in cites) if p]  # type: ignore[union-attr]


# ---------------------------------------------------------------- briefs

def brief(root: Path, cfg: JSONDict, files: List[str]) -> JSONDict:
    """Lessons for a brief: active, in scope for the task's files, citations valid."""
    limit = int(cfg["memory"]["per_brief"])  # type: ignore[index]
    usage = _load_usage(root)
    picked: List[JSONDict] = []
    hidden: List[JSONDict] = []
    for lesson in load_lessons(root):
        if lesson.get("status") != "active":
            continue
        scope = [str(s) for s in lesson.get("scope", [])]  # type: ignore[union-attr]
        in_scope = "**" in scope or any(matches_any(f, scope) for f in files)
        if not in_scope:
            continue
        problems = _cite_problems(root, lesson)
        if problems:
            hidden.append({"id": lesson.get("id"), "reason": "; ".join(problems)})
            continue
        picked.append(lesson)
    picked.sort(key=lambda les: (-len(les.get("evidence", [])), str(les.get("id"))))  # type: ignore[arg-type]
    picked = picked[:limit]
    today = _today()
    for lesson in picked:
        u = usage.setdefault(str(lesson["id"]), {"hits": 0})  # type: ignore[union-attr]
        u["hits"] = int(u.get("hits", 0)) + 1  # type: ignore[union-attr]
        u["last_used"] = today  # type: ignore[index]
        u["last_valid"] = today  # type: ignore[index]
    if picked:
        _write_json(memory_dir(root) / "usage.json", usage)
    text = "\n".join(f"- {les['id']}: {les['rule']}" for les in picked)
    return {"lessons": [{"id": les["id"], "rule": les["rule"]} for les in picked], "hidden": hidden, "text": text}


# ---------------------------------------------------------------- curation

class _Lock:
    """One curator at a time; a lock older than an hour is treated as abandoned."""

    def __init__(self, root: Path) -> None:
        self.path = memory_dir(root) / "curate.lock"

    def __enter__(self) -> _Lock:
        try:
            fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            if time.time() - self.path.stat().st_mtime < LOCK_STALE_SECONDS:
                raise LabError("another memory apply is running (.lab/memory/curate.lock)") from None
            self.path.unlink()
            fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        return self

    def __exit__(self, *exc: object) -> None:
        self.path.unlink(missing_ok=True)


def _next_id(lessons: List[JSONDict], archived: List[JSONDict]) -> str:
    nums = [int(m.group(1)) for les in lessons + archived
            for m in [re.match(r"L-(\d+)$", str(les.get("id", "")))] if m]
    return f"L-{(max(nums) if nums else 0) + 1:03d}"


def _new_lesson(root: Path, spec: object, lessons: List[JSONDict], archived: List[JSONDict]) -> Tuple[Optional[JSONDict], str]:
    if not isinstance(spec, dict):
        return None, "lesson must be an object"
    rule = str(spec.get("rule") or "").strip()
    scope = spec.get("scope")
    cites = spec.get("cites")
    if not rule:
        return None, "missing rule"
    if not isinstance(scope, list) or not scope:
        return None, "scope must be a non-empty list of globs"
    if not isinstance(cites, list) or not cites:
        return None, "cites must name at least one file (path or path#symbol)"
    lesson: JSONDict = {
        "id": _next_id(lessons, archived),
        "rule": redact(rule),
        "scope": [str(s) for s in scope],
        "cites": [str(c) for c in cites],
        "evidence": [str(e) for e in spec.get("evidence", []) or []],  # type: ignore[union-attr]
        "status": "probation",
        "supersedes": [str(s) for s in spec.get("supersedes", []) or []],  # type: ignore[union-attr]
        "created": _today(),
        "last_valid": _today(),
    }
    problems = _cite_problems(root, lesson)
    if problems:
        return None, "; ".join(problems)
    return lesson, ""


def _retire(lessons: List[JSONDict], archived: List[JSONDict], lid: str, reason: str) -> bool:
    for i, les in enumerate(lessons):
        if les.get("id") == lid:
            gone = lessons.pop(i)
            gone.update({"retired": _today(), "reason": reason})
            archived.append(gone)
            return True
    return False


def _stale(lesson: JSONDict, usage: JSONDict, days: int) -> bool:
    u = usage.get(str(lesson.get("id")), {}) or {}
    last = str(u.get("last_used") or lesson.get("last_valid") or lesson.get("created") or "")  # type: ignore[union-attr]
    try:
        age = time.time() - time.mktime(time.strptime(last, "%Y-%m-%d"))
    except ValueError:
        return False
    return age > days * 86400


def apply(root: Path, cfg: JSONDict, payload: JSONDict) -> JSONDict:
    """Apply a curator's proposals item by item; never rewrite the whole store.

    payload: {"ops": [...], "processed": ["I-001", ...]}. Ops:
      {"op": "add", "lesson": {rule, scope, cites, evidence, supersedes}}
      {"op": "update", "id": "L-001", "fields": {rule|scope|cites}, "evidence_add": [...]}
      {"op": "promote", "id": "L-001"}
      {"op": "retire", "id": "L-001", "reason": "..."}
    A probation lesson with two or more incidents becomes active; one unused
    for `retire_after_days` is archived.
    """
    ops = payload.get("ops", [])
    if not isinstance(ops, list):
        raise LabError("ops must be a list")
    days = int(cfg["memory"]["retire_after_days"])  # type: ignore[index]
    changes: List[JSONDict] = []
    rejected: List[JSONDict] = []
    with _Lock(root):
        lessons = load_lessons(root)
        archive_path = store_dir(root) / "archive.json"
        archived = list(_read_json(archive_path, {"lessons": []}).get("lessons", []))  # type: ignore[arg-type]
        by_id = {str(les.get("id")): les for les in lessons}
        for op in ops:
            kind = op.get("op") if isinstance(op, dict) else None
            lid = str(op.get("id", "")) if isinstance(op, dict) else ""
            if kind == "add":
                lesson, why = _new_lesson(root, op.get("lesson"), lessons, archived)
                if lesson is None:
                    rejected.append({"op": op, "rejected_because": why})
                    continue
                lessons.append(lesson)
                by_id[str(lesson["id"])] = lesson
                changes.append({"op": "add", "id": lesson["id"], "rule": lesson["rule"]})
                for old in lesson["supersedes"]:  # type: ignore[union-attr]
                    if _retire(lessons, archived, str(old), f"superseded by {lesson['id']}"):
                        by_id.pop(str(old), None)
                        changes.append({"op": "retire", "id": old, "reason": f"superseded by {lesson['id']}"})
            elif kind in ("update", "promote", "retire") and lid not in by_id:
                rejected.append({"op": op, "rejected_because": f"unknown lesson {lid or '(no id)'}"})
            elif kind == "update":
                les = by_id[lid]
                fields = op.get("fields") or {}
                trial = {**les, **{k: v for k, v in fields.items() if k in ("rule", "scope", "cites")}}
                problems = _cite_problems(root, trial)
                if problems:
                    rejected.append({"op": op, "rejected_because": "; ".join(problems)})
                    continue
                les.update({k: trial[k] for k in ("rule", "scope", "cites")})
                les["rule"] = redact(str(les["rule"]))
                les["evidence"] = sorted(set(les.get("evidence", [])) | {str(e) for e in op.get("evidence_add", [])})  # type: ignore[arg-type]
                les["last_valid"] = _today()
                changes.append({"op": "update", "id": lid, "rule": les["rule"]})
            elif kind == "promote":
                by_id[lid]["status"] = "active"
                changes.append({"op": "promote", "id": lid})
            elif kind == "retire":
                reason = str(op.get("reason") or "retired by curator")
                _retire(lessons, archived, lid, reason)
                by_id.pop(lid, None)
                changes.append({"op": "retire", "id": lid, "reason": reason})
            else:
                rejected.append({"op": op, "rejected_because": f"unknown op {kind!r}"})
        for les in lessons:
            if les.get("status") == "probation" and len(les.get("evidence", [])) >= 2:  # type: ignore[arg-type]
                les["status"] = "active"
                changes.append({"op": "promote", "id": les["id"], "reason": "seen in 2+ incidents"})
        usage = _load_usage(root)
        for les in [x for x in lessons if _stale(x, usage, days)]:
            _retire(lessons, archived, str(les["id"]), f"unused for {days} days")
            changes.append({"op": "retire", "id": les["id"], "reason": f"unused for {days} days"})
        _save_lessons(root, lessons)
        if archived:
            _write_json(archive_path, {"version": 1, "lessons": archived})
        processed = [str(i) for i in payload.get("processed", []) or []]  # type: ignore[union-attr]
        marked = _mark_processed(root, processed)
    return {"changes": changes, "rejected": rejected, "processed": marked}


def status(root: Path) -> JSONDict:
    lessons = load_lessons(root)
    incidents = load_incidents(root)
    return {
        "lessons": {s: sum(1 for les in lessons if les.get("status") == s) for s in STATUSES},
        "incidents": len(incidents),
        "unprocessed": sum(1 for i in incidents if not i.get("processed")),
        "store": str(store_dir(root)),
    }


def read_items(path: Path) -> List[object]:
    """Incidents file: a JSON list, or {"incidents": [...]}."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        data = data.get("incidents", [])
    if not isinstance(data, list):
        raise LabError("incidents file must hold a list or {\"incidents\": [...]}")
    return data


def read_payload(path: Path) -> JSONDict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, list):
        data = {"ops": data}
    if not isinstance(data, dict):
        raise LabError("ops file must hold {\"ops\": [...], \"processed\": [...]}")
    return data


__all__ = ["apply", "brief", "check_cite", "ingest", "pending", "read_items", "read_payload", "status"]
