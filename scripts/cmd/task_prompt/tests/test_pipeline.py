from __future__ import annotations

import json
import os

import pytest

from task_prompt import config
from task_prompt import contract_adapter
from task_prompt import pipeline
from task_prompt import scope
from task_prompt.models import MissingItem, ToolError
from tests.helpers import parse_need_block

need_symlink = pytest.mark.skipif(
    not hasattr(os, "symlink"), reason="platform has no os.symlink"
)

KEYS = ["ok", "ready", "prompt", "facts_count", "missing", "lint", "drift", "cut"]
CODE = "def f(x):\n    return x\n"


def contract_text(files=("a.py",), **extra) -> str:
    data = {
        "architecture": {
            "modules": [
                {"name": "m", "files": list(files),
                 "provides": [{"name": "f", "signature": "f(x)"}]}
            ]
        }
    }
    data.update(extra)
    return json.dumps(data)


def keys(result):
    return [m["key"] for m in result["missing"]]


def blocking_keys(result):
    return [m["key"] for m in result["missing"] if m["blocking"]]


def assert_blocked_shape(result):
    assert list(result) == KEYS
    assert result["ok"] is True and result["ready"] is False
    assert result["prompt"] == "" and result["facts_count"] == 0
    assert result["drift"] == [] and result["cut"] == {}
    assert keys(result) == sorted(keys(result))


# ---- (1)(2) 错误 ----

def test_root_is_file(make_repo):
    repo = make_repo({"a.py": CODE})
    with pytest.raises(ToolError) as ei:
        pipeline.run(repo / "a.py", ["a.py"], "改 f")
    assert ei.value.code == "ROOT_INVALID"
    assert str(repo) not in ei.value.message


def test_root_missing(tmp_path):
    with pytest.raises(ToolError) as ei:
        pipeline.run(tmp_path / "nope", ["a.py"], "改 f")
    assert ei.value.code == "ROOT_INVALID"


def test_corrupt_contract_with_empty_need(make_repo):
    repo = make_repo({"a.py": CODE, "CONTRACT.json": "{not json"})
    with pytest.raises(ToolError) as ei:
        pipeline.run(repo, ["a.py"], "")
    assert ei.value.code == "CONTRACT_INVALID"


def test_corrupt_contract_before_files_invalid(make_repo):
    repo = make_repo({"a.py": CODE, "CONTRACT.json": "{not json"})
    with pytest.raises(ToolError) as ei:
        pipeline.run(repo, ["a.py", "  "], "改 f")
    assert ei.value.code == "CONTRACT_INVALID"


def test_files_invalid_passthrough(make_repo):
    repo = make_repo({"a.py": CODE})
    for bad in (["a.py", " "], ["a\0.py"], [3]):
        with pytest.raises(ToolError) as ei:
            pipeline.run(repo, bad, "改 f")
        assert ei.value.code == "FILES_INVALID"


# ---- (4) 范围/需求阻塞 ----

@pytest.mark.parametrize("text", ["", "   \n\t "])
def test_blank_need_blocks(make_repo, text):
    repo = make_repo({"a.py": CODE})
    r = pipeline.run(repo, ["a.py"], text)
    assert_blocked_shape(r)
    item = [m for m in r["missing"] if m["key"] == "change_text"]
    assert item == [{"key": "change_text", "reason": "没有改动需求", "blocking": True}]


def test_empty_files_blocks(make_repo):
    repo = make_repo({"a.py": CODE})
    r = pipeline.run(repo, [], "改 f")
    assert_blocked_shape(r)
    assert "files" in blocking_keys(r)


def test_dotdot_escape_blocks(make_repo):
    repo = make_repo({"a.py": CODE})
    (repo.parent / "x.py").write_text(CODE)
    r = pipeline.run(repo, ["../x.py"], "改 f")
    assert_blocked_shape(r)
    assert "files:escape:0" in blocking_keys(r)
    assert str(repo) not in json.dumps(r)


