from __future__ import annotations

import json
import os

import pytest

from task_prompt import ast_adapter
from task_prompt import contract_adapter as ca
from task_prompt import scope
from task_prompt.models import ToolError

need_symlink = pytest.mark.skipif(
    not hasattr(os, "symlink"), reason="platform has no os.symlink"
)


def write(make_repo, text: str):
    return make_repo({"CONTRACT.json": text})


def good(**over):
    data = {
        "architecture": {
            "modules": [
                {
                    "name": "m",
                    "files": ["a.py"],
                    "provides": [{"name": "f", "signature": "f(x)"}],
                }
            ]
        }
    }
    data.update(over)
    return data


def lookup(data, ref: str):
    """按 JSON 路径在已解码数据里取值。"""
    import re

    cur = data
    for key, idx in re.findall(r"\.([^.\[\]]+)|\[(\d+)\]", "." + ref if not ref.startswith("[") else ref):
        cur = cur[int(idx)] if idx != "" else cur[key]
    return cur


def check_all_positions(contract: ca.Contract):
    data = json.loads(contract.raw)
    lines = contract.raw.split("\n")
    assert contract.positions
    for ref, (line, col) in contract.positions.items():
        assert isinstance(lookup(data, ref), str), ref
        assert lines[line - 1][col] == '"', ref


def invalid(root) -> ToolError:
    with pytest.raises(ToolError) as exc:
        ca.load_contract(root)
    assert exc.value.code == "CONTRACT_INVALID"
    assert str(root) not in exc.value.message
    return exc.value


# ------------------------------------------------------------ 1 / 4 loading


def test_missing_file_returns_none(make_repo):
    assert ca.load_contract(make_repo({"a.py": ""})) is None


def test_load_success_fields_and_defaults(make_repo):
    data = {
        "architecture": {
            "modules": [
                {
                    "name": "m",
                    "files": ["a.py", "b/*.py"],
                    "provides": [
                        {
                            "kind": "函数",
                            "name": "f",
                            "signature": "f(x)",
                            "behavior": "做事",
                            "errors": ["E_A", "E_B"],
                        },
                        {"signature": "g()"},
                    ],
                    "uses": [{"ref": "x.y", "signature": "y()"}, {"signature": "z()"}],
                },
                {"name": "n", "files": []},
            ]
        }
    }
    root = write(make_repo, json.dumps(data, ensure_ascii=False))
    c = ca.load_contract(root)
    assert [m.name for m in c.modules] == ["m", "n"]
    m = c.modules[0]
    assert m.files == ["a.py", "b/*.py"]
    p0, p1 = m.provides
    assert (p0.kind, p0.label, p0.signature, p0.behavior, p0.errors) == (
        "函数", "f", "f(x)", "做事", ["E_A", "E_B"])
    assert p0.path == "architecture.modules[0].provides[0]"
    assert (p1.kind, p1.label, p1.behavior, p1.errors) == ("", "", "", [])
    assert p1.path == "architecture.modules[0].provides[1]"
    u0, u1 = m.uses
    assert u0.label == "x.y" and u1.label == ""
    assert u1.path == "architecture.modules[0].uses[1]"
    assert c.modules[1].provides == [] and c.modules[1].uses == []
    assert c.notes == [] and c.aliases == {}


def test_notes_both_forms_and_aliases(make_repo):
    data = good(
        contract_notes=["plain", {"text": "obj", "symbol": "f"}, {"text": "obj2"}],
        identifier_aliases={"login": ["signin", "log_in"]},
    )
    c = ca.load_contract(write(make_repo, json.dumps(data)))
    assert [(n.index, n.text, n.symbol, n.path) for n in c.notes] == [
        (0, "plain", None, "contract_notes[0]"),
        (1, "obj", "f", "contract_notes[1].text"),
        (2, "obj2", None, "contract_notes[2].text"),
    ]
    assert c.aliases == {"login": ["signin", "log_in"]}
    check_all_positions(c)


def test_raw_normalizes_newlines(make_repo):
    text = json.dumps(good(), indent=1).replace("\n", "\r\n")
    c = ca.load_contract(write(make_repo, text))
    assert "\r" not in c.raw
    check_all_positions(c)


def test_same_input_twice_equal(make_repo):
    root = write(make_repo, json.dumps(good(), indent=2))
    assert ca.load_contract(root) == ca.load_contract(root)


# ------------------------------------------------------------ 2 invalid


def mod(**over):
    m = {"name": "m", "files": ["a.py"]}
    m.update(over)
    return {"architecture": {"modules": [m]}}


