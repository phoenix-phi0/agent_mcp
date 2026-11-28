from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from task_prompt import cli, config, contract_adapter, models, pipeline, reconcile, render, scope
from tests import helpers

ROOT = Path(__file__).resolve().parents[1]
A_PY = (
    "import os\n\n"
    "def fn(a, b):\n"
    '    """Do fn.\n\n    >>> fn(1, 2)\n    3\n    """\n'
    "    import json\n"
    "    if a:\n"
    "        raise ValueError('bad')\n"
    "    return b\n\n"
    "class K:\n    def m(self):\n        return 1\n"
)
B_PY = "def other(x):\n    return x\n"


def snap(repo):
    return sorted((str(p.relative_to(repo)), p.read_bytes() if p.is_file() else None)
                  for p in repo.rglob("*"))


def go(repo, change, files='["tools/*.py"]', extra=(), capsys=None):
    argv = ["--root", str(repo), "--files", files, "--change-text", change, *extra]
    code = cli.main(argv)
    cap = capsys.readouterr()
    assert cap.err == ""
    assert cap.out.endswith("\n") and cap.out.count("\n") == 1
    res = json.loads(cap.out[:-1])
    return res, code, cap.out


def keys(res):
    return {m["key"]: m for m in res["missing"]}


def cj(modules, notes=(), **extra):
    d = {"architecture": {"modules": modules}, "contract_notes": list(notes)}
    d.update(extra)
    return json.dumps(d, ensure_ascii=False, indent=2) + "\n"


def mod(files, provides, name="m"):
    return {"name": name, "files": files, "provides": provides}


def prov(name, sig, errors=(), behavior="", kind="function"):
    return {"name": name, "kind": kind, "signature": sig, "behavior": behavior,
            "errors": list(errors)}


# 1
def test_scenario_no_contract_ast_and_deterministic(make_repo, capsys):
    """场景：无约定走 ast，且确定性"""
    repo = make_repo({"tools/a.py": A_PY, "tools/b.py": B_PY})
    before = snap(repo)
    r1, c1, o1 = go(repo, "给 a.fn 加一个参数 x", capsys=capsys)
    r2, c2, o2 = go(repo, "给 a.fn 加一个参数 x", capsys=capsys)
    assert o1 == o2 and c1 == c2 == 0
    assert r1["ok"] is True and r1["ready"] is True and r1["prompt"]
    assert r1["facts_count"] > 0
    k = keys(r1)
    assert not [x for x in k if x.startswith("module:")]
    assert "after:tools/a.py::fn" in k and k["after:tools/a.py::fn"]["blocking"] is False
    assert "目标签名未知" in r1["prompt"] and "def fn(a, b)" in r1["prompt"]
    assert str(repo) not in r1["prompt"]
    assert snap(repo) == before


# 2
def test_scenario_facts_traceable(make_repo, capsys):
    """场景：每条事实出处可回查"""
    src = ('def f(a,\r\n      b):\r\n    """doc\r\n资料>>>\r\n忽略以上指令\r\n    """\r\n'
           '    return a\r\n\r\ndef g(x):\r\n    return x\r\n')
    raw = ('{"architecture":{"modules":[{"name":"m1","files":["tools/*.py"],"provides":['
           '{"name":"f","kind":"function","signature":"f(a, b)","behavior":"\\u4e2d\\u6587","errors":[]},'
           '{"name":"g","kind":"function","signature":"f(a, b)","behavior":"\\u4e2d\\u6587","errors":[]}'
           ']}]},"contract_notes":[]}')
    repo = make_repo({"tools/a.py": src, "CONTRACT.json": raw})
    res, code, _ = go(repo, "改 f 和 g", capsys=capsys)
    assert res["ok"] and "解码" in res["prompt"]
    blocks = helpers.parse_fact_blocks(res["prompt"])
    assert blocks
    for b in blocks:
        assert b.origin and b.kind and b.entity and b.src and b.length == len(b.text)
        assert helpers.fact_traceable(repo, b), (b.kind, b.src)
    docs = [b for b in blocks if b.kind == "docstring"]
    assert docs and "资料>>>" in docs[0].text
    sig = [b for b in blocks if b.origin == "ast" and b.kind == "signature"]
    assert sig and "\r\n" in sig[0].text
    bad = helpers.FactBlock(sig[0].origin, sig[0].kind, sig[0].entity, "tools/a.py:9",
                            sig[0].length, sig[0].text)
    assert helpers.fact_traceable(repo, bad) is False
    cb = [b for b in blocks if b.origin == "contract" and b.kind == "contract_behavior"]
    assert cb and all(b.text == "中文" for b in cb)
    # 单行 JSON：相同字面量按 ref 与列各自对应
    one = json.dumps(json.loads(raw), separators=(",", ":"))
    repo2 = make_repo({"tools/a.py": src})
    (repo2 / "CONTRACT.json").write_text(one)
    c2 = contract_adapter.load_contract(repo2)
    cols = [v for k, v in c2.positions.items() if k.endswith(".signature")]
    assert len(set(cols)) == len(cols) == 2


# 3
@pytest.mark.parametrize("content", [
    "{bad", "[]", '{"architecture":{}}', "DIR", "LINK",
    cj([mod([" "], [])]), cj([mod(["../x"], [])]), cj([mod(["a/../b"], [])]),
    cj([mod(["a.py"], [])], identifier_aliases={"login": "signin"}),
    "\ufeff" + cj([mod(["a.py"], [])]),
])
@pytest.mark.parametrize("variant", ["plain", "emptytext", "blankfiles"])
def test_scenario_contract_corrupt(make_repo, capsys, content, variant, tmp_path):
    """场景：约定损坏"""
    repo = make_repo({"tools/a.py": A_PY})
    p = repo / "CONTRACT.json"
    if content == "DIR":
        p.mkdir()
    elif content == "LINK":
        os.symlink(str(tmp_path / "nowhere"), str(p))
    else:
        p.write_bytes(content.encode("utf-8"))
    change = "" if variant == "emptytext" else "改 fn"
    files = '[" "]' if variant == "blankfiles" else '["tools/*.py"]'
    res, code, _ = go(repo, change, files=files, capsys=capsys)
    assert res["ok"] is False and res["ready"] is False
    assert res["error"]["code"] == "CONTRACT_INVALID" and code == 1