@need_symlink
def test_symlink_escape_blocks(make_repo):
    repo = make_repo({"a.py": CODE})
    out = repo.parent / "outside"
    out.mkdir()
    (out / "x.py").write_text(CODE)
    os.symlink(out, repo / "link_out")
    for pat in ("link_out/x.py", "link_out/../x.py", "link_out/*.py"):
        r = pipeline.run(repo, [pat], "改 f")
        assert_blocked_shape(r)
        assert "files:escape:0" in blocking_keys(r), pat


def test_expansion_empty_blocks(make_repo):
    repo = make_repo({"a.py": CODE})
    r = pipeline.run(repo, ["nothing/*.py"], "改 f")
    assert_blocked_shape(r)
    assert "files:empty" in blocking_keys(r)


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0,
                    reason="root can read any directory")
def test_unreadable_dir_blocks(make_repo):
    repo = make_repo({"locked/a.py": CODE})
    os.chmod(repo / "locked", 0)
    try:
        r = pipeline.run(repo, ["locked/*.py"], "改 f")
    finally:
        os.chmod(repo / "locked", 0o755)
    assert_blocked_shape(r)
    assert "files:unreadable:0" in blocking_keys(r)


def test_unreadable_dir_blocks_via_monkeypatch(make_repo, monkeypatch):
    # 不依赖 chmod/非 root：让 scope.list_dir 抛 OSError，root 下也会执行
    repo = make_repo({"sub/a.py": CODE})

    def boom(*args, **kwargs):
        raise OSError("cannot list")

    monkeypatch.setattr(scope, "list_dir", boom)
    r = pipeline.run(repo, ["sub/*.py"], "改 f")
    assert_blocked_shape(r)
    assert r["ready"] is False
    assert r["prompt"] == ""
    assert r["facts_count"] == 0
    item = [m for m in r["missing"] if m["key"] == "files:unreadable:0"]
    assert len(item) == 1 and item[0]["blocking"] is True


def test_blocked_missing_includes_notes_sorted_dedup(make_repo):
    repo = make_repo({"a.py": CODE})
    r = pipeline.run(repo, ["a.py", "new.py"], "")
    assert_blocked_shape(r)
    got = {m["key"]: m["blocking"] for m in r["missing"]}
    assert got == {"change_text": True, "file:new.py": False}
    assert len(keys(r)) == len(set(keys(r)))


# ---- lint ----

def test_lone_surrogate_in_blocked_paths(make_repo):
    repo = make_repo({"a.py": CODE})
    for files in ([], ["../x.py"]):
        r = pipeline.run(repo, files, "x\ud800y 应该")
        rules = [i["rule"] for i in r["lint"]]
        assert "lone_surrogate" in rules and "vague_word:应该" in rules
        assert all(i["where"].startswith("change_text:") for i in r["lint"])


def test_lint_same_on_all_blocked_paths(make_repo):
    repo = make_repo({"a.py": CODE, "b.py": "def (:\n"})
    text = "应该 改 f\n否则 报错"
    r1 = pipeline.run(repo, [], text)
    r2 = pipeline.run(repo, ["../zz.py"], text)
    assert r1["lint"] == r2["lint"] != []
    r3 = pipeline.run(repo, ["a.py"], "  ")
    assert r3["lint"] == []


def test_quote_excluded_from_lint(make_repo):
    repo = make_repo({"a.py": CODE})
    r = pipeline.run(repo, [], "> 应该 这样\n应该 那样")
    assert [i["where"] for i in r["lint"]] == ["change_text:2"]


def test_contract_identifier_aliases_in_lint(make_repo):
    repo = make_repo({
        "a.py": CODE,
        "CONTRACT.json": contract_text(identifier_aliases={"login": ["signin"]}),
    })
    r = pipeline.run(repo, [], "请改 signin")
    assert "alias:signin->login" in [i["rule"] for i in r["lint"]]