BAD_DOCS = {
    "bad_json": "{not json",
    "empty": "",
    "top_list": "[]",
    "no_architecture": "{}",
    "architecture_not_dict": '{"architecture": []}',
    "modules_not_list": '{"architecture": {"modules": {}}}',
    "no_modules": '{"architecture": {}}',
    "module_not_dict": '{"architecture": {"modules": ["x"]}}',
    "module_no_name": json.dumps({"architecture": {"modules": [{"files": []}]}}),
    "module_name_not_str": json.dumps(mod(name=1)),
    "module_no_files": json.dumps({"architecture": {"modules": [{"name": "m"}]}}),
    "files_not_list": json.dumps(mod(files="a.py")),
    "files_blank": json.dumps(mod(files=["a.py", "  "])),
    "files_empty_str": json.dumps(mod(files=[""])),
    "files_absolute": json.dumps(mod(files=["/etc/x.py"])),
    "files_dotdot": json.dumps(mod(files=["../x"])),
    "files_mid_dotdot": json.dumps(mod(files=["a/../b"])),
    "files_end_dotdot": json.dumps(mod(files=["a/.."])),
    "files_nul": json.dumps(mod(files=["a\u0000b"])),
    "files_nonstr": json.dumps(mod(files=[1])),
    "provides_not_list": json.dumps(mod(provides={})),
    "provides_item_not_dict": json.dumps(mod(provides=["f"])),
    "provides_no_signature": json.dumps(mod(provides=[{"name": "f"}])),
    "signature_not_str": json.dumps(mod(provides=[{"signature": 1}])),
    "uses_no_signature": json.dumps(mod(uses=[{"ref": "x"}])),
    "kind_not_str": json.dumps(mod(provides=[{"signature": "f()", "kind": 1}])),
    "name_not_str": json.dumps(mod(provides=[{"signature": "f()", "name": 1}])),
    "ref_not_str": json.dumps(mod(uses=[{"signature": "f()", "ref": []}])),
    "behavior_not_str": json.dumps(mod(provides=[{"signature": "f()", "behavior": 1}])),
    "errors_not_list": json.dumps(mod(provides=[{"signature": "f()", "errors": "E"}])),
    "errors_item_not_str": json.dumps(mod(provides=[{"signature": "f()", "errors": ["E", 2]}])),
    "notes_not_list": json.dumps(good(contract_notes="x")),
    "note_bad_item": json.dumps(good(contract_notes=[1])),
    "note_no_text": json.dumps(good(contract_notes=[{"symbol": "f"}])),
    "note_symbol_not_str": json.dumps(good(contract_notes=[{"text": "t", "symbol": 1}])),
    "aliases_not_dict": json.dumps(good(identifier_aliases=[])),
    "aliases_value_not_list": json.dumps(good(identifier_aliases={"a": "b"})),
    "aliases_item_not_str": json.dumps(good(identifier_aliases={"a": [1]})),
    "bom": "﻿" + json.dumps(good()),
    "deep": "[" * 100000,
}


@pytest.mark.parametrize("name", sorted(BAD_DOCS))
def test_invalid_documents(make_repo, name):
    invalid(write(make_repo, BAD_DOCS[name]))


def test_not_utf8(make_repo, tmp_path):
    root = make_repo({"a.py": ""})
    (root / "CONTRACT.json").write_bytes(b'{"a": "\xff\xfe"}')
    invalid(root)


def test_valid_dotdot_like_names_accepted(make_repo):
    data = mod(files=["a..b/c.py", "..x", "x/..y/"])
    assert ca.load_contract(write(make_repo, json.dumps(data))) is not None


# ------------------------------------------------------------ 3 unreadable


def test_directory(make_repo):
    root = make_repo({"a.py": ""})
    (root / "CONTRACT.json").mkdir()
    invalid(root)


@need_symlink
def test_dangling_symlink(make_repo):
    root = make_repo({"a.py": ""})
    os.symlink("nowhere.json", root / "CONTRACT.json")
    invalid(root)


@need_symlink
def test_symlink_outside_root(make_repo, tmp_path):
    root = make_repo({"a.py": ""})
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps(good()))
    os.symlink(outside, root / "CONTRACT.json")
    invalid(root)


@need_symlink
def test_symlink_inside_root_ok(make_repo):
    root = make_repo({"real.json": json.dumps(good())})
    os.symlink("real.json", root / "CONTRACT.json")
    assert ca.load_contract(root) is not None


def test_permission_denied(make_repo):
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("root can read anything")
    root = write(make_repo, json.dumps(good()))
    path = root / "CONTRACT.json"
    path.chmod(0)
    try:
        invalid(root)
    finally:
        path.chmod(0o644)


def test_platform_unsupported(make_repo, monkeypatch):
    root = write(make_repo, json.dumps(good()))

    def boom(root, rel):
        raise OSError("platform does not support dir_fd")

    monkeypatch.setattr(scope, "read_text_raw", boom)
    invalid(root)


def test_value_error_from_reader(make_repo, monkeypatch):
    root = write(make_repo, json.dumps(good()))

    def boom(root, rel):
        raise ValueError("path changed")

    monkeypatch.setattr(scope, "read_text_raw", boom)
    invalid(root)


@need_symlink
def test_swapped_to_symlink_after_check(make_repo, tmp_path, monkeypatch):
    root = write(make_repo, json.dumps(good()))
    outside = tmp_path / "o.json"
    outside.write_text("{}")

    def hook(rel):
        (root / "CONTRACT.json").unlink()
        os.symlink(outside, root / "CONTRACT.json")

    monkeypatch.setattr(scope, "_after_check_hook", hook)
    invalid(root)


# ------------------------------------------------------------ 5 positions


def test_positions_unordered_fields_and_identical_signatures(make_repo):
    text = """{
  "contract_notes": [
    "n0",
    {"symbol": "f", "text": "n1"}
  ],
  "architecture": {
    "modules": [
      {
        "files": ["a.py", "b.py"],
        "provides": [
          {"errors": ["E1", "E2", "E3"], "signature": "same(x)", "name": "p0"},
          {"signature": "same(x)", "name": "p1", "errors": ["E1", "E2", "E3"]}
        ],
        "name": "m"
      }
    ]
  }
}
"""
    c = ca.load_contract(write(make_repo, text))
    lines = text.split("\n")
    pos = c.positions
    base = "architecture.modules[0]"
    assert pos["contract_notes[0]"] == (3, 4)
    assert pos["contract_notes[1].text"] == (4, 28)
    assert pos[base + ".name"][0] == 14
    assert pos[base + ".provides[0].signature"] == (11, lines[10].index('"same(x)"'))
    assert pos[base + ".provides[1].signature"] == (12, lines[11].index('"same(x)"'))
    assert pos[base + ".provides[0].errors[2]"] == (11, lines[10].index('"E3"'))
    assert pos[base + ".provides[1].errors[2]"] == (12, lines[11].index('"E3"'))
    assert pos[base + ".provides[1].errors[0]"][0] == 12
    assert pos[base + ".provides[0].errors[2]"] != pos[base + ".provides[1].errors[2]"]
    check_all_positions(c)