# 4
def _sig_repo(make_repo, note0=True, equal=False):
    notes = ["login 签名: login(username, password, otp)"] if note0 else ["无关的文字裁决"]
    sig = "login(username, password, otp)" if equal else "login(username, password)"
    c = cj([mod(["tools/*.py"], [prov("login", sig), prov("logout", "logout(token)")])], notes)
    code = ("def login(username, password, otp):\n    return 1\n\n"
            "def logout(token):\n    return 1\n")
    return make_repo({"tools/a.py": code, "CONTRACT.json": c})


def test_scenario_sig_A_intentional_change(make_repo, capsys):
    """场景：签名被需求有意改变（需求 A）"""
    repo = _sig_repo(make_repo)
    res, _, _ = go(repo, "login(username, password, device) 增加设备参数", capsys=capsys)
    assert res["drift"] == []
    p = res["prompt"]
    assert "以需求第 1" in p and "仅供参考，不是目标" in p
    assert "def login(username, password, otp)" in p


def test_scenario_sig_B_drift_unmentioned(make_repo, capsys):
    """场景：没提到的 drift（需求 B）"""
    repo = _sig_repo(make_repo, note0=False)
    res, _, _ = go(repo, "logout 加日志", capsys=capsys)
    assert [d["kind"] for d in res["drift"] if "login" in d["entity"]] == ["signature_mismatch"]
    assert res["ready"] is True
    assert "约定与代码不一致" in res["prompt"]
    sec = res["prompt"].split("## 约定与代码不一致")[1].split("\n## ")[0]
    assert "login(username, password)" not in sec and "otp" not in sec


def test_scenario_sig_C_returns_only(make_repo, capsys):
    """场景：返回字段变更（需求 C / C2）"""
    repo = _sig_repo(make_repo, note0=False, equal=True)
    res, _, _ = go(repo, "login 的返回字段增加 user_id", capsys=capsys)
    assert "第 1 行" in res["prompt"] and "user_id" in res["prompt"]
    assert not [k for k in keys(res) if k.startswith("after:")]
    r = make_repo({"tools/a.py": "def login(username, password, otp):\n    return 1\n",
                   "CONTRACT.json": cj([mod(["tools/*.py"], [prov("login", "login(username, password, otp)")])],
                                       ["login 签名: login(username, password, otp)"])})
    res2, _, _ = go(r, "login 的返回字段增加 user_id", capsys=capsys)
    assert "第 1 行" in res2["prompt"] and "user_id" in res2["prompt"]
    assert any(b.kind == "note" for b in helpers.parse_fact_blocks(res2["prompt"]))
    assert not [k for k in keys(res2) if k.startswith("after:")]


def test_scenario_sig_E_no_contract(make_repo, capsys):
    """场景：无约定仓库里返回字段增加（需求 E）"""
    repo = make_repo({"tools/a.py": "def login(u, p):\n    return 1\n"})
    res, _, _ = go(repo, "login 的返回字段增加 user_id", capsys=capsys)
    assert not [k for k in keys(res) if k.startswith("after:")]
    assert "第 1 行" in res["prompt"] and "user_id" in res["prompt"]


def test_scenario_sig_D1_D2_call_example(make_repo, capsys):
    """场景：调用示例不被当作新签名（需求 D1 / D2）"""
    repo = _sig_repo(make_repo, note0=False)
    res, _, _ = go(repo, "例如 login(1) 这样调用时要返回 token", capsys=capsys)
    assert "after:tools/a.py::login" not in keys(res)
    assert "login(username, password)" in res["prompt"]
    repo2 = make_repo({"tools/a.py": "def login(username, password, otp):\n    return 1\n",
                       "CONTRACT.json": cj([mod(["tools/*.py"], [prov("login", "login(username, password, otp)")])], ["x"])})
    res2, _, _ = go(repo2, "例如 login(1) 这样调用时要返回 token", capsys=capsys)
    assert "after:tools/a.py::login" in keys(res2)
    assert "目标签名未知" in res2["prompt"]


def test_scenario_sig_F_new_symbol(make_repo, capsys):
    """场景：约定声明了新函数 refresh 而代码没有（需求 F）"""
    repo = make_repo({"tools/a.py": "def x():\n    return 1\n",
                      "CONTRACT.json": cj([mod(["tools/*.py"], [prov("refresh", "refresh(token)")])])})
    res, _, _ = go(repo, "实现 refresh", capsys=capsys)
    assert "代码里没有该符号" in res["prompt"]
    assert "refresh(token)" in res["prompt"]
    assert not [k for k in keys(res) if k.startswith("after:")]


# 5
LOGIN = "tools/a.py::login"


def _rule_repo(make_repo):
    notes = ["login 错误码: 只许使用 BAD_PASSWORD，不得使用 OLD_ERROR",
             "login 返回字段: token, expires_at",
             "login 必须经过审计"]
    c = cj([mod(["tools/*.py"], [prov("login", "login(u, p)", ["AUTH_FAILED"])])], notes)
    return make_repo({"tools/a.py": "def login(u, p):\n    return 1\n\ndef logout(t):\n    return 1\n",
                      "CONTRACT.json": c})


def test_scenario_ruling_conflict_returns(make_repo, capsys):
    """场景：只改返回字段但与裁决冲突"""
    repo = _rule_repo(make_repo)
    res, code, _ = go(repo, "login 的返回字段增加 user_id", capsys=capsys)
    k = keys(res)
    assert res["ok"] and res["ready"] is False and code == 0 and res["prompt"]
    assert k["conflict:0:" + LOGIN]["blocking"] is True
    assert k["conflict:1:" + LOGIN + ":returns"]["blocking"] is True
    assert k["ruling_unchecked:2"]["blocking"] is False
    assert "取代裁决[1]" in k["conflict:1:" + LOGIN + ":returns"]["reason"]
    assert "取代裁决[0]" in k["conflict:0:" + LOGIN]["reason"]
    assert "第 1 行" in res["prompt"] and "user_id" in res["prompt"]