def test_config_aliases_merge(make_repo, monkeypatch):
    monkeypatch.setattr(config, "IDENTIFIER_ALIASES", {"login": ("a1", "a2")})
    repo = make_repo({
        "CONTRACT.json": contract_text(
            identifier_aliases={"login": ["a2", "a3"], "x": ["y"]}),
    })
    contract = contract_adapter.load_contract(repo)
    merged = pipeline._merge_aliases(contract)
    assert merged == {"login": ["a1", "a2", "a3"], "x": ["y"]}
    assert pipeline._merge_aliases(None) == {"login": ["a1", "a2"]}


# ---- (5) ast ----

@need_symlink
def test_ast_outside_root_blocks_with_index(make_repo, monkeypatch):
    repo = make_repo({"a.py": CODE, "b.py": CODE, "c.py": CODE})
    secret = repo.parent / "secret.py"
    secret.write_text(CODE)

    def hook(rel):
        if rel == "b.py":
            os.unlink(repo / "b.py")
            os.symlink(secret, repo / "b.py")

    monkeypatch.setattr(scope, "_after_check_hook", hook)
    r = pipeline.run(repo, ["c.py", "b.py", "a.py"], "改 f")
    assert_blocked_shape(r)
    # scope.files 升序 [a.py, b.py, c.py]，b.py 下标 1
    assert blocking_keys(r) == ["ast:escape:1"]


def test_non_python_and_syntax_error_are_non_blocking_hints(make_repo, monkeypatch):
    repo = make_repo({"a.py": CODE, "bad.py": "def (:\n", "n.txt": "hi"})
    seen = {}

    def fake_full(root, scope_result, scans, symbols, evidence, ast_missing,
                  change_text, aliases, max_asserts, max_chars):
        seen["ast_missing"] = ast_missing
        seen["change_text"] = change_text
        seen["symbols"] = [s.entity for s in symbols]
        seen["args"] = (max_asserts, max_chars)
        return {"sentinel": True}

    monkeypatch.setattr(pipeline, "_run_full", fake_full)
    text = "  改 f\ud800  "
    out = pipeline.run(repo, ["a.py", "bad.py", "n.txt", "missing.py"], text,
                       max_asserts=2, max_chars=500)
    assert out == {"sentinel": True}
    got = {m.key: m.blocking for m in seen["ast_missing"]}
    assert got == {"ast:bad.py": False, "ast:n.txt": False}
    assert seen["change_text"] == text  # 原样，不 strip
    assert seen["symbols"] == ["a.py::f"]
    assert seen["args"] == (2, 500)


def test_read_error_is_non_blocking_ast_hint(make_repo, monkeypatch):
    repo = make_repo({"a.py": CODE})
    real = scope.read_text_raw

    def boom(root, rel):
        if rel == "a.py":
            raise OSError("denied")
        return real(root, rel)

    monkeypatch.setattr(scope, "read_text_raw", boom)
    seen = {}

    def fake_full(root, scope_result, scans, symbols, evidence, ast_missing, *rest):
        seen["m"] = ast_missing
        return {}

    monkeypatch.setattr(pipeline, "_run_full", fake_full)
    pipeline.run(repo, ["a.py"], "改 f")
    assert [(m.key, m.blocking) for m in seen["m"]] == [("ast:a.py", False)]


# ---- (6) 模块补扫 ----

@need_symlink
def test_module_files_through_escaping_symlink_blocks(make_repo):
    repo = make_repo({
        "a.py": CODE,
        "CONTRACT.json": contract_text(files=["a.py", "link_dir/*.py"]),
    })
    out = repo.parent / "outside"
    out.mkdir()
    os.symlink(out, repo / "link_dir")
    r = pipeline.run(repo, ["a.py"], "改 f")
    assert_blocked_shape(r)
    # 下标是模块 files 里的模式下标（link_dir/*.py 是第 1 项）
    assert blocking_keys(r) == ["module_files:files:escape:1:m"]


