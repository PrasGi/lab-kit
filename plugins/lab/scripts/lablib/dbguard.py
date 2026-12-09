# plugins/lab/scripts/lablib/dbguard.py
"""Database writes through MCP: lab agents never write; the main session writes only
after `lab.py db allow-write` proved the target is a dev database and the user agreed.

The DB MCP server reads its connection from an env var, and that env can still point at
production. So a write grant needs proof: the connection's hosts are all dev hosts, or the
server lists a database that only the dev cluster has. Without proof the grant is refused.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import urlsplit

from .common import JSONDict, LabError

WRITE_VERB = re.compile(
    r"(?:^|[-_])(insert|update|delete|drop|create|rename|replace|bulk|write|import|truncate|alter|remove)(?:[-_]|$)",
    re.I,
)
AGGREGATE_WRITE_STAGES = ("$out", "$merge")


def grant_path(root: Path) -> Path:
    return root / ".lab" / "db-write.json"


def db_servers(cfg: JSONDict) -> List[str]:
    db = cfg.get("db") or {}
    return [str(s) for s in (db.get("mcp") or [])]  # type: ignore[union-attr]


def _is_db_server(server: str, cfg: JSONDict) -> bool:
    """`mongodb`, or a plugin-bundled server such as `plugin_somekit_mongodb`."""
    return any(server == s or server.endswith("_" + s) for s in db_servers(cfg))


def is_db_write(tool: str, tin: Mapping[str, object], cfg: JSONDict) -> bool:
    parts = tool.split("__")
    if len(parts) < 3 or parts[0] != "mcp" or not _is_db_server(parts[1], cfg):
        return False
    name = "__".join(parts[2:])
    if WRITE_VERB.search(name):
        return True
    if "aggregate" in name.lower():
        text = json.dumps(tin.get("pipeline", tin), default=str)
        return any(stage in text for stage in AGGREGATE_WRITE_STAGES)
    return False


def active_grant(root: Path, now: Optional[float] = None) -> Optional[JSONDict]:
    path = grant_path(root)
    if not path.exists():
        return None
    try:
        grant = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if float(grant.get("expires", 0)) <= (now if now is not None else time.time()):
        return None
    return grant


def uri_hosts(uri: str) -> List[str]:
    """Host names in a connection string, without user, password or port."""
    netloc = urlsplit(uri.strip()).netloc
    hosts = netloc.rsplit("@", 1)[-1]
    out = []
    for h in hosts.split(","):
        h = h.strip()
        if h.startswith("["):
            out.append(h[1:].split("]")[0])
        elif h:
            out.append(h.split(":")[0])
    return [h.lower() for h in out]


def check_target(cfg: JSONDict, databases: Sequence[str], environ: Mapping[str, str]) -> Tuple[bool, List[str]]:
    """Return (proven dev, evidence lines). A host outside dev_hosts disproves, whatever the marker says."""
    db = cfg.get("db") or {}
    evidence: List[str] = []
    dev_hosts = {str(h).lower() for h in (db.get("dev_hosts") or [])}  # type: ignore[union-attr]
    uri_env = db.get("uri_env")  # type: ignore[union-attr]
    uri = environ.get(str(uri_env)) if uri_env else None
    if uri:
        hosts = uri_hosts(uri)
        others = [h for h in hosts if h not in dev_hosts]
        if others:
            raise LabError(
                f"the connection in ${uri_env} points at {', '.join(others)}, which is not a dev host "
                f"({', '.join(sorted(dev_hosts)) or 'db.dev_hosts is empty'}). Switch the env to the dev "
                "database, restart the MCP server, and try again."
            )
        if hosts:
            evidence.append(f"${uri_env} hosts are dev: {', '.join(hosts)}")
            return True, evidence
    marker = db.get("dev_marker")  # type: ignore[union-attr]
    if marker and marker in databases:
        evidence.append(f"the server lists {marker}, which only the dev database has")
        return True, evidence
    return False, evidence


def allow_write(root: Path, cfg: JSONDict, databases: Sequence[str], minutes: float,
                environ: Optional[Mapping[str, str]] = None) -> JSONDict:
    proven, evidence = check_target(cfg, databases, environ if environ is not None else os.environ)
    if not proven:
        db = cfg.get("db") or {}
        raise LabError(
            "cannot prove the database is dev, so writes stay blocked. Set db.uri_env and db.dev_hosts, "
            f"or db.dev_marker (now: {db.get('dev_marker') or 'unset'}) and pass --databases with the "  # type: ignore[union-attr]
            "names a read-only list-databases call returned."
        )
    expires = time.time() + max(0.0, minutes) * 60
    grant: Dict[str, object] = {"expires": expires, "evidence": evidence}
    path = grant_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(grant, indent=2), encoding="utf-8")
    return {"granted": True, "until": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(expires)),
            "evidence": evidence,
            "next": "ask the user before the first write: name the target, the collections and the document count"}


def revoke(root: Path) -> JSONDict:
    path = grant_path(root)
    existed = path.exists()
    if existed:
        path.unlink()
    return {"revoked": existed}