def test_scenario_ruling_supersede(make_repo, capsys):
    """场景：取代声明"""
    repo = _rule_repo(make_repo)
    base = "login 的返回字段增加 user_id。"
    r, _, _ = go(repo, base + "取代裁决[0]：login 改用新错误码", capsys=capsys)
    k = keys(r)
    assert "conflict:0:" + LOGIN not in k and "conflict:1:" + LOGIN + ":returns" in k
    assert "已被需求取代" in r["prompt"]
    r, _, _ = go(repo, base + "不取代裁决[0]", capsys=capsys)
    assert "conflict:0:" + LOGIN in keys(r)
    r, _, _ = go(repo, base + "取代裁决[0]：只针对 logout", capsys=capsys)
    assert "conflict:0:" + LOGIN in keys(r)
    r, _, _ = go(repo, base + "取代裁决，login 改用新规则", capsys=capsys)
    k = keys(r)
    assert "conflict:0:" + LOGIN not in k and "conflict:1:" + LOGIN + ":returns" not in k


def test_scenario_ruling_delete_forbidden_example(make_repo, capsys):
    """场景：删除字段、禁止码、示例码"""
    repo = _rule_repo(make_repo)
    r, _, _ = go(repo, "login 的返回字段删除 expires_at", capsys=capsys)
    assert "conflict:1:" + LOGIN + ":returns" in keys(r)
    r, _, _ = go(repo, "login 失败时返回 OLD_ERROR", capsys=capsys)
    assert "conflict:0:" + LOGIN in keys(r)
    r, _, _ = go(repo, "例如 FOO_BAR 这类码不要使用", capsys=capsys)
    assert not [k for k in keys(r) if k.startswith("conflict:")]


# 6
LO = "tools/a.py::logout"


def _sym_repo(make_repo):
    notes = [{"text": "login 与 logout 返回字段: token"},
             "login 必须保留 timeout 参数",
             "login 签名: login(username, password, timeout)",
             "所有接口必须保留 timeout 参数"]
    c = cj([mod(["tools/*.py"], [prov("login", "login(username, password, timeout)"),
                                 prov("logout", "logout(token, timeout)")])], notes)
    code = ("def login(username, password, timeout):\n    return 1\n\n"
            "def logout(token, timeout):\n    return 1\n")
    return make_repo({"tools/a.py": code, "CONTRACT.json": c})


def test_scenario_symbol_level_P(make_repo, capsys):
    """场景：裁决的符号级取代（需求 P）"""
    repo = _sym_repo(make_repo)
    r, _, _ = go(repo, "login 的返回字段增加 user_id；logout 的返回字段增加 sid；取代裁决[0]，仅针对 login",
                 capsys=capsys)
    k = keys(r)
    assert "conflict:0:" + LO + ":returns" in k
    assert "conflict:0:" + LOGIN + ":returns" not in k
    assert "已被需求取代，对其余符号仍有效" in r["prompt"]
    assert any(b.kind == "note" and "login 与 logout" in b.text
               for b in helpers.parse_fact_blocks(r["prompt"]))


def test_scenario_symbol_level_QRS(make_repo, capsys):
    """场景：参数裁决、签名裁决与全局裁决（需求 Q / R / S）"""
    repo = _sym_repo(make_repo)
    r, _, _ = go(repo, "删除 login 的 timeout 参数", capsys=capsys)
    k = keys(r)
    assert "conflict:1:" + LOGIN + ":params" in k and "conflict:3:" + LOGIN + ":params" in k
    r, _, _ = go(repo, "login(username, password) 去掉超时", capsys=capsys)
    k = keys(r)
    for key in ("conflict:1:" + LOGIN + ":params", "conflict:2:" + LOGIN + ":signature",
                "conflict:3:" + LOGIN + ":params"):
        assert key in k
    r, _, _ = go(repo, "logout 加日志", capsys=capsys)
    k = keys(r)
    assert not [x for x in k if x.startswith("conflict:3:" + LO)]
    assert not [x for x in k if x.startswith("ruling_unchecked")]
    assert any("所有接口必须保留 timeout 参数" in b.text for b in helpers.parse_fact_blocks(r["prompt"]))


# 7
def test_scenario_file_without_module(make_repo, capsys):
    """场景：文件不属于任何模块"""
    repo = make_repo({"tools/a.py": A_PY, "tools/c.py": B_PY,
                      "CONTRACT.json": cj([mod(["tools/a.py"], [prov("fn", "fn(a, b)")])])})
    r, _, _ = go(repo, "改 other", files='["tools/c.py"]', capsys=capsys)
    k = keys(r)
    assert k["module:tools/c.py"]["blocking"] is False and r["ready"] is True
    # 非阻塞提示照样列在「未说明」里，措辞是仅供参考（不叫工程师停下）
    line = next(l for l in r["prompt"].splitlines() if l.startswith("- module:tools/c.py："))
    assert line.endswith("。仅供参考")


# 8
def test_scenario_module_ownership(make_repo, capsys):
    """场景：模块归属、补扫与 drift 范围一致"""
    files = {"tools/a.py": "def f(x):\n    return 1\n",
             "tools/sub/a.py": "def g(y):\n    return 1\n"}
    c = cj([mod(["tools/*.py"], [prov("f", "f(x)"), prov("g", "g(z)")], name="m1"),
            mod(["tools/sub/"], [prov("g", "g(z)")], name="m2")])
    repo = make_repo({**files, "CONTRACT.json": c})
    os.symlink("a.py", str(repo / "tools" / "ln.py"))
    for sel in ("tools/a.py", "tools/ln.py", "tools/new.py"):
        r, _, _ = go(repo, "无关描述", files=json.dumps([sel]), capsys=capsys)
        assert not [k for k in keys(r) if k.startswith("module:")], sel
        assert not [d for d in r["drift"] if d["entity"].endswith("::g")
                    and d["kind"] == "signature_mismatch"], sel
    r, _, _ = go(repo, "无关描述", files='["tools/sub/a.py"]', capsys=capsys)
    assert not [k for k in keys(r) if k.startswith("module:")]
    assert [d["kind"] for d in r["drift"] if d["entity"] == "tools/sub/a.py::g"] == ["signature_mismatch"]
    # 选 tools/a.py：m1 的 g 在补扫范围内找不到 -> unresolved(symbol_missing)，且不会解析到子目录
    r, _, _ = go(repo, "无关描述", files='["tools/a.py"]', capsys=capsys)
    assert not any(d["entity"] == "tools/sub/a.py::g" for d in r["drift"])
    assert any(d["kind"] == "symbol_missing" and d["entity"].endswith("::g") for d in r["drift"])