@need_symlink
def test_module_file_swapped_in_rescan_blocks(make_repo, monkeypatch):
    repo = make_repo({
        "tools/a.py": CODE, "tools/b.py": CODE,
        "CONTRACT.json": contract_text(files=["tools/b.py", "tools/a.py"]),
    })
    secret = repo.parent / "secret.py"
    secret.write_text(CODE)

    def hook(rel):
        if rel == "tools/b.py":
            os.unlink(repo / "tools" / "b.py")
            os.symlink(secret, repo / "tools" / "b.py")

    monkeypatch.setattr(scope, "_after_check_hook", hook)
    r = pipeline.run(repo, ["tools/a.py"], "改 f")
    assert_blocked_shape(r)
    # 被选文件本身合法（没有 ast:escape）
    assert blocking_keys(r) == ["module_files:escape:m:1"]


def test_merge_missing_and_blocked_result():
    items = [MissingItem("b", "x", False), MissingItem("a", "y", False),
             MissingItem("b", "z", True), MissingItem("a", "w", False)]
    merged = pipeline._merge_missing(items[:2], items[2:])
    assert [(m.key, m.reason, m.blocking) for m in merged] == [
        ("a", "y", False), ("b", "z", True)]
    r = pipeline._blocked_result(items, "t", {})
    assert [m["key"] for m in r["missing"]] == ["a", "b"]
    assert list(r) == KEYS


def test_no_contract_no_module_items_in_blocked(make_repo):
    repo = make_repo({"a.py": CODE})
    r = pipeline.run(repo, ["a.py"], "")
    assert not [k for k in keys(r) if k.startswith("module")]


def test_deterministic_and_root_unchanged(make_repo):
    repo = make_repo({"a.py": CODE, "CONTRACT.json": contract_text()})

    def snap():
        return {str(p.relative_to(repo)): p.read_bytes()
                for p in sorted(repo.rglob("*")) if p.is_file()}

    before = snap()
    r1 = pipeline.run(repo, ["a.py"], "")
    r2 = pipeline.run(repo, ["a.py"], "")
    assert r1 == r2
    assert json.dumps(r1) == json.dumps(r2)
    assert snap() == before


# ---- 步骤 7–10：完整流程 ----

DOC_CODE = (
    "def f(x):\n"
    "    \"\"\"Return x.\n\n"
    "    >>> f(1)\n"
    "    1\n"
    "    \"\"\"\n"
    "    return x\n"
    "\n"
    "def g(y):\n"
    "    return y\n"
)


def contract_with(files, provides, **extra) -> str:
    provides = [dict({"kind": "函数"}, **p) for p in provides]
    data = {"architecture": {"modules": [
        {"name": "m", "files": list(files), "provides": provides}]}}
    data.update(extra)
    return json.dumps(data, ensure_ascii=False)


def full_shape(r):
    assert list(r) == KEYS
    assert r["ok"] is True
    assert keys(r) == sorted(keys(r))
    assert r["prompt"].endswith("## 通用经验\n")


def test_full_no_contract_only_ast(make_repo):
    repo = make_repo({"a.py": DOC_CODE})
    r = pipeline.run(repo, ["a.py"], "改 f 的实现")
    full_shape(r)
    assert r["facts_count"] > 0
    assert not [k for k in keys(r) if k.startswith("module")]
    assert r["ready"] is True
    assert r["prompt"].startswith("# 任务书")


def test_full_facts_count_formula(make_repo):
    from task_prompt import ast_adapter
    repo = make_repo({
        "a.py": DOC_CODE,
        "CONTRACT.json": contract_with(
            ["a.py"], [{"name": "f", "signature": "f(x)", "behavior": "返回 x"}],
            contract_notes=["f 返回字段: a"]),
    })
    scans = ast_adapter.scan_files(repo, ["a.py"])
    ev = contract_adapter.build_evidence(repo, contract_adapter.load_contract(repo),
                                         ["a.py"], scans)
    expect = len(scans["a.py"].facts) + len(ev.facts) + 1  # 一条有效裁决
    r = pipeline.run(repo, ["a.py"], "改 f 的实现")
    assert r["facts_count"] == expect