def test_positions_minified_single_line_duplicates(make_repo):
    data = {
        "architecture": {
            "modules": [
                {
                    "name": "m",
                    "files": ["a.py"],
                    "provides": [
                        {"signature": "s", "behavior": "s", "errors": ["s", "s"]},
                        {"signature": "s", "behavior": "s", "errors": ["s"]},
                    ],
                }
            ]
        },
        "contract_notes": ["s", {"text": "s"}],
    }
    text = json.dumps(data, separators=(",", ":"))
    c = ca.load_contract(write(make_repo, text))
    cols = [col for (line, col) in c.positions.values()]
    assert all(line == 1 for line, _ in c.positions.values())
    assert len(set(cols)) == len(cols)  # 每条路径各自的引号列
    assert len(c.positions) == len(cols) == 11
    check_all_positions(c)
    p = "architecture.modules[0].provides"
    assert c.positions[p + "[0].signature"] != c.positions[p + "[1].signature"]
    assert c.positions["contract_notes[0]"] != c.positions["contract_notes[1].text"]


def test_positions_escape_styles(make_repo):
    # 同一字符串 "中/文" 的三种写法：字面、\uXXXX、\/
    text = (
        '{"architecture": {"modules": [{"name": "m", "files": ["a.py"], "provides": ['
        '{"signature": "中/文"},'
        '{"signature": "\\u4e2d\\u002f\\u6587"},'
        '{"signature": "中\\/文"},'
        '{"signature": "\\ud83d\\ude00 \\"q\\" \\\\ \\n x"}'
        "]}]}}"
    )
    c = ca.load_contract(write(make_repo, text))
    data = json.loads(c.raw)
    sigs = [i.signature for i in c.modules[0].provides]
    assert sigs[:3] == ["中/文"] * 3
    assert sigs[3] == '\U0001F600 "q" \\ \n x'
    base = "architecture.modules[0].provides"
    cols = [c.positions["%s[%d].signature" % (base, k)][1] for k in range(4)]
    assert cols == sorted(cols) and len(set(cols)) == 4
    for k in range(4):
        ref = "%s[%d].signature" % (base, k)
        assert lookup(data, ref) == sigs[k]
        line, col = c.positions[ref]
        assert c.raw.split("\n")[line - 1][col] == '"'
    # 第二个字面量原文不等于解码值，但位置仍准确
    line, col = c.positions[base + "[1].signature"]
    assert c.raw[col:].startswith('"\\u4e2d')


def test_positions_after_multiline_strings_with_escapes(make_repo):
    text = '{\n"architecture": {"modules": [{\n"name": "a\\nb\\n",\n"files": [],\n"provides": [{"signature": "x"}]}]}}'
    c = ca.load_contract(write(make_repo, text))
    # 字符串里的 \n 转义是两个字符，不增加行号
    assert c.positions["architecture.modules[0].name"] == (3, 8)
    assert c.positions["architecture.modules[0].provides[0].signature"] == (5, 27)
    check_all_positions(c)


def test_positions_crlf_normalized(make_repo):
    text = '{\r\n  "architecture": {"modules": [{"name": "m",\r\n "files": []}]}\r\n}'
    c = ca.load_contract(write(make_repo, text))
    assert c.positions["architecture.modules[0].name"] == (2, 40)
    check_all_positions(c)


def test_positions_duplicate_keys_last_wins(make_repo):
    text = (
        '{"architecture": {"modules": [{"name": "first", "name": "second", "files": [],'
        ' "provides": [{"signature": "old"}], "provides": [{"signature": "new", "name": "n"}]}]}}'
    )
    c = ca.load_contract(write(make_repo, text))
    m = c.modules[0]
    assert m.name == "second" and m.provides[0].signature == "new"
    pos = c.positions
    name_pos = pos["architecture.modules[0].name"]
    assert c.raw[name_pos[1]:].startswith('"second"')
    sig_pos = pos["architecture.modules[0].provides[0].signature"]
    assert c.raw[sig_pos[1]:].startswith('"new"')
    assert "architecture.modules[0].provides[0].name" in pos
    # 先出现的子树不残留
    assert not any(c.raw[col:].startswith('"old"') for _, col in pos.values())
    assert not any(c.raw[col:].startswith('"first"') for _, col in pos.values())
    check_all_positions(c)


def test_positions_duplicate_key_scalar_then_object(make_repo):
    text = '{"architecture": {"modules": []}, "contract_notes": "x", "contract_notes": ["y"]}'
    c = ca.load_contract(write(make_repo, text))
    assert [n.text for n in c.notes] == ["y"]
    assert list(c.positions) == ["contract_notes[0]"]


def test_scan_positions_direct():
    assert ca.scan_positions('"x"') == {"": (1, 0)}
    assert ca.scan_positions("[1, true, null, -2.5e3, []]") == {}
    assert ca.scan_positions('{"a": {}, "b": ["\\u00e9"]}') == {"b[0]": (1, 16)}
    with pytest.raises(ValueError):
        ca.scan_positions('{"a" 1}')


# ------------------------------------------- 归属 / 补扫 / 阻塞项（第 2 项）


def contract_of(*modules):
    """直接构造 Contract（不经文件），modules 是 (name, files) 对。"""
    return ca.Contract(
        raw="",
        modules=[ca.ContractModule(name=n, files=list(f)) for n, f in modules],
    )


@pytest.fixture
def scan_log(monkeypatch):
    """包装 ast_adapter.scan_files，记录被补扫的路径。"""
    calls: list[str] = []
    real = ast_adapter.scan_files

    def spy(root, rel_paths):
        calls.extend(rel_paths)
        return real(root, rel_paths)

    monkeypatch.setattr(ast_adapter, "scan_files", spy)
    return calls