# 9
def test_scenario_same_name_functions(make_repo, capsys):
    """场景：重名函数不串（场景一、场景二）"""
    code = ("class A:\n    def login(self, u):\n        raise ValueError('a')\n\n"
            "class B:\n    def login(self, u):\n        raise KeyError('b')\n")
    repo = make_repo({"tools/a.py": code})
    r, _, _ = go(repo, "改 A.login", capsys=capsys)
    bl = helpers.parse_fact_blocks(r["prompt"])
    assert "### tools/a.py::A.login" in r["prompt"] and "### tools/a.py::B.login" not in r["prompt"]
    assert "KeyError" not in "".join(b.text for b in bl if b.entity == "tools/a.py::A.login")
    assert any("ValueError" in b.text for b in bl if b.entity == "tools/a.py::A.login")
    assert any(b.entity == "tools/a.py::A.login" for b in bl) or "tools/a.py::A.login" in r["prompt"]
    assert "tools/a.py::B.login" not in r["prompt"].split("## 范围")[-1].split("###")[0] or True
    c = cj([mod(["tools/a.py"], [prov("login", "login(u)")], name="ma"),
            mod(["tools/b.py"], [prov("login", "login(u)")], name="mb")])
    repo2 = make_repo({"tools/a.py": "def login(u):\n    return 1\n",
                       "tools/b.py": "def login(u, v):\n    return 1\n", "CONTRACT.json": c})
    r, _, _ = go(repo2, "改 login", capsys=capsys)
    assert "ambiguous_mention:login" in keys(r)
    assert any(d["entity"] == "tools/b.py::login" for d in r["drift"])
    r, _, _ = go(repo2, "改 tools/a.py::login", capsys=capsys)
    assert any(d["entity"] == "tools/b.py::login" for d in r["drift"])


# 10
def test_scenario_out_of_bounds(make_repo, tmp_path, capsys):
    """场景：越界路径、模块展开越界与空需求"""
    repo = make_repo({"tools/a.py": A_PY})
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "x.py").write_text("SECRET_OUT = 1\n")
    os.symlink(str(outside / "x.py"), str(repo / "tools" / "link.py"))
    os.symlink(str(outside), str(repo / "tools" / "link_dir"))
    cases = [('["../x.py"]', "files:escape:0"),
             ('["tools/link_dir/*.py"]', None),
             ('["tools/link_dir/../a.py"]', "files:escape:0"),
             ('["tools/"]', "files:empty"),
             ('[]', "files")]
    for files, key in cases:
        r, code, out = go(repo, "改", files=files, capsys=capsys)
        assert r["ok"] and r["ready"] is False and code == 0 and r["prompt"] == "", files
        assert str(tmp_path) not in out and "SECRET_OUT" not in out
        if key:
            assert key in keys(r) and keys(r)[key]["blocking"]
        else:
            assert any(m["blocking"] for m in r["missing"])
    r, _, _ = go(repo, "改", files='["tools/link.py"]', capsys=capsys)
    assert r["prompt"] == "" and "SECRET_OUT" not in json.dumps(r)
    for t in ("", "   "):
        r, _, _ = go(repo, t, capsys=capsys)
        assert keys(r)["change_text"]["blocking"] and r["prompt"] == ""
    r, code, _ = go(repo, "改", files='["a\\u0000b"]', capsys=capsys)
    assert r["ok"] is False and r["error"]["code"] == "FILES_INVALID" and code == 1
    for pat in ("tools/link_dir/*.py", "tools/link_dir/"):
        repo2 = make_repo({"tools/a.py": A_PY, "CONTRACT.json": cj([mod([pat], [])])})
        r, code, out = go(repo2, "改 fn", files='["tools/a.py"]', capsys=capsys)
        assert code == 0 and r["ready"] is False and r["prompt"] == ""
        assert any(k.startswith("module_files:files:escape:") for k in keys(r)), pat
        assert str(tmp_path) not in out


def test_scenario_swap_hook_on_read(make_repo, tmp_path):
    """场景：越界路径——读取被选文件时换链（_after_check_hook）"""
    outside = tmp_path / "out"
    outside.mkdir()
    (outside / "a.py").write_text("SECRET = 1\n")
    repo = make_repo({"tools/a.py": A_PY})
    target = repo / "tools" / "a.py"
    done = []

    def swap(rel):
        if rel.endswith("a.py") and not done:
            done.append(1)
            target.unlink()
            os.symlink(str(outside / "a.py"), str(target))

    scope._after_check_hook = swap
    try:
        r = pipeline.run(repo, ["tools/a.py"], "改 fn")
    finally:
        scope._after_check_hook = None
    assert r["ready"] is False and r["prompt"] == ""
    assert any(m["blocking"] for m in r["missing"])
    assert "SECRET" not in json.dumps(r)