def test_full_unowned_file_is_non_blocking(make_repo):
    repo = make_repo({
        "a.py": DOC_CODE, "other.py": CODE,
        "CONTRACT.json": contract_with(["other.py"], [{"name": "f", "signature": "f(x)"}]),
    })
    r = pipeline.run(repo, ["a.py"], "改 f 的实现")
    full_shape(r)
    item = [m for m in r["missing"] if m["key"] == "module:a.py"]
    assert item and item[0]["blocking"] is False
    assert r["ready"] is True


def test_full_requirement_signature_wins_and_no_drift(make_repo):
    repo = make_repo({
        "a.py": DOC_CODE,
        "CONTRACT.json": contract_with(["a.py"], [{"name": "f", "signature": "f(x, z)"}]),
    })
    r = pipeline.run(repo, ["a.py"], "把 f 的签名改为 f(x, y=1)")
    full_shape(r)
    assert "以需求第" in r["prompt"]
    assert r["drift"] == []
    assert "after:a.py::f" not in keys(r)


def test_full_drift_signature_mismatch_for_unmentioned(make_repo):
    repo = make_repo({
        "a.py": DOC_CODE,
        "CONTRACT.json": contract_with(["a.py"], [{"name": "f", "signature": "f(x, z)"}]),
    })
    r = pipeline.run(repo, ["a.py"], "改 g 的实现")
    full_shape(r)
    assert [(d["entity"], d["kind"]) for d in r["drift"]] == [
        ("a.py::f", "signature_mismatch")]
    assert list(r["drift"][0]) == ["entity", "kind", "contract_text", "contract_src",
                                    "code_text", "code_src"]
    assert "a.py::f" in r["prompt"].split("## 约定与代码不一致")[1]


def test_full_symbol_only_with_equivalent_contract_is_unknown(make_repo):
    repo = make_repo({
        "a.py": DOC_CODE,
        "CONTRACT.json": contract_with(["a.py"], [{"name": "f", "signature": "f(x)"}]),
    })
    r = pipeline.run(repo, ["a.py"], "改 f 的实现")
    full_shape(r)
    assert "目标签名未知" in r["prompt"]
    got = [m for m in r["missing"] if m["key"] == "after:a.py::f"]
    assert got and got[0]["blocking"] is False
    assert r["ready"] is True


def test_full_same_name_across_files_not_mixed(make_repo):
    repo = make_repo({
        "a.py": "def login(u):\n    return u\n",
        "b.py": "def login(u, p):\n    return u\n",
    })
    r = pipeline.run(repo, ["a.py", "b.py"], "改 login 的实现")
    assert "ambiguous_mention:login" in keys(r)
    assert "### a.py::login" not in r["prompt"]
    assert "### b.py::login" not in r["prompt"]
    r = pipeline.run(repo, ["a.py", "b.py"], "改 a.py::login 的实现")
    assert "ambiguous_mention:login" not in keys(r)
    assert "### a.py::login" in r["prompt"]
    assert "### b.py::login" not in r["prompt"]


def test_full_same_name_in_one_file_not_mixed(make_repo):
    code = ("class A:\n    def login(self):\n        return 1\n\n"
            "class B:\n    def login(self):\n        return 2\n")
    repo = make_repo({"a.py": code})
    r = pipeline.run(repo, ["a.py"], "改 login 的实现")
    assert "ambiguous_mention:login" in keys(r)
    assert "### a.py::A.login" not in r["prompt"]
    r = pipeline.run(repo, ["a.py"], "改 A.login 的实现")
    assert "ambiguous_mention:login" not in keys(r)
    assert "### a.py::A.login" in r["prompt"]
    assert "### a.py::B.login" not in r["prompt"]


