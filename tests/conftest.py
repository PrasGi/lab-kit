# tests/conftest.py
"""Fixtures: a throwaway git project with a small app and its tests."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Callable, Dict, Optional

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "plugins" / "lab" / "scripts"
sys.path.insert(0, str(SCRIPTS))

CART = '''def total(prices, discounts):
    t = sum(prices)
    for d in discounts:
        t -= d
    return t
'''
TEST_CART = '''from src.cart import total


def test_two_discounts():
    assert total([100, 50], [10, 5]) == 135


def test_customer_code():
    assert total([1999], []) == 1999
'''


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=str(root), check=True, capture_output=True, text=True).stdout


@pytest.fixture(autouse=True)
def lab_home(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path_factory.mktemp("labhome")
    monkeypatch.setenv("LAB_HOME", str(home))
    return home


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    (root / "src").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "src" / "__init__.py").write_text("")
    (root / "src" / "cart.py").write_text(CART)
    (root / "tests" / "test_cart.py").write_text(TEST_CART)
    git(root, "init", "-q")
    git(root, "config", "user.email", "t@example.invalid")
    git(root, "config", "user.name", "t")
    git(root, "add", ".")
    git(root, "commit", "-qm", "init")
    return root


@pytest.fixture
def lab_cli(project: Path) -> Callable[..., Dict[str, object]]:
    def run(*args: str, expect: Optional[int] = None) -> Dict[str, object]:
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "lab.py"), "--root", str(project), *args],
            capture_output=True, text=True, cwd=str(project),
        )
        if expect is not None:
            assert proc.returncode == expect, proc.stdout + proc.stderr
        data = json.loads(proc.stdout)
        data["_code"] = proc.returncode
        return data

    return run


@pytest.fixture
def locked_run(project: Path, lab_cli: Callable[..., Dict[str, object]]) -> Path:
    """A run in P3 with the tests locked."""
    lab_cli("run", "new", "--kind", "bug", "--title", "cart", expect=0)
    lab_cli("lock-tests", expect=0)
    lab_cli("run", "phase", "P3", expect=0)
    rid = (project / ".lab" / "current").read_text().strip()
    return project / ".lab" / "runs" / rid