def tools_repo(make_repo):
    repo = make_repo(
        {
            "tools/a.py": "def f(x):\n    return x\n",
            "tools/sub/a.py": "def g():\n    pass\n",
        }
    )
    os.symlink("a.py", repo / "tools" / "ln.py")
    return repo


SELECTED = ["tools/a.py", "tools/sub/a.py", "tools/ln.py", "tools/new.py"]

# 模式 -> (属于模块的路径, 补扫到的文件)
CONSISTENCY = {
    "tools/*.py": (
        ["tools/a.py", "tools/ln.py", "tools/new.py"],
        ["tools/a.py", "tools/ln.py"],
    ),
    "tools/**": (
        ["tools/a.py", "tools/ln.py", "tools/new.py", "tools/sub/a.py"],
        ["tools/a.py", "tools/ln.py", "tools/sub/a.py"],
    ),
    "tools/": (
        ["tools/a.py", "tools/ln.py", "tools/new.py", "tools/sub/a.py"],
        ["tools/a.py", "tools/ln.py", "tools/sub/a.py"],
    ),
    "tools/a.py": (["tools/a.py"], ["tools/a.py"]),
}


@need_symlink
@pytest.mark.parametrize("pattern", list(CONSISTENCY))
def test_ownership_unowned_and_rescan_agree(make_repo, scan_log, pattern):
    repo = tools_repo(make_repo)
    members, scanned = CONSISTENCY[pattern]
    contract = contract_of(("m", [pattern]), ("other", ["elsewhere/*.py"]))
    assert [m.name for m in ca.modules_for_files(repo, contract, SELECTED)] == ["m"]
    # 归属：每个路径单独判断，与期望成员一致
    for p in SELECTED:
        got = [m.name for m in ca.modules_for_files(repo, contract, [p])]
        assert got == (["m"] if p in members else []), p
    scan_log.clear()
    ev = ca.build_evidence(repo, contract, SELECTED, {})
    assert ev.module_names == ["m"]
    assert ev.unowned == sorted(set(SELECTED) - set(members))
    assert sorted(scan_log) == scanned
    assert not ev.missing


@need_symlink
def test_star_py_module_does_not_own_or_scan_nested(make_repo, scan_log):
    repo = tools_repo(make_repo)
    contract = contract_of(("m", ["tools/*.py"]))
    assert ca.modules_for_files(repo, contract, ["tools/sub/a.py"]) == []
    ev = ca.build_evidence(repo, contract, ["tools/sub/a.py"], {})
    assert ev.module_names == [] and ev.unowned == ["tools/sub/a.py"]
    assert "tools/sub/a.py" not in scan_log


def test_nonexistent_literal_and_new_glob_files_are_members_not_scanned(
    make_repo, scan_log
):
    repo = make_repo({"tools/a.py": ""})
    contract = contract_of(("lit", ["pkg/new.py"]), ("glob", ["tools/*.py"]))
    sel = ["pkg/new.py", "tools/new.py"]
    assert [m.name for m in ca.modules_for_files(repo, contract, sel)] == ["lit", "glob"]
    ev = ca.build_evidence(repo, contract, sel, {})
    assert ev.module_names == ["glob", "lit"] and ev.unowned == []
    assert "pkg/new.py" not in scan_log and "tools/new.py" not in scan_log
    assert ev.missing == []


def test_scans_already_given_are_not_rescanned(make_repo, scan_log):
    repo = make_repo({"tools/a.py": "def f(): pass\n", "tools/b.py": "x = 1\n"})
    given = ast_adapter.scan_files(repo, ["tools/a.py"])
    scan_log.clear()
    contract = contract_of(("m", ["tools/*.py"]))
    ca.build_evidence(repo, contract, ["tools/a.py"], given)
    assert scan_log == ["tools/b.py"]


def test_overlapping_modules_scan_each_file_once(make_repo, scan_log):
    repo = make_repo({"tools/a.py": "x = 1\n"})
    contract = contract_of(("m1", ["tools/*.py"]), ("m2", ["tools/**"]))
    ev = ca.build_evidence(repo, contract, ["tools/a.py"], {})
    assert ev.module_names == ["m1", "m2"]
    assert scan_log == ["tools/a.py"]


def test_none_contract_gives_fresh_empty_evidence(make_repo):
    repo = make_repo({})
    e1 = ca.build_evidence(repo, None, ["a.py"], {})
    e2 = ca.build_evidence(repo, None, ["a.py"], {})
    for e in (e1, e2):
        assert (e.facts, e.declared, e.rulings, e.missing, e.module_names, e.unowned) == (
            [], [], [], [], [], []
        )
    assert e1 is not e2 and e1.facts is not e2.facts
    e1.facts.append(None)
    assert e2.facts == []


@need_symlink
def test_module_pattern_through_escaping_symlink_blocks(make_repo):
    repo = make_repo({"a.py": ""})
    outside = repo.parent / "outside"
    outside.mkdir()
    os.symlink(outside, repo / "link_dir")
    contract = contract_of(("m", ["link_dir/*.py"]))
    ev = ca.build_evidence(repo, contract, ["a.py"], {})
    item = [x for x in ev.missing if x.key == "module_files:files:escape:0:m"]
    assert len(item) == 1 and item[0].blocking is True
    assert item[0].reason == "模块 m 的 files 展开时越出 root 或目录无法读取"
    assert str(repo) not in item[0].reason
    # files:empty 不另外产生
    assert [x.key for x in ev.missing] == ["module_files:files:escape:0:m"]