def test_full_aspects_only_for_mentioned(make_repo):
    repo = make_repo({"a.py": DOC_CODE})
    r = pipeline.run(repo, ["a.py"], "改 f 的实现")
    states = r["prompt"].split("## 三态")[1].split("\n## ")[0]
    assert "- a.py::f：输入=" in states
    assert "a.py::g" not in states


def test_full_lone_surrogate(make_repo):
    repo = make_repo({"a.py": DOC_CODE})
    text = "改 f 的实现\ud800结束"
    r = pipeline.run(repo, ["a.py"], text)
    assert "lone_surrogate" in [i["rule"] for i in r["lint"]]
    assert parse_need_block(r["prompt"]) == text
    assert "\ufffd" not in r["prompt"]


def test_full_lint_vague_and_otherwise_and_quote(make_repo):
    repo = make_repo({"a.py": DOC_CODE})
    text = "> 应该 引用\n改 f 的实现，应该 返回 x\n否则 报错"
    r = pipeline.run(repo, ["a.py"], text)
    where = [(i["rule"], i["where"]) for i in r["lint"]]
    assert ("vague_word:应该", "change_text:2") in where
    assert ("orphan_otherwise", "change_text:3") in where
    assert not [w for _, w in where if w == "change_text:1"]
    assert all(w.startswith("change_text:") for _, w in where)


def test_full_lint_change_text_part_equals_blocked_path(make_repo):
    repo = make_repo({"a.py": DOC_CODE})
    text = "应该 改 f\n否则 报错"
    full = pipeline.run(repo, ["a.py"], text)
    blocked = pipeline.run(repo, [], text)
    assert full["lint"] == blocked["lint"] != []


def test_full_contract_alias_in_lint(make_repo):
    repo = make_repo({
        "a.py": DOC_CODE,
        "CONTRACT.json": contract_with(["a.py"], [{"name": "f", "signature": "f(x)"}],
                                       identifier_aliases={"login": ["signin"]}),
    })
    r = pipeline.run(repo, ["a.py"], "改 f，signin 要保留")
    assert "alias:signin->login" in [i["rule"] for i in r["lint"]]


def test_full_template_lint_after_change_text(make_repo, monkeypatch):
    repo = make_repo({"a.py": DOC_CODE})
    base = pipeline.run(repo, ["a.py"], "应该 改 f 的实现")
    monkeypatch.setattr(config, "IDENTIFIER_ALIASES", {"canon": ("任务书",)})
    r = pipeline.run(repo, ["a.py"], "应该 改 f 的实现")
    wheres = [i["where"] for i in r["lint"]]
    assert any(w.startswith("template:") for w in wheres)
    first_tpl = next(n for n, w in enumerate(wheres) if w.startswith("template:"))
    assert all(w.startswith("change_text:") for w in wheres[:first_tpl])
    assert all(w.startswith("template:") for w in wheres[first_tpl:])
    assert [i for i in r["lint"] if i["where"].startswith("change_text:")] == base["lint"]


def test_full_required_overflow_blocks(make_repo):
    repo = make_repo({"a.py": DOC_CODE})
    r = pipeline.run(repo, ["a.py"], "改 f 的实现", max_chars=50)
    assert r["ready"] is False
    got = [m for m in r["missing"] if m["key"] == "required_overflow"]
    assert got == [{"key": "required_overflow",
                    "reason": "必写部分（目标、范围、验收条件、阻塞项、三态）超过 max_chars",
                    "blocking": True}]
    assert r["prompt"] != ""
    assert keys(r) == sorted(keys(r))


def test_full_hints_cut_but_core_fits_stays_ready(make_repo):
    files = {"f%d.py" % i: "def h%d(x):\n    return x\n" % i for i in range(6)}
    files["CONTRACT.json"] = contract_with(["zzz.py"], [{"name": "q", "signature": "q()"}])
    repo = make_repo(files)
    names = sorted(k for k in files if k.endswith(".py"))
    big = pipeline.run(repo, names, "改 h0 的实现", max_chars=100000)
    assert [k for k in keys(big) if k.startswith("module:")] != []
    assert big["cut"] == {}
    r = pipeline.run(repo, names, "改 h0 的实现", max_chars=len(big["prompt"]) - 1)
    assert r["ready"] is True
    assert "required_overflow" not in keys(r)
    assert r["cut"] != {}
    assert len(r["prompt"]) <= len(big["prompt"]) - 1