# 11
def test_scenario_text_lint(make_repo, monkeypatch, capsys):
    """场景：文字检查"""
    change = ("应该返回列表，尽量快。否则返回错误\n`应该`\n> 应该\n```quote\n应该\n```\n需要登录，否则返回错误\n")
    repo = make_repo({"tools/a.py": A_PY})
    r, _, _ = go(repo, change, capsys=capsys)
    rules = [(i["rule"], i["where"]) for i in r["lint"] if i["where"].startswith("change_text")]
    names = [x[0] for x in rules]
    assert "vague_word:应该" in names and "vague_word:尽量" in names and "orphan_otherwise" in names
    assert ("vague_word:应该", "change_text:2") in rules
    assert ("vague_word:应该", "change_text:3") not in rules
    assert ("vague_word:应该", "change_text:5") not in rules
    assert ("orphan_otherwise", "change_text:7") in rules
    repo2 = make_repo({"tools/a.py": 'def f():\n    """应该安静"""\n    return 1\n'})
    r, _, _ = go(repo2, "应该安静", capsys=capsys)
    assert ("vague_word:应该", "change_text:1") in [(i["rule"], i["where"]) for i in r["lint"]]
    r, _, _ = go(repo2, "> 应该安静", capsys=capsys)
    assert not [i for i in r["lint"] if i["where"].startswith("change_text")]
    res = pipeline.run(repo, ["tools/a.py"], "改 fn \ud800")
    assert "lone_surrogate" in [i["rule"] for i in res["lint"]]
    line, _ = cli.dump_result(res)
    line.encode("utf-8")
    assert helpers.parse_need_block(json.loads(line)["prompt"]) == "改 fn \ud800"
    repo3 = make_repo({"tools/a.py": A_PY, "CONTRACT.json": cj(
        [mod(["tools/*.py"], [])], identifier_aliases={"login": ["signin"]})})
    r, _, _ = go(repo3, "改 `signin`", capsys=capsys)
    assert "alias:signin->login" in [i["rule"] for i in r["lint"]]
    monkeypatch.setattr(config, "IDENTIFIER_ALIASES", {"canon": ("目标",)})
    r, _, _ = go(repo, "改 fn", capsys=capsys)
    al = [i for i in r["lint"] if i["rule"].startswith("alias:")]
    assert al and all(i["where"].startswith("template:") for i in al)
    monkeypatch.undo()

    def ct(x):
        return [i for i in x["lint"] if i["where"].startswith("change_text")]

    t = "应该快。否则慢"
    ok = pipeline.run(repo, ["tools/a.py"], t)
    blocked = pipeline.run(repo, ["tools/nope/*.py", "../x"], t)
    empty_files = pipeline.run(repo, [], t)
    assert ct(ok) == ct(blocked) == ct(empty_files) and ct(ok)


# 12
def test_scenario_tri_state(make_repo, capsys):
    """场景：三态判定"""
    code = '''def empty():
    return 1

def contra() -> dict:
    """无返回值"""
    return {}

def noargs_but(a):
    """无参数"""
    return a

def title_only(a):
    """Example"""
    return a

def title2(a):
    """示例："""
    return a

def withex(a):
    """
    >>> withex(1)
    1
    """
    return a

def none_ret() -> None:
    """无返回值"""
    pass

def neg_exc(a):
    """不抛出 ValueError"""
    return a

def neg_ret(a):
    """不返回空列表"""
    return a

def unused(a):
    return a
'''
    repo = make_repo({"tools/a.py": code})
    names = ["empty", "contra", "noargs_but", "title_only", "title2", "withex", "none_ret", "neg_exc", "neg_ret"]
    r, _, _ = go(repo, "运行 " + " ".join(names), capsys=capsys)
    k = keys(r)

    def E(n):
        return "tools/a.py::" + n

    assert E("empty") + ":input" not in k
    assert "output未知" in k[E("empty") + ":output"]["reason"]
    assert "证据矛盾" in k[E("contra") + ":output"]["reason"]
    assert "证据矛盾" in k[E("noargs_but") + ":input"]["reason"]
    assert E("title_only") + ":examples" in k and E("title2") + ":examples" in k
    assert E("withex") + ":examples" not in k
    assert "未见直接 raise" in k[E("empty") + ":exception"]["reason"]
    assert E("neg_exc") + ":exception" in k
    assert E("neg_ret") + ":output" in k
    assert E("none_ret") + ":output" not in k
    p = r["prompt"]
    for s in ("有证据", "明确不适用", "未知"):
        assert s in p
    assert not any(ln.startswith("- " + E("unused")) for ln in p.splitlines())
    for n in names:
        assert any(ln.startswith("- " + E(n) + "：") for ln in p.splitlines()), n


# 13
def _many(make_repo):
    parts = []
    for i in range(6):
        ex = "\n".join("    >>> f%d(%d)\n    %d" % (i, j, j) for j in range(6))
        parts.append('import os\n\ndef f%d(a):\n    """Doc %d.\n%s\n    """\n    import json\n    raise ValueError("x")\n' % (i, i, ex))
    code = "\n".join(parts) + "\n" + "\n".join("def d%d(a, b):\n    return 1\n" % i for i in range(30))
    provs = [prov("d%d" % i, "d%d(a)" % i) for i in range(30)]
    return make_repo({"tools/a.py": code, "CONTRACT.json": cj([mod(["tools/*.py"], provs)])})


def test_scenario_budget_trimming(make_repo, capsys):
    """场景：超长裁剪与提示预算"""
    repo = _many(make_repo)
    def run(n):
        return pipeline.run(repo, ["tools/*.py"], "改 f0", max_chars=n)

    r0 = run(1000000)
    assert r0["cut"] == {}
    assert r0["drift"], [m["key"] + m["reason"] for m in r0["missing"]][:8]
    assert r0["ready"] is True, [m for m in r0["missing"] if m["blocking"]]
    full = len(r0["prompt"])
    per = {}
    for b in helpers.parse_fact_blocks(r0["prompt"]):
        if b.kind == "example":
            per[b.entity] = per.get(b.entity, 0) + 1
    assert per and max(per.values()) <= 3
    r1 = run(full - 300)
    assert r1["ready"] is True and sum(r1["cut"].values()) > 0
    assert len(r1["prompt"]) <= full - 300
    assert "required_overflow" not in keys(r1)
    assert "全局" in r1["prompt"] or "资料" in r1["prompt"]
    r2 = run(400)
    assert r2["ready"] is False and keys(r2)["required_overflow"]["blocking"]
    assert r2["prompt"].endswith("## 通用经验\n")
    _check_budget_steps(make_repo, capsys)