def test_module_dir_unreadable_blocks(make_repo, monkeypatch):
    repo = make_repo({"tools/a.py": ""})

    def boom(root, rel):
        raise OSError("denied")

    monkeypatch.setattr(scope, "list_dir", boom)
    contract = contract_of(("m", ["tools/*.py"]))
    ev = ca.build_evidence(repo, contract, ["tools/a.py"], {})
    assert [(x.key, x.blocking) for x in ev.missing] == [
        ("module_files:files:unreadable:0:m", True)
    ]
    # 展开失败时仍按 matches_any 判定归属
    assert ev.module_names == ["m"] and ev.unowned == []
    assert [m.name for m in ca.modules_for_files(repo, contract, ["tools/a.py"])] == ["m"]


def test_module_with_only_uncreated_files_has_no_blocker(make_repo):
    repo = make_repo({"a.py": ""})
    contract = contract_of(("m", ["new.py", "pkg/new2.py", "gone/*.py"]))
    ev = ca.build_evidence(repo, contract, ["new.py"], {})
    assert ev.missing == [] and ev.module_names == ["m"]


def test_invalid_files_expansion_does_not_raise(make_repo):
    repo = make_repo({"a.py": ""})
    # 手工构造的 Contract 可以含 resolve_files 拒绝的项（空模式）
    contract = contract_of(("m", ["a.py", "./"]))
    assert [m.name for m in ca.modules_for_files(repo, contract, ["a.py"])] == ["m"]
    ev = ca.build_evidence(repo, contract, ["a.py", "b.py"], {})
    assert ev.module_names == ["m"] and ev.unowned == ["b.py"] and ev.missing == []


@need_symlink
def test_rescan_swapped_to_outside_symlink_blocks_with_index(make_repo, monkeypatch):
    repo = make_repo({"tools/a.py": "x = 1\n", "tools/b.py": "y = 2\n"})
    secret = repo.parent / "secret.py"
    secret.write_text("z = 3\n")

    def hook(rel):
        if rel == "tools/b.py":
            os.unlink(repo / "tools" / "b.py")
            os.symlink(secret, repo / "tools" / "b.py")

    monkeypatch.setattr(scope, "_after_check_hook", hook)
    contract = contract_of(("m", ["tools/b.py", "tools/a.py"]))
    ev = ca.build_evidence(repo, contract, ["tools/a.py"], {})
    # exp.existing 升序为 [a.py, b.py]，b.py 的下标是 1
    assert [(x.key, x.blocking) for x in ev.missing] == [
        ("module_files:escape:m:1", True)
    ]
    assert str(repo) not in ev.missing[0].reason


def test_module_view_records_scannable_and_unscannable(make_repo):
    repo = make_repo(
        {
            "m/ok.py": "def f(): pass\nclass C:\n    def g(self): pass\n",
            "m/bad.py": "def (:\n",
            "m/notes.txt": "hi",
        }
    )
    contract = contract_of(("m", ["m/**"]))
    views, missing = ca._scanned_views(repo, contract, {})
    (view,) = views
    assert missing == {}
    assert view.py_files == ["m/bad.py", "m/ok.py"]
    assert view.unscannable == ["m/bad.py"]
    assert view.scannable == [
        ("m/ok.py", {"f": "function", "C": "class", "C.g": "function"})
    ]


def test_ordering_and_determinism(make_repo):
    repo = make_repo({"b/x.py": "", "a/y.py": ""})
    contract = contract_of(
        ("zeta", ["b/*.py"]), ("alpha", ["a/*.py"]), ("mid", ["nothing/*.py"])
    )
    sel = ["z.py", "b/x.py", "a/y.py", "c.py"]
    mods = ca.modules_for_files(repo, contract, sel)
    assert [m.name for m in mods] == ["zeta", "alpha"]  # 保持 contract 顺序
    ev1 = ca.build_evidence(repo, contract, sel, {})
    ev2 = ca.build_evidence(repo, contract, sel, {})
    assert ev1.module_names == ["alpha", "zeta"]
    assert ev1.unowned == ["c.py", "z.py"]
    assert ev1 == ev2
    assert (ev1.facts, ev1.declared, ev1.rulings) == ([], [], [])


# ------------------------- 声明符号 / 事实 / 裁决（第 3 项）


def contract_json(modules, notes=None, indent=2):
    data = {"architecture": {"modules": modules}}
    if notes is not None:
        data["contract_notes"] = notes
    return json.dumps(data, ensure_ascii=False, indent=indent)


def evidence_for(make_repo, files, modules, notes=None, selected=(), indent=2):
    files = dict(files)
    files["CONTRACT.json"] = contract_json(modules, notes, indent)
    repo = make_repo(files)
    contract = ca.load_contract(repo)
    return repo, contract, ca.build_evidence(repo, contract, list(selected), {})


def prov(name, sig, kind="函数", **extra):
    d = {"name": name, "kind": kind, "signature": sig}
    d.update(extra)
    return d


def check_trace(contract, fact):
    """按 ref 回查：解码值等于 text，positions 处是引号，src 行号等于该行。"""
    data = json.loads(contract.raw)
    assert lookup(data, fact.ref) == fact.text
    line, col = contract.positions[fact.ref]
    assert contract.raw.split("\n")[line - 1][col] == '"'
    assert fact.src == "CONTRACT.json:%d" % line
    assert fact.origin == "contract"


def test_declared_resolved_single_file(make_repo):
    _, _, ev = evidence_for(
        make_repo,
        {"m/a.py": "def f(x):\n    pass\n", "m/b.py": "def g(): pass\n"},
        [{"name": "m", "files": ["m/*.py"], "provides": [prov("f", "f(x)")]}],
    )
    (d,) = ev.declared
    assert (d.status, d.path, d.qualname) == ("resolved", "m/a.py", "f")
    assert d.entity == "m/a.py::f"
    assert d.label == "f" and d.module == "m"
    assert d.signature_fact.entity == d.entity
    assert ev.missing == []