def test_full_conflict_blocks_and_supersede_clears(make_repo):
    code = "def f(x):\n    return {'a': 1}\n"
    cj = contract_with(["a.py"], [{"name": "f", "signature": "f(x)"}],
                       contract_notes=["f 返回字段: a, b"])
    repo = make_repo({"a.py": code, "CONTRACT.json": cj})
    r = pipeline.run(repo, ["a.py"], "改 f：返回增加字段 c")
    assert r["ready"] is False
    assert "conflict:0:a.py::f:returns" in blocking_keys(r)
    assert r["prompt"] != "" and "### a.py::f" in r["prompt"]
    r2 = pipeline.run(repo, ["a.py"], "改 f：返回增加字段 c；取代裁决[0]")
    assert not [k for k in keys(r2) if k.startswith("conflict:")]
    assert "已被需求取代" in r2["prompt"]


def test_full_partial_supersede_keeps_ruling(make_repo):
    code = ("def f(x):\n    return {'a': 1}\n\n"
            "def g(x):\n    return {'a': 1}\n")
    cj = contract_with(["a.py"], [{"name": "f", "signature": "f(x)"}],
                       contract_notes=["f 和 g 返回字段: a, b"])
    repo = make_repo({"a.py": code, "CONTRACT.json": cj})
    text = "改 f：返回增加字段 c；改 g：返回增加字段 d\n取代裁决[0] 对 f"
    r = pipeline.run(repo, ["a.py"], text)
    assert "对 a.py::f 已被需求取代，对其余符号仍有效" in r["prompt"]
    assert "conflict:0:a.py::g:returns" in blocking_keys(r)
    assert "conflict:0:a.py::f:returns" not in keys(r)


def test_full_deterministic_json_and_root_unchanged(make_repo):
    repo = make_repo({
        "a.py": DOC_CODE,
        "CONTRACT.json": contract_with(["a.py"], [{"name": "f", "signature": "f(x, z)"}]),
    })

    def snap():
        return {str(p.relative_to(repo)): p.read_bytes()
                for p in sorted(repo.rglob("*")) if p.is_file()}

    before = snap()
    r1 = pipeline.run(repo, ["a.py"], "改 g 的实现\ud800")
    r2 = pipeline.run(repo, ["a.py"], "改 g 的实现\ud800")
    assert r1 == r2
    assert json.dumps(r1) == json.dumps(r2)
    assert snap() == before


def test_full_non_python_file_hint_still_renders(make_repo):
    repo = make_repo({"a.py": DOC_CODE, "n.txt": "hello"})
    r = pipeline.run(repo, ["a.py", "n.txt"], "改 f 的实现")
    full_shape(r)
    got = [m for m in r["missing"] if m["key"] == "ast:n.txt"]
    assert got and got[0]["blocking"] is False
    assert r["ready"] is True


def test_full_missing_merge_blocking_wins():
    a = [MissingItem("k", "x", False)]
    b = [MissingItem("k", "y", True)]
    assert [(m.reason, m.blocking) for m in pipeline._merge_missing(a, b)] == [("y", True)]
    assert [(m.reason, m.blocking) for m in pipeline._merge_missing(b, a)] == [("y", True)]


# ---- 函数细节汇总不推高必写溢出阈值（直接检查结构化 missing 和 ready） ----

# 有括号的签名让 input 有证据，所以这个夹具只剩 output/exception/examples 三项
ASPECTS = ("output", "exception", "examples")
FUNC_SUMMARY = ("- 另有 3 条函数细节（输入、输出、异常、例子）资料没写，"
                "这是常态，明细只在结构化输出的 missing 字段，不用报告")


