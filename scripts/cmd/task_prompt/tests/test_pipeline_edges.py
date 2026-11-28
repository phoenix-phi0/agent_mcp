from __future__ import annotations

import json

import pytest

from task_prompt import config
from task_prompt import pipeline
from task_prompt.models import ToolError
from tests.test_pipeline import (CODE, blocking_keys, contract_text,
                                 contract_with, keys)


def _snap(repo):
    return {str(p.relative_to(repo)): p.read_bytes()
            for p in sorted(repo.rglob("*")) if p.is_file()}


def _ret_repo(make_repo, notes):
    return make_repo({
        "a.py": "def login(x):\n    return {'a': 1}\n",
        "CONTRACT.json": contract_with(
            ["a.py"], [{"name": "login", "signature": "login(x)"}],
            contract_notes=notes),
    })


def test_deterministic_bytes_and_snapshot_unchanged(make_repo):
    repo = _ret_repo(make_repo, ["login 返回字段: a, b"])
    before = _snap(repo)
    r1 = pipeline.run(repo, ["a.py"], "login 返回增加字段 c，中文")
    r2 = pipeline.run(repo, ["a.py"], "login 返回增加字段 c，中文")
    assert r1 == r2
    assert (json.dumps(r1, ensure_ascii=False).encode()
            == json.dumps(r2, ensure_ascii=False).encode())
    assert _snap(repo) == before


def test_conflict_prompt_nonempty_with_before_after_and_supersede(make_repo):
    repo = _ret_repo(make_repo, ["login 返回字段: a, b"])
    r = pipeline.run(repo, ["a.py"], "login 返回增加字段 c")
    bad = [m for m in r["missing"] if m["key"].startswith("conflict:")]
    assert bad and all(m["blocking"] for m in bad)
    assert r["ready"] is False and r["prompt"] != ""
    assert "变更前" in r["prompt"] and "变更后" in r["prompt"]
    r2 = pipeline.run(repo, ["a.py"], "login 返回增加字段 c\n取代裁决[0] login")
    assert not [k for k in keys(r2) if k.startswith("conflict:")]
    lines = [x for x in r2["prompt"].split("\n") if "已被需求取代" in x]
    assert lines and all(x.startswith("- ") for x in lines)


def test_returns_only_keeps_code_signature(make_repo):
    repo = make_repo({"a.py": "def login(x):\n    return {'a': 1}\n"})
    r = pipeline.run(repo, ["a.py"], "login 返回增加字段 c")
    assert "签名沿用当前代码签名" in r["prompt"]
    assert "需求在第 1 行明确了返回字段的变更" in r["prompt"]


def test_budget_core_fits_many_hints_stay_ready(make_repo):
    files = {"a.py": "def f(x):\n    return x\n"}
    for i in range(8):
        files["d%d.py" % i] = "def u%d(a, b):\n    return a\n" % i
    files["CONTRACT.json"] = contract_with(
        ["a.py"], [{"name": "f", "signature": "f(x)"}]
        + [{"name": "u%d" % i, "signature": "u%d(a)" % i} for i in range(8)])
    repo = make_repo(files)
    names = sorted(k for k in files if k.endswith(".py"))
    big = pipeline.run(repo, names, "改 f 的实现", max_chars=100000)
    r = pipeline.run(repo, names, "改 f 的实现", max_chars=len(big["prompt"]) - 200)
    assert r["ready"] is True and "required_overflow" not in keys(r)
    assert r["cut"] and all(isinstance(v, int) and v > 0 for v in r["cut"].values())


def test_budget_extremely_small_overflows(make_repo):
    repo = make_repo({"a.py": CODE, "b.py": "def g(a, b):\n    return a\n"})
    r = pipeline.run(repo, ["a.py", "b.py"], "改 f 的实现", max_chars=10)
    assert "required_overflow" in blocking_keys(r)
    assert r["ready"] is False and r["prompt"] != "" and r["cut"]


def test_template_lint_with_real_template_word(make_repo, monkeypatch):
    repo = make_repo({"a.py": CODE})
    monkeypatch.setattr(config, "IDENTIFIER_ALIASES", {"规范名": ("工作方式",)})
    r = pipeline.run(repo, ["a.py"], "改 f 的实现")
    assert any(i["where"].startswith("template:") and i["rule"].startswith("alias:")
               for i in r["lint"])


def test_contract_alias_real_run_rule_and_where(make_repo):
    repo = make_repo({
        "a.py": CODE,
        "CONTRACT.json": contract_text(identifier_aliases={"登录": ["登入"]}),
    })
    r = pipeline.run(repo, ["a.py"], "改 f，登入 流程")
    assert any(i["rule"].startswith("alias:") and i["where"].startswith("change_text:")
               for i in r["lint"])


def test_quote_fence_and_outside_fence_lint(make_repo):
    doc_code = 'def f(x):\n    """应该 返回 x"""\n    return x\n'
    repo = make_repo({"a.py": doc_code})
    assert pipeline.run(repo, ["a.py"], "改 f\n```quote\n应该 返回 x\n```\n")["lint"] == []
    assert pipeline.run(repo, ["a.py"], "改 f\n> 应该 返回 x\n")["lint"] == []
    got = pipeline.run(repo, ["a.py"], "改 f\n应该 返回 x\n")["lint"]
    assert [i["where"] for i in got] == ["change_text:2"]


def test_change_text_lint_same_on_three_paths(make_repo):
    repo = make_repo({"a.py": CODE})
    text = "改 f 应该 好\n> 应该 引用\n否则 报错"
    scope_blocked = pipeline.run(repo, [], text)["lint"]
    full = [i for i in pipeline.run(repo, ["a.py"], text)["lint"]
            if i["where"].startswith("change_text:")]
    other_blocked = pipeline.run(repo, ["a.py", "../x.py"], text)["lint"]
    assert scope_blocked == full == other_blocked != []
    assert pipeline.run(repo, ["a.py"], "   ")["lint"] == []


def test_error_priority(make_repo):
    bad = make_repo({"a.py": CODE, "CONTRACT.json": "{not json"})
    with pytest.raises(ToolError) as e1:
        pipeline.run(bad, ["a.py"], "")
    assert e1.value.code == "CONTRACT_INVALID"
    with pytest.raises(ToolError) as e2:
        pipeline.run(bad, ["a.py", "  "], "改 f")
    assert e2.value.code == "CONTRACT_INVALID"
    good = make_repo({"a.py": CODE, "CONTRACT.json": contract_text()})
    with pytest.raises(ToolError) as e3:
        pipeline.run(good, ["a.py", "  "], "改 f")
    assert e3.value.code == "FILES_INVALID"
    with pytest.raises(ToolError) as e4:
        pipeline.run(good / "a.py", ["a.py"], "改 f")
    assert e4.value.code == "ROOT_INVALID"


def test_syntax_error_file_non_blocking(make_repo):
    repo = make_repo({"a.py": CODE, "bad.py": "def (:\n"})
    r = pipeline.run(repo, ["a.py", "bad.py"], "改 f 的实现")
    got = [m for m in r["missing"] if m["key"] == "ast:bad.py"]
    assert got and got[0]["blocking"] is False
    assert r["ready"] is True