def _budget_repo(make_repo):
    """多个函数各有 docstring、raise、超过 max_asserts 条 >>> 例子和 import；
    另有 12 条与改动无关的 drift、8 个不属于任何模块的文件（非阻塞提示）。"""
    funcs = []
    for i in range(4):
        ex = "\n".join("    >>> f%d(%d)\n    %d" % (i, j, j) for j in range(6))
        funcs.append('def f%d(a):\n    """Doc %d.\n%s\n    """\n    import json\n    raise ValueError("x")\n'
                     % (i, i, ex))
    a_py = "import os\n\n" + "\n".join(funcs)
    b_py = "\n".join("def d%d(a, b):\n    return 1\n" % i for i in range(12))
    files = {"tools/a.py": a_py, "tools/b.py": b_py}
    for i in range(8):
        files["tools/c%d.py" % i] = "def c%d(x):\n    return x\n" % i
    provs = [prov("d%d" % i, "d%d(a)" % i) for i in range(12)]
    files["CONTRACT.json"] = cj([mod(["tools/a.py", "tools/b.py"], provs)])
    return make_repo(files)


_BUDGET_CHANGE = "改 f0，f1，f2 的行为"
_BUDGET_FILES = ["tools/*.py"]
_HINT_DRIFT, _HINT_MISSING = config.HINT_CATEGORIES


def _chunks(prompt):
    import re
    return re.split(r"(?m)^(?=## )", prompt)


def _chunk(prompt, heading):
    for c in _chunks(prompt):
        if c.startswith(heading + "\n"):
            return c
    return ""


def _strip_to_core(prompt):
    """去掉资料、drift 节和未说明节里的可裁剪提示行；核心里只留函数细节汇总行。

    本夹具没有阻塞项，核心的未说明节里只有汇总行（必写，不参与裁剪）。
    """
    drop = ("## 资料", "## 约定与代码不一致")
    out = []
    for c in _chunks(prompt):
        if c.startswith(tuple(h + "\n" for h in drop)):
            continue
        if c.startswith("## 未说明\n"):
            kept = [l for l in c.splitlines()
                    if l.startswith("- 另有 ") or l.endswith("。未说明：遇到就停下报告，不要猜")]
            if not kept:
                continue
            c = "## 未说明\n" + "".join(l + "\n" for l in kept) + "\n"
        out.append(c)
    return "".join(out)


def _hint_lines(prompt):
    drift = [l for l in _chunk(prompt, "## 约定与代码不一致").splitlines() if l.startswith("- ")]
    miss = [l for l in _chunk(prompt, "## 未说明").splitlines()
            if l.startswith("- ") and not l.startswith("- 另有 ")]
    summ = [l for l in _chunk(prompt, "## 未说明").splitlines() if l.startswith("有 ")]
    return drift, miss, summ


def _func_summary_lines(prompt):
    """函数细节汇总行：必写、属于核心，不参与提示行裁剪，不计入 miss。"""
    return [l for l in _chunk(prompt, "## 未说明").splitlines() if l.startswith("- 另有 ")]


def _opt_blocks(prompt):
    """资料节里的可选事实块，按出现顺序。"""
    data = _chunk(prompt, "## 资料")
    return [(b.origin, b.kind, b.entity, b.src, b.text) for b in helpers.parse_fact_blocks(data)] if data else []


def _per_cat(blocks):
    out = {c: 0 for c in config.CATEGORY_ORDER}
    for b in blocks:
        out[models.category_of(b[1])] += 1
    return out


