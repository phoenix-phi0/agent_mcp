from __future__ import annotations

import json

from task_prompt import contract_adapter
from tests.helpers import FactBlock, fact_traceable, parse_last_line


def _ast_block(src: str, text: str) -> FactBlock:
    return FactBlock(
        origin="ast",
        kind="signature",
        entity="a.py::f",
        src=src,
        length=len(text),
        text=text,
    )


def _contract_block(src: str, text: str) -> FactBlock:
    return FactBlock(
        origin="contract",
        kind="contract_signature",
        entity="a.py::f",
        src=src,
        length=len(text),
        text=text,
    )


PRETTY_CONTRACT = json.dumps(
    {
        "architecture": {
            "modules": [
                {"name": "m", "files": ["a.py"], "provides": [{"signature": "f(a)"}]}
            ]
        }
    },
    indent=2,
    ensure_ascii=False,
)

ESCAPED_CONTRACT = (
    "{\n"
    '  "architecture": {\n'
    '    "modules": [\n'
    "      {\n"
    '        "name": "m",\n'
    '        "files": ["a.py"],\n'
    '        "provides": [\n'
    "          {\n"
    '            "signature": "f(a, b=\\"x\\")"\n'
    "          }\n"
    "        ]\n"
    "      }\n"
    "    ]\n"
    "  }\n"
    "}\n"
)

UNICODE_ESCAPED_CONTRACT = ESCAPED_CONTRACT.replace(
    'f(a, b=\\"x\\")', "f(\\u0061, b)"
)

SAME_LINE_CONTRACT = (
    "{\n"
    '  "architecture": {\n'
    '    "modules": [\n'
    "      {\n"
    '        "name": "m",\n'
    '        "files": ["a.py"],\n'
    '        "provides": [{"signature": "f(a)", "behavior": "f(a)"}]\n'
    "      }\n"
    "    ]\n"
    "  }\n"
    "}\n"
)


# ---------------------------------------------------------- parse_last_line


def test_parse_last_line_takes_last_nonempty_line():
    assert parse_last_line('noise\n{"a": 1}\n') == {"a": 1}


def test_parse_last_line_ignores_trailing_blank_lines():
    assert parse_last_line('noise\n{"a": 2}\n\n\n') == {"a": 2}


# ------------------------------------------------------- fact_traceable (ast)


def test_ast_fact_on_its_own_line_is_traceable(make_repo):
    repo = make_repo({"a.py": "x = 1\ndef f(a):\n    pass\n"})
    assert fact_traceable(repo, _ast_block("a.py:2", "def f(a):")) is True


def test_ast_fact_on_wrong_line_is_not_traceable(make_repo):
    # 文本只出现在第 2 行，第 1 行的起点里没有它，不能从第 1 行往后搜到。
    repo = make_repo({"a.py": "x = 1\ndef f(a):\n    pass\n"})
    assert fact_traceable(repo, _ast_block("a.py:1", "def f(a):")) is False


def test_ast_crlf_and_single_cr_line_endings(make_repo):
    repo = make_repo({"crlf.py": "x\r\ndef f():\r\n", "cr.py": "x\rdef f():\r"})
    assert fact_traceable(repo, _ast_block("crlf.py:2", "def f():")) is True
    assert fact_traceable(repo, _ast_block("cr.py:2", "def f():")) is True


def test_ast_multiline_text_starting_on_src_line(make_repo):
    repo = make_repo({"a.py": "x = 1\ndef f(\n    a):\n    pass\n"})
    text = "def f(\n    a):"
    assert fact_traceable(repo, _ast_block("a.py:2", text)) is True


def test_ast_multiline_text_starting_on_previous_line_is_rejected(make_repo):
    repo = make_repo({"a.py": "x = 1\ndef f(\n    a):\n    pass\n"})
    text = "def f(\n    a):"
    assert fact_traceable(repo, _ast_block("a.py:1", text)) is False


def test_ast_line_out_of_range_is_false(make_repo):
    repo = make_repo({"a.py": "def f(a):\n"})
    assert fact_traceable(repo, _ast_block("a.py:99", "def f(a):")) is False


def test_ast_bom_is_stripped_before_line_search(make_repo):
    repo = make_repo({"a.py": "﻿def f(a):\n"})
    assert fact_traceable(repo, _ast_block("a.py:1", "def f(a):")) is True


# ------------------------------------------------- fact_traceable (contract)


def test_contract_field_matches_by_position_and_value(make_repo):
    repo = make_repo({"CONTRACT.json": PRETTY_CONTRACT, "a.py": "def f(a):\n"})
    c = contract_adapter.load_contract(repo)
    line, _col = c.positions["architecture.modules[0].provides[0].signature"]
    src = "CONTRACT.json:%d" % line
    assert fact_traceable(repo, _contract_block(src, "f(a)")) is True
    assert fact_traceable(repo, _contract_block(src, "g(a)")) is False


def test_contract_wrong_line_is_false(make_repo):
    repo = make_repo({"CONTRACT.json": PRETTY_CONTRACT, "a.py": "def f(a):\n"})
    c = contract_adapter.load_contract(repo)
    line, _col = c.positions["architecture.modules[0].provides[0].signature"]
    assert fact_traceable(repo, _contract_block("CONTRACT.json:%d" % (line - 1), "f(a)")) is False


def test_contract_escaped_field_compares_decoded_value(make_repo):
    repo = make_repo({"CONTRACT.json": ESCAPED_CONTRACT, "a.py": "def f(a):\n"})
    c = contract_adapter.load_contract(repo)
    line, _col = c.positions["architecture.modules[0].provides[0].signature"]
    src = "CONTRACT.json:%d" % line
    # 解码后的值（JSON 里的 \" 已还原成 "）
    assert fact_traceable(repo, _contract_block(src, 'f(a, b="x")')) is True
    # 带反斜杠的字面量原文不是解码值
    assert fact_traceable(repo, _contract_block(src, 'f(a, b=\\"x\\")')) is False


def test_contract_unicode_escaped_field_compares_decoded_value(make_repo):
    repo = make_repo({"CONTRACT.json": UNICODE_ESCAPED_CONTRACT, "a.py": "def f(a):\n"})
    c = contract_adapter.load_contract(repo)
    line, _col = c.positions["architecture.modules[0].provides[0].signature"]
    src = "CONTRACT.json:%d" % line
    assert fact_traceable(repo, _contract_block(src, "f(a, b)")) is True
    assert fact_traceable(repo, _contract_block(src, "f(\\u0061, b)")) is False


def test_contract_two_fields_on_same_line_with_same_value(make_repo):
    repo = make_repo({"CONTRACT.json": SAME_LINE_CONTRACT, "a.py": "def f(a):\n"})
    c = contract_adapter.load_contract(repo)
    sig_line, _ = c.positions["architecture.modules[0].provides[0].signature"]
    beh_line, _ = c.positions["architecture.modules[0].provides[0].behavior"]
    assert sig_line == beh_line
    assert fact_traceable(repo, _contract_block("CONTRACT.json:%d" % sig_line, "f(a)")) is True


def test_contract_missing_file_is_false(make_repo):
    repo = make_repo({"a.py": "def f(a):\n"})
    assert fact_traceable(repo, _contract_block("CONTRACT.json:1", "f(a)")) is False
