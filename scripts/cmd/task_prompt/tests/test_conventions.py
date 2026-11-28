from __future__ import annotations

import ast
import importlib
import pathlib
import pkgutil

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
PY_FILES = sorted((ROOT / "task_prompt").glob("*.py"))


@pytest.mark.parametrize("path", PY_FILES, ids=[p.name for p in PY_FILES])
def test_future_annotations(path):
    text = path.read_text(encoding="utf-8")
    if not text.strip():
        pytest.skip("empty file")
    assert "from __future__ import annotations" in text


def test_import_all():
    import task_prompt

    mods = [
        m.name
        for m in pkgutil.walk_packages(task_prompt.__path__, "task_prompt.")
        if m.name != "task_prompt.__main__"
    ]
    assert mods
    for name in mods:
        importlib.import_module(name)


@pytest.mark.parametrize("path", PY_FILES, ids=[p.name for p in PY_FILES])
def test_no_match_statement(path):
    match_cls = getattr(ast, "Match", None)
    if match_cls is None:
        pytest.skip("no ast.Match on this Python")
    tree = ast.parse(path.read_text(encoding="utf-8"))
    assert not any(isinstance(n, match_cls) for n in ast.walk(tree))


def test_requirements():
    lines = []
    for ln in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines():
        ln = ln.strip()
        if ln and not ln.startswith("#"):
            lines.append(ln)
    assert lines == ["pytest>=7"]