def _min_budget(repo, names, text):
    """不触发 required_overflow 的最小 max_chars（二分；溢出与否随预算单调）。"""
    lo, hi = 0, 100000
    assert "required_overflow" in keys(pipeline.run(repo, names, text, max_chars=lo))
    assert "required_overflow" not in keys(pipeline.run(repo, names, text, max_chars=hi))
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if "required_overflow" in keys(pipeline.run(repo, names, text, max_chars=mid)):
            lo = mid
        else:
            hi = mid
    return hi


@pytest.mark.parametrize("name", ["a.py", "a:b.py"])
def test_func_summary_keeps_ready_and_missing_at_original_required_length(make_repo, name):
    repo = make_repo({name: "def f(x):\n    return x\n"})
    text = "改 f 的实现"
    big = pipeline.run(repo, [name], text, max_chars=100000)
    detail_keys = ["%s::f:%s" % (name, a) for a in ASPECTS]
    assert [k for k in keys(big) if k.endswith(tuple(":" + a for a in ASPECTS))] == sorted(detail_keys)
    assert big["ready"] is True and blocking_keys(big) == []
    assert big["prompt"].count(FUNC_SUMMARY) == 1
    assert not any(("- " + k + "：") in big["prompt"] for k in detail_keys)

    t = _min_budget(repo, [name], text)
    at = pipeline.run(repo, [name], text, max_chars=t)
    # 汇总行还在；预算恰是“原必写内容”（不含汇总行）的长度
    assert at["prompt"].count(FUNC_SUMMARY) == 1
    # 这个夹具没有别的未说明项，去掉汇总行连同整个“未说明”节后，长度恰好等于预算
    section = "## 未说明\n" + FUNC_SUMMARY + "\n\n"
    assert section in at["prompt"]
    assert len(at["prompt"].replace(section, "")) == t
    # 结构化输出与大预算时一致：没有 required_overflow，ready 仍为 True
    assert "required_overflow" not in keys(at)
    assert at["missing"] == big["missing"]
    assert at["ready"] is True
    # 再少一个字符才是真溢出：多一条阻塞项、ready 变 False
    below = pipeline.run(repo, [name], text, max_chars=t - 1)
    assert blocking_keys(below) == ["required_overflow"]
    assert below["ready"] is False


# ---- 形似函数细节 key 的普通提示（ast:/file: 前缀）不被汇总 ----

def test_func_summary_ignores_ast_and_file_notes_with_detail_like_key(make_repo):
    repo = make_repo({"a.py": CODE})
    names = ["notes::f:input"]
    big = pipeline.run(repo, names, "改说明", max_chars=100000)
    assert keys(big) == ["ast:notes::f:input", "file:notes::f:input"]
    prompt = big["prompt"]
    assert "- ast:notes::f:input：不是 Python 文件，未做 ast 扫描。仅供参考\n" in prompt
    assert "- file:notes::f:input：文件不存在（可能是要新建的文件）。仅供参考\n" in prompt
    assert "函数细节" not in prompt
    assert big["cut"] == {} and big["ready"] is True

    # 紧预算：两条提示被裁掉，计入“未说明提示” 2；不会冒出汇总行
    two_lines = ("- ast:notes::f:input：不是 Python 文件，未做 ast 扫描。仅供参考\n"
                 "- file:notes::f:input：文件不存在（可能是要新建的文件）。仅供参考\n")
    tight = pipeline.run(repo, names, "改说明", max_chars=len(prompt) - len(two_lines))
    assert tight["cut"] == {"未说明提示": 2}
    assert "ast:notes::f:input" not in tight["prompt"]
    assert "file:notes::f:input" not in tight["prompt"]
    assert "函数细节" not in tight["prompt"]
    assert tight["ready"] is True
    assert len(tight["prompt"]) <= len(prompt) - len(two_lines)