def test_declared_ambiguous(make_repo):
    _, _, ev = evidence_for(
        make_repo,
        {"m/a.py": "def f(x): pass\n", "m/b.py": "def f(y): pass\n"},
        [{"name": "m", "files": ["m/*.py"], "provides": [prov("f", "f(x)")]}],
    )
    (d,) = ev.declared
    assert d.status == "ambiguous" and d.path is None
    assert d.entity == "module:m::f"
    assert [(x.key, x.blocking) for x in ev.missing] == [("ambiguous:m::f", False)]


def test_declared_no_code(make_repo):
    _, _, ev = evidence_for(
        make_repo,
        {"m/readme.txt": "x"},
        [
            {
                "name": "m",
                "files": ["m/readme.txt", "m/missing.py"],
                "provides": [prov("f", "f(x)")],
            },
            {"name": "empty", "files": [], "provides": [prov("g", "g()")]},
        ],
    )
    assert [(d.label, d.status, d.entity) for d in ev.declared] == [
        ("f", "no_code", "module:m::f"),
        ("g", "no_code", "module:empty::g"),
    ]
    assert ev.missing == []


def test_declared_unchecked(make_repo):
    _, _, ev = evidence_for(
        make_repo,
        {"m/a.py": "def f(x): pass\n"},
        [
            {
                "name": "m",
                "files": ["m/a.py"],
                "provides": [
                    prov("iface", "f(x)", kind="接口"),
                    prov("", "GET /api/x", kind="函数"),
                    prov("nokind", "f(x)", kind=""),
                ],
            }
        ],
    )
    got = [(d.label, d.status, d.path, d.qualname, d.entity) for d in ev.declared]
    assert got == [
        ("iface", "unchecked", None, "f", "module:m::f"),
        ("", "unchecked", None, None, "module:m::GET /api/x"),
        ("nokind", "unchecked", None, "f", "module:m::f"),
    ]


def test_declared_entity_uses_label_when_no_qualname(make_repo):
    _, _, ev = evidence_for(
        make_repo,
        {},
        [{"name": "m", "files": [], "provides": [prov("route", "  GET /x  ")]}],
    )
    assert ev.declared[0].entity == "module:m::route"


def test_declared_unscanned_not_unresolved(make_repo):
    _, _, ev = evidence_for(
        make_repo,
        {"m/ok.py": "def other(): pass\n", "m/bad.py": "def f(:\n"},
        [{"name": "m", "files": ["m/*.py"], "provides": [prov("f", "f(x)")]}],
    )
    (d,) = ev.declared
    assert d.status == "unscanned" and d.path is None
    assert d.entity == "module:m::f"
    assert [(x.key, x.blocking) for x in ev.missing] == [("unscanned:m::f", False)]


def test_declared_only_unscannable_py_file_is_unscanned(make_repo):
    _, _, ev = evidence_for(
        make_repo,
        {"m/bad.py": "def f(:\n"},
        [{"name": "m", "files": ["m/bad.py"], "provides": [prov("f", "f(x)")]}],
    )
    assert ev.declared[0].status == "unscanned"


def test_declared_found_elsewhere_despite_unscannable_is_resolved(make_repo):
    _, _, ev = evidence_for(
        make_repo,
        {"m/ok.py": "def f(x): pass\n", "m/bad.py": "def (:\n"},
        [{"name": "m", "files": ["m/*.py"], "provides": [prov("f", "f(x)")]}],
    )
    assert ev.declared[0].status == "resolved"
    assert ev.declared[0].path == "m/ok.py"
    assert ev.missing == []


def test_declared_unresolved(make_repo):
    _, _, ev = evidence_for(
        make_repo,
        {"m/a.py": "def other(): pass\n"},
        [{"name": "m", "files": ["m/a.py"], "provides": [prov("f", "f(x)")]}],
    )
    (d,) = ev.declared
    assert (d.status, d.path, d.entity) == ("unresolved", None, "module:m::f")
    assert ev.missing == []


def test_all_modules_processed_not_only_selected(make_repo):
    _, _, ev = evidence_for(
        make_repo,
        {"a/x.py": "def f(): pass\n", "b/y.py": "def g(): pass\n"},
        [
            {"name": "ma", "files": ["a/x.py"], "provides": [prov("f", "f()")]},
            {"name": "mb", "files": ["b/y.py"], "provides": [prov("g", "g()")]},
        ],
        selected=["a/x.py"],
    )
    assert ev.module_names == ["ma"]
    assert [(d.module, d.status) for d in ev.declared] == [
        ("ma", "resolved"),
        ("mb", "resolved"),
    ]


def test_same_method_name_in_two_classes_does_not_mix(make_repo):
    src = (
        "class A:\n    def login(self, u): pass\n"
        "class B:\n    def login(self, u, p): pass\n"
    )
    _, contract, ev = evidence_for(
        make_repo,
        {"m/s.py": src},
        [
            {
                "name": "m",
                "files": ["m/s.py"],
                "provides": [
                    prov("A.login", "A.login(u)", errors=["EA"]),
                    prov("B.login", "B.login(u, p)", errors=["EB"]),
                ],
            }
        ],
    )
    a, b = ev.declared
    assert (a.entity, b.entity) == ("m/s.py::A.login", "m/s.py::B.login")
    assert (a.path, b.path) == ("m/s.py", "m/s.py")
    assert a.signature_fact.ref != b.signature_fact.ref
    assert a.signature_fact.text == "A.login(u)"
    assert b.signature_fact.text == "B.login(u, p)"
    assert [f.text for f in a.error_facts] == ["EA"]
    assert [f.text for f in b.error_facts] == ["EB"]
    assert a.error_facts[0].entity == a.entity
    assert b.error_facts[0].entity == b.entity
    for f in ev.facts:
        check_trace(contract, f)