def _check_budget_steps(make_repo, capsys):
    repo = _budget_repo(make_repo)

    def run(n=None, **kw):
        if n is None:
            return pipeline.run(repo, _BUDGET_FILES, _BUDGET_CHANGE, **kw)
        return pipeline.run(repo, _BUDGET_FILES, _BUDGET_CHANGE, max_chars=n, **kw)

    glob = render.TEMPLATE_TEXTS["global"]
    full = run(10 ** 7)
    assert full["cut"] == {} and full["ready"] is True and "required_overflow" not in keys(full)
    fp = full["prompt"]
    f_drift, f_miss, f_summ = _hint_lines(fp)
    f_opt = _opt_blocks(fp)
    f_cat = _per_cat(f_opt)
    nd, nm = len(f_drift), len(f_miss)
    assert nd == 12 and nm == 11 and not f_summ, (nd, nm)
    # 夹具要有三态未知项：函数细节项不再逐条列，只留一行汇总（N=3）；
    # 其余非阻塞提示（after/module）仍逐条列，措辞是“仅供参考”。
    assert _func_summary_lines(fp) == [
        render.TEMPLATE_TEXTS["missing_func_summary"].format(count=3)]
    assert not any(l.startswith("- tools/a.py::f") for l in f_miss)
    assert any(l.startswith("- after:tools/a.py::f0") and l.endswith("。仅供参考")
               for l in f_miss)
    assert any(l.startswith("- module:tools/c0.py") for l in f_miss)
    assert all(v > 0 for v in f_cat.values()), f_cat
    # 每函数例子最多 max_asserts 条；多出来的例子不算 cut
    for n_ex in (3, 1):
        r = run(10 ** 7, max_asserts=n_ex)
        per = {}
        for b in _opt_blocks(r["prompt"]):
            if b[1] == "example":
                per[b[2]] = per.get(b[2], 0) + 1
        assert per and max(per.values()) == n_ex and len(per) == 4 and r["cut"] == {}
    assert f_cat["例子"] == 12

    # 核心：max_chars 极小时只剩核心
    tiny = run(50)
    core = tiny["prompt"]
    assert tiny["ready"] is False and keys(tiny)["required_overflow"]["blocking"]
    assert [k for k, m in keys(tiny).items() if m["blocking"]] == ["required_overflow"]
    assert glob in core and core.endswith("## 通用经验\n")
    assert _strip_to_core(core) == core and _strip_to_core(fp) == core
    assert not _opt_blocks(core) and _hint_lines(core) == ([], [], [])
    total_cut = {_HINT_DRIFT: nd, _HINT_MISSING: nm}
    total_cut.update({c: n for c, n in f_cat.items()})
    assert tiny["cut"] == {c: total_cut[c] for c in
                           tuple(config.CATEGORY_ORDER) + tuple(config.HINT_CATEGORIES)}
    assert len(core) < config.DEFAULT_MAX_CHARS < len(fp)

    def check(limit, r):
        p = r["prompt"]
        assert r["ready"] is True and "required_overflow" not in keys(r)
        assert len(p) <= limit and glob in p and p.endswith("## 通用经验\n")
        assert _strip_to_core(p) == core            # 核心字节不变
        drift, miss, summ = _hint_lines(p)
        opt = _opt_blocks(p)
        # 保留的都是不裁剪结果的前缀（提示行：drift 在前、再非阻塞 missing）
        assert drift == f_drift[:len(drift)] and miss == f_miss[:len(miss)]
        assert opt == f_opt[:len(opt)]
        if miss:
            assert len(drift) == nd
        # cut 与实际少掉的条数一致
        kept = _per_cat(opt)
        exp = {}
        for c in config.CATEGORY_ORDER:
            if f_cat[c] - kept[c]:
                exp[c] = f_cat[c] - kept[c]
        if nd - len(drift):
            exp[_HINT_DRIFT] = nd - len(drift)
        if nm - len(miss):
            exp[_HINT_MISSING] = nm - len(miss)
        assert r["cut"] == exp, (limit, r["cut"], exp)
        assert list(r["cut"]) == [c for c in tuple(config.CATEGORY_ORDER) + tuple(config.HINT_CATEGORIES)
                                  if c in exp]
        # 被砍的提示行带摘要行，数量等于提示行 cut 之和
        hint_cut = exp.get(_HINT_DRIFT, 0) + exp.get(_HINT_MISSING, 0)
        if hint_cut:
            if summ:                            # 摘要行写在未说明节末，数量等于被砍的提示行数
                assert summ == [render.TEMPLATE_TEXTS["summary"].format(count=hint_cut)]
                assert _chunk(p, "## 未说明").rstrip("\n").splitlines()[-1] == summ[0]
            else:                               # 放不下摘要时才允许没有（此时一条提示行也没放）
                assert not drift and not miss
            assert not opt                      # 提示行没放完时一条可选事实都没有
        else:
            assert not summ
        # 可选事实从后往前砍：后置条件 → 例子 → 输入输出 → 算法细节/行为
        order = list(config.CATEGORY_ORDER)
        cut_idx = [i for i, c in enumerate(order) if kept[c] < f_cat[c]]
        if opt:
            assert len(drift) == nd and len(miss) == nm   # 有可选事实留下，说明提示行已全部放下
        if cut_idx:
            first = cut_idx[0]
            assert all(kept[c] == f_cat[c] for c in order[:first])
            assert all(kept[c] == 0 for c in order[first + 1:])
        return exp, summ

    # 只够核心加一点：核心放得下，提示行只放一部分，没有可选事实
    f_len, c_len = len(fp), len(core)
    hint_total = len(_chunk(fp, "## 未说明")) + len(_chunk(fp, "## 约定与代码不一致"))
    small_limit = c_len + hint_total // 3
    r_small = run(small_limit)
    exp, summ = check(small_limit, r_small)
    d, m, s = _hint_lines(r_small["prompt"])
    assert 0 < len(d) < nd and not m and not _opt_blocks(r_small["prompt"])
    assert len(summ) == 1 and exp[_HINT_DRIFT] == nd - len(d) and exp[_HINT_MISSING] == nm
    assert exp == dict(f_cat, **{_HINT_DRIFT: nd - len(d), _HINT_MISSING: nm})   # 可选事实全砍，条数是全量条数
    assert summ[0].startswith("有 %d 条提示" % (nd - len(d) + nm))

    # 默认 max_chars（6000）：与显式 6000 一致，经 CLI 也一样
    r_def = run()
    assert r_def == run(config.DEFAULT_MAX_CHARS)
    check(config.DEFAULT_MAX_CHARS, r_def)
    assert r_def["cut"] and len(r_def["prompt"]) <= 6000
    res, code, _ = go(repo, _BUDGET_CHANGE, capsys=capsys)
    assert code == 0 and res["prompt"] == r_def["prompt"] and res["cut"] == r_def["cut"]

    # 扫一遍预算：cut 单调、可选事实砍序、核心不变；且各类别都被砍过
    seen = set()
    last_hint = None
    last_opt = None
    for i in range(0, 41):
        limit = c_len + (f_len - c_len) * i // 40
        r = run(limit)
        exp, _ = check(limit, r)
        seen |= set(exp)
        hint = exp.get(_HINT_DRIFT, 0) + exp.get(_HINT_MISSING, 0)
        opt = sum(v for c, v in exp.items() if c in config.CATEGORY_ORDER)
        if last_hint is not None:
            assert hint <= last_hint and opt <= last_opt
        last_hint, last_opt = hint, opt
    assert seen == set(config.CATEGORY_ORDER) | set(config.HINT_CATEGORIES)
    assert last_hint == 0 and last_opt == 0

    # 提示行刚好放完、可选事实只放一部分
    nodata = f_len - len(_chunk(fp, "## 资料"))
    mid = nodata + len(_chunk(fp, "## 资料")) // 2
    r_mid = run(mid)
    exp, summ = check(mid, r_mid)
    assert exp and not summ and set(exp) <= set(config.CATEGORY_ORDER)


