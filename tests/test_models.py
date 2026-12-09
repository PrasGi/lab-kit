# tests/test_models.py
"""Model policy: Claude agents on the opus/sonnet aliases, GPT on the newest sol model."""
from __future__ import annotations

import json
import re
from pathlib import Path

from conftest import SCRIPTS

from lablib.crossreview import resolve_model

AGENTS = SCRIPTS.parent / "agents"
SIMPLE = {"explorer", "baseline-tests", "ds-scanner", "test-runner", "bug-scribe", "ux-scanner"}


def cache(tmp_path: Path, slugs: object) -> Path:
    path = tmp_path / "models_cache.json"
    path.write_text(json.dumps(slugs), encoding="utf-8")
    return path


def test_agents_use_opus_or_sonnet_aliases_only() -> None:
    models = {}
    for f in AGENTS.glob("*.md"):
        m = re.search(r"^model:\s*(\S+)", f.read_text(encoding="utf-8"), re.M)
        assert m, f"{f.name} has no model"
        models[f.stem] = m.group(1)
    assert {k for k, v in models.items() if v == "sonnet"} == SIMPLE
    assert all(v == "opus" for k, v in models.items() if k not in SIMPLE)


def test_latest_sol_picks_the_highest_version(tmp_path: Path) -> None:
    path = cache(tmp_path, [{"slug": "gpt-6.1-sol"}, {"slug": "gpt-6.10-sol"}, {"slug": "gpt-6.2-sol"},
                            {"slug": "gpt-7-astra"}, {"slug": "gpt-reserve"}])
    assert resolve_model("latest-sol", path)[0] == "gpt-6.10-sol"


def test_latest_sol_reads_a_models_mapping(tmp_path: Path) -> None:
    path = cache(tmp_path, {"models": [{"id": "gpt-6-sol"}, {"id": "gpt-6.2-sol"}]})
    assert resolve_model("latest-sol", path)[0] == "gpt-6.2-sol"


def test_pinned_model_is_passed_as_is(tmp_path: Path) -> None:
    assert resolve_model("gpt-6.1-sol", tmp_path / "none.json") == ("gpt-6.1-sol", "pinned in lab.config.yaml")


def test_missing_or_unmatched_list_falls_back_to_codex_default(tmp_path: Path) -> None:
    assert resolve_model("latest-sol", tmp_path / "missing.json")[0] is None
    assert resolve_model("latest-sol", cache(tmp_path, [{"slug": "gpt-6-astra"}]))[0] is None
    assert resolve_model(None)[0] is None


def test_default_config_asks_for_latest_sol() -> None:
    from lablib.common import DEFAULT_CONFIG

    assert DEFAULT_CONFIG["cross_review"]["model"] == "latest-sol"  # type: ignore[index]