def test_class_kind_resolves(make_repo):
    _, _, ev = evidence_for(
        make_repo,
        {"m/a.py": "class Foo:\n    pass\n"},
        [{"name": "m", "files": ["m/a.py"], "provides": [prov("Foo", "Foo()", kind="类")]}],
    )
    assert ev.declared[0].entity == "m/a.py::Foo"


# 同一路径集、四种模式：Declared 状态与归属/补扫一致
# （tools/a.py 有 f，tools/ln.py 是它的链接，tools/sub/a.py 有 g）
DECLARED_BY_PATTERN = {
    "tools/*.py": ("unresolved", "ambiguous"),
    "tools/**": ("resolved", "ambiguous"),
    "tools/": ("resolved", "ambiguous"),
    "tools/a.py": ("unresolved", "resolved"),
}


@need_symlink
@pytest.mark.parametrize("pattern", list(DECLARED_BY_PATTERN))
def test_declared_consistent_with_ownership_and_scan(make_repo, scan_log, pattern):
    repo = tools_repo(make_repo)
    contract = contract_of(("m", [pattern]))
    base = "architecture.modules[0].provides[%d]"
    contract.modules[0].provides = [
        ca.ContractItem("函数", "g", "g()", path=base % 0),
        ca.ContractItem("函数", "f", "f(x)", path=base % 1),
    ]
    contract.positions = {
        base % 0 + ".signature": (3, 0),
        base % 1 + ".signature": (4, 0),
    }
    ev = ca.build_evidence(repo, contract, SELECTED, {})
    members, scanned = CONSISTENCY[pattern]
    assert sorted(set(scan_log)) == scanned
    g, f = ev.declared
    assert (g.status, f.status) == DECLARED_BY_PATTERN[pattern]
    if g.status == "resolved":
        assert g.path == "tools/sub/a.py" and "tools/sub/a.py" in scanned
    else:
        assert "tools/sub/a.py" not in scanned


def test_declared_star_py_not_resolved_by_nested_file(make_repo):
    repo = make_repo(
        {"tools/a.py": "def f(): pass\n", "tools/sub/a.py": "def g(): pass\n"}
    )
    contract = contract_of(("m", ["tools/*.py"]))
    contract.modules[0].provides = [
        ca.ContractItem("函数", "g", "g()", path="architecture.modules[0].provides[0]")
    ]
    contract.positions = {"architecture.modules[0].provides[0].signature": (1, 0)}
    ev = ca.build_evidence(repo, contract, ["tools/sub/a.py"], {})
    assert ev.declared[0].status == "unresolved"
    assert ev.unowned == ["tools/sub/a.py"]


# ----------------------------------------------------------------- 事实


def test_facts_order_origin_and_entities(make_repo):
    modules = [
        {
            "name": "m1",
            "files": ["m/a.py"],
            "provides": [
                prov("f", "f(x)", behavior="does f", errors=["E1", "E2"]),
                prov("g", "g()"),
            ],
            "uses": [
                {"ref": "ext.h", "signature": "h(a)"},
                {"signature": "k.run(a)"},
                {"signature": "  GET /api  "},
            ],
        },
        {"name": "m2", "files": ["m/b.py"], "provides": [prov("p", "p()", behavior="b")]},
    ]
    _, contract, ev = evidence_for(
        make_repo, {"m/a.py": "def f(x): pass\n", "m/b.py": "def p(): pass\n"}, modules
    )
    got = [(f.kind, f.entity, f.text, f.ref) for f in ev.facts]
    P = "architecture.modules[0].provides"
    U = "architecture.modules[0].uses"
    assert got == [
        ("contract_signature", "m/a.py::f", "f(x)", P + "[0].signature"),
        ("contract_behavior", "m/a.py::f", "does f", P + "[0].behavior"),
        ("contract_error", "m/a.py::f", "E1", P + "[0].errors[0]"),
        ("contract_error", "m/a.py::f", "E2", P + "[0].errors[1]"),
        ("contract_signature", "module:m1::g", "g()", P + "[1].signature"),
        ("contract_use", "module:m1::uses:ext.h", "h(a)", U + "[0].signature"),
        ("contract_use", "module:m1::uses:k.run", "k.run(a)", U + "[1].signature"),
        ("contract_use", "module:m1::uses:GET /api", "  GET /api  ", U + "[2].signature"),
        ("contract_signature", "m/b.py::p", "p()", "architecture.modules[1].provides[0].signature"),
        ("contract_behavior", "m/b.py::p", "b", "architecture.modules[1].provides[0].behavior"),
    ]
    for f in ev.facts:
        check_trace(contract, f)
    # Declared 只含 provides，按模块、项顺序；signature_fact 是对应事实
    assert [d.label for d in ev.declared] == ["f", "g", "p"]
    assert ev.declared[0].signature_fact == ev.facts[0]
    assert ev.declared[0].error_facts == ev.facts[2:4]


def test_empty_behavior_has_no_fact(make_repo):
    _, _, ev = evidence_for(
        make_repo, {}, [{"name": "m", "files": [], "provides": [prov("f", "f()", behavior="")]}]
    )
    assert [f.kind for f in ev.facts] == ["contract_signature"]


def test_facts_unordered_fields_identical_values_and_single_line(make_repo):
    text = (
        '{"contract_notes":["same"],"architecture":{"modules":['
        '{"files":[],"name":"m","provides":['
        '{"errors":["E","E"],"signature":"f(x)","name":"f","behavior":"same","kind":"函数"},'
        '{"signature":"f(x)","kind":"函数","errors":["E","E"],"behavior":"same","name":"f2"}'
        '],"uses":[{"signature":"f(x)","ref":"r"}]}]}}'
    )
    repo = make_repo({"CONTRACT.json": text})
    contract = ca.load_contract(repo)
    ev = ca.build_evidence(repo, contract, [], {})
    assert len(ev.facts) == 2 * 4 + 1
    positions = set()
    for f in ev.facts:
        check_trace(contract, f)
        assert f.src == "CONTRACT.json:1"
        positions.add(contract.positions[f.ref])
    assert len(positions) == len(ev.facts)  # 每条事实定位到各自字段
    check_trace(contract, ev.rulings[0].fact)
    assert ev.rulings[0].fact.ref == "contract_notes[0]"