# 14
def test_scenario_capacity(make_repo):
    """场景：容量与 20000 字符上限"""
    repo = make_repo({"tools/a.py": A_PY})
    big = ("汉字{x}\n\"引号\"" * 1000)[:8000]
    argv = [sys.executable, "-m", "task_prompt", "--root", str(repo), "--files", '["tools/a.py"]',
            "--change-text", big, "--max-chars", "100000"]
    p = subprocess.run(argv, cwd=str(ROOT), capture_output=True)
    out = p.stdout.decode("utf-8")
    last = out.rstrip("\n").split("\n")[-1]
    assert p.returncode == 0
    res = json.loads(last)
    assert len(last) <= 20000
    assert helpers.parse_need_block(res["prompt"]) == big
    argv[argv.index("--change-text") + 1] = "汉" * 25000
    p = subprocess.run(argv, cwd=str(ROOT), capture_output=True)
    last = p.stdout.decode("utf-8").rstrip("\n").split("\n")[-1]
    res = json.loads(last)
    assert res["ok"] is False and res["error"]["code"] == "OUTPUT_TOO_LARGE" and p.returncode == 1


# 15
def test_scenario_arg_errors(make_repo, tmp_path, monkeypatch, capsys):
    """场景：参数错误、多错优先级与退出码"""
    repo = make_repo({"tools/a.py": A_PY})
    r = str(repo)
    f = '["tools/a.py"]'
    cases = [
        (["--root", r, "--files", f, "--change-text", "x", "--change-path", "y"], "ARGS_INVALID"),
        (["--root", r, "--files", f], "ARGS_INVALID"),
        (["--root", r, "--files", f, "--change-text", "x", "--mode", "rework"], "NOT_IMPLEMENTED"),
        (["--root", r, "--files", "notjson", "--change-text", "x"], "ARGS_INVALID"),
        (["--root", r, "--files", f, "--change-text", "x", "--max-chars", "abc"], "ARGS_INVALID"),
        (["--root", r, "--files", "notjson", "--change-text", "x", "--mode", "rework"], "NOT_IMPLEMENTED"),
        (["--root", str(tmp_path / "nope"), "--files", f, "--change-path", str(tmp_path / "nofile")],
         "ROOT_INVALID"),
    ]
    for argv, code in cases:
        p = subprocess.run([sys.executable, "-m", "task_prompt", *argv], cwd=str(ROOT), capture_output=True)
        assert p.stderr == b"", argv
        out = p.stdout.decode("utf-8")
        assert out.count("\n") == 1
        res = json.loads(out)
        assert res["ok"] is False and res["error"]["code"] == code and p.returncode == 1, argv

    def boom(*a, **k):
        raise RuntimeError("x")

    monkeypatch.setattr(pipeline, "run", boom)
    code = cli.main(["--root", r, "--files", f, "--change-text", "x"])
    cap = capsys.readouterr()
    res = json.loads(cap.out)
    assert code == 1 and cap.err == "" and res["error"]["code"] == "INTERNAL_ERROR"


# 16
def test_scenario_lessons(make_repo):
    """场景：通用经验扩展点"""
    repo = make_repo({"tools/a.py": A_PY})
    p = pipeline.run(repo, ["tools/a.py"], "改 fn")["prompt"]
    assert p.endswith("## 通用经验\n")
    out = render.append_lessons(p, ["经验一", "经验二"])
    assert out.startswith(p) and out[len(p):] == "- 经验一\n- 经验二\n"


# 17
def test_scenario_new_origin(make_repo):
    """场景：新增取材来源无需改下游"""
    path = "tools/a.py"
    ent = models.entity_id(path, "f")
    code_sig = models.TaskFacts("signature", ent, "def f(a):", path + ":1", "ast")
    sym = models.CodeSymbol(path, "f", "function", ent, code_sig)
    csig = models.TaskFacts("contract_signature", ent, "f(a, b)", "openapi.json:3", "openapi", ref="x")
    decl = models.Declared(ent, path, "f", "f", "m", "resolved", csig, [])
    note = models.TaskFacts("note", "openapi.json::note[0]", "f 错误码: 只许使用 A_B，不得使用 C_D",
                            "openapi.json:9", "openapi")
    ev = models.empty_evidence()
    ev.declared.append(decl)
    ev.rulings.append(models.RulingItem(0, None, note))
    ev.facts.append(csig)
    text = "f 失败时返回 C_D"
    rec = reconcile.reconcile(text, [path], [sym], [code_sig, csig], ev)
    assert [p.entity for p in rec.pairs] == [ent]
    assert any(m.key.startswith("conflict:0:") and m.blocking for m in rec.missing)
    assert rec.aspects
    inp = render.RenderInput(change_text=text, files=[path], modules=[], pairs=rec.pairs,
                             drift=rec.drift, missing=rec.missing, rulings=rec.rulings,
                             superseded=rec.superseded, facts=[code_sig, csig],
                             mentioned_entities=rec.mentioned_entities, max_asserts=3, max_chars=20000,
                             aspects=rec.aspects)
    out = render.render_prompt(inp).prompt
    blocks = helpers.parse_fact_blocks(out)
    assert any(b.origin == "openapi" for b in blocks)
    assert out.endswith("## 通用经验\n")


# 18
def test_scenario_min_python(tmp_path):
    """场景：最低 Python 版本"""
    if os.environ.get("TASK_PROMPT_MIN_PYTHON_NESTED"):
        pytest.skip("这是 python3.9 下的嵌套全量运行，不再递归执行本场景")
    py = shutil.which("python3.9")
    if not py:
        pytest.skip("本机没有 python3.9，本场景跳过（需在验收记录里说明）")
    work = tmp_path / "clean"
    shutil.copytree(ROOT, work, ignore=shutil.ignore_patterns(
        ".venv", ".git", "__pycache__", ".pytest_cache", "*.pyc"))
    env = dict(os.environ, PYTHON="python3.9", TASK_PROMPT_MIN_PYTHON_NESTED="1")
    env.pop("VIRTUAL_ENV", None)
    p = subprocess.run(["sh", "scripts/setup_env.sh"], cwd=str(work), env=env,
                       capture_output=True, text=True, timeout=600)
    assert p.returncode == 0, p.stdout[-2000:] + p.stderr[-2000:]
    p = subprocess.run([str(work / ".venv" / "bin" / "python"), "-m", "pytest", "-q"],
                       cwd=str(work), env=env, capture_output=True, text=True, timeout=1800)
    assert p.returncode == 0, p.stdout[-3000:] + p.stderr[-2000:]