def test_facts_escape_styles(make_repo):
    # 同一字符串：字面中文 / \uXXXX / \/ 转义
    text = (
        '{\n"architecture": {"modules": [{"name": "m", "files": [],\n'
        '"provides": [\n'
        '{"signature": "f()", "kind": "函数", "behavior": "路径 a/b 中文"},\n'
        '{"signature": "g()", "kind": "函数", "behavior": "\\u8def\\u5f84 a/b \\u4e2d\\u6587"},\n'
        '{"signature": "h()", "kind": "函数", "behavior": "路径 a\\/b \\u4e2d文"}\n'
        ']}]},\n"contract_notes": [{"text": "n\\u00e9\\n x"}, "\\/"]}\n'
    )
    repo = make_repo({"CONTRACT.json": text})
    contract = ca.load_contract(repo)
    ev = ca.build_evidence(repo, contract, [], {})
    behaviors = [f for f in ev.facts if f.kind == "contract_behavior"]
    assert len(behaviors) == 3
    assert {f.text for f in behaviors} == {"路径 a/b 中文"}
    assert [f.src for f in behaviors] == [
        "CONTRACT.json:4",
        "CONTRACT.json:5",
        "CONTRACT.json:6",
    ]
    for f in ev.facts + [r.fact for r in ev.rulings]:
        check_trace(contract, f)
    assert [r.fact.src for r in ev.rulings] == ["CONTRACT.json:8", "CONTRACT.json:8"]


def test_facts_after_multiline_values(make_repo):
    _, contract, ev = evidence_for(
        make_repo,
        {},
        [
            {
                "name": "m",
                "files": [],
                "provides": [
                    prov("f", "f()", behavior="a\nb\nc"),
                    prov("g", "g()", behavior="a\nb\nc", errors=["x\ny"]),
                ],
            }
        ],
    )
    assert len(ev.facts) == 5
    for f in ev.facts:
        check_trace(contract, f)
    lines = [int(f.src.split(":")[1]) for f in ev.facts]
    assert lines == sorted(lines) and len(set(lines)) == len(lines)


# --------------------------------------------------------------- 裁决


def test_rulings_entity_src_ref(make_repo):
    notes = ["plain note", {"text": "obj note", "symbol": "f"}, {"text": "obj2"}]
    _, contract, ev = evidence_for(
        make_repo, {}, [{"name": "m", "files": []}], notes=notes
    )
    assert [r.index for r in ev.rulings] == [0, 1, 2]
    assert [r.symbol for r in ev.rulings] == [None, "f", None]
    assert [r.fact.ref for r in ev.rulings] == [
        "contract_notes[0]",
        "contract_notes[1].text",
        "contract_notes[2].text",
    ]
    assert [r.fact.entity for r in ev.rulings] == [
        "CONTRACT.json::note[0]",
        "CONTRACT.json::note[1]",
        "CONTRACT.json::note[2]",
    ]
    assert [r.fact.text for r in ev.rulings] == ["plain note", "obj note", "obj2"]
    for r in ev.rulings:
        assert r.fact.kind == "note" and r.fact.origin == "contract"
        check_trace(contract, r.fact)
    assert ev.facts == []  # note 不进 facts


def test_no_notes_no_rulings(make_repo):
    _, _, ev = evidence_for(make_repo, {}, [{"name": "m", "files": []}])
    assert ev.rulings == []


def test_missing_merges_blocking_and_soft_sorted(make_repo):
    repo = make_repo(
        {
            "m/a.py": "def f(): pass\n",
            "m/b.py": "def f(): pass\n",
            "n/bad.py": "def (:\n",
        }
    )
    os.symlink(str(repo.parent), str(repo / "out_link"))
    modules = [
        {"name": "m", "files": ["m/a.py", "m/b.py"], "provides": [prov("f", "f()")]},
        {"name": "n", "files": ["n/bad.py"], "provides": [prov("z", "z()")]},
        {"name": "esc", "files": ["out_link/*.py"], "provides": []},
    ]
    (repo / "CONTRACT.json").write_text(contract_json(modules), encoding="utf-8")
    contract = ca.load_contract(repo)
    ev = ca.build_evidence(repo, contract, [], {})
    keys = [m.key for m in ev.missing]
    assert keys == sorted(keys)
    assert "ambiguous:m::f" in keys and "unscanned:n::z" in keys
    assert "module_files:files:escape:0:esc" in keys
    blocking = {m.key: m.blocking for m in ev.missing}
    assert blocking["ambiguous:m::f"] is False
    assert blocking["module_files:files:escape:0:esc"] is True


def test_build_evidence_deterministic_with_facts(make_repo):
    repo, contract, ev1 = evidence_for(
        make_repo,
        {"m/a.py": "def f(x): pass\n", "m/b.py": "def f(x): pass\n"},
        [
            {
                "name": "m",
                "files": ["m/*.py"],
                "provides": [prov("f", "f(x)", behavior="b", errors=["E"])],
                "uses": [{"ref": "r", "signature": "r()"}],
            }
        ],
        notes=["n", {"text": "t"}],
        selected=["m/a.py", "x.py"],
    )
    ev2 = ca.build_evidence(repo, contract, ["m/a.py", "x.py"], {})
    assert ev1 == ev2
    assert ev1.facts and ev1.declared and ev1.rulings and ev1.missing
