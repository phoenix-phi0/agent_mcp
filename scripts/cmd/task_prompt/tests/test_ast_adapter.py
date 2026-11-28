from __future__ import annotations

import os

import pytest

from task_prompt import ast_adapter, scope
from task_prompt.ast_adapter import (FileScan, KIND_ORDER, LineTable,
                                     code_symbols, header_text, scan_files)
from task_prompt.models import entity_id

need_symlink = pytest.mark.skipif(
    not hasattr(os, "symlink"), reason="platform has no os.symlink"
)

SAMPLE = '''import os


def top(a, b=1):
    return a


class Foo:
    def bar(self, x):
        def inner():
            pass
        return x

    class Inner:
        def m(self):
            pass


async def co(y):
    return y
'''


def _sigs(scan):
    return {f.entity: f for f in scan.facts if f.kind == "signature"}


def _one(make_repo, source, name="a.py"):
    repo = make_repo({name: source})
    return scan_files(repo, [name])[name]


def _origin_in_line(raw, fact):
    """text 的起点必须落在 src 那一行内（不转换换行的原文）。"""
    lineno = int(fact.src.rsplit(":", 1)[1])
    table = LineTable(raw)
    start, end = table.starts[lineno - 1], table.ends[lineno - 1]
    return any(raw.startswith(fact.text, k) for k in range(start, end + 1))


# ---------- 1) symbols 与 signature 事实 ----------

def test_symbols_and_signature_facts(make_repo):
    scan = _one(make_repo, SAMPLE)
    assert scan.error is None
    assert scan.path == "a.py"
    assert scan.symbols == {
        "top": "function", "Foo": "class", "Foo.bar": "function",
        "Foo.Inner": "class", "Foo.Inner.m": "function", "co": "function",
    }
    sigs = _sigs(scan)
    assert set(sigs) == {entity_id("a.py", q) for q in scan.symbols}
    assert sigs["a.py::top"].src == "a.py:4"
    assert sigs["a.py::top"].text == "def top(a, b=1):"
    assert sigs["a.py::Foo"].src == "a.py:8"
    assert sigs["a.py::Foo"].text == "class Foo:"
    assert sigs["a.py::Foo.bar"].src == "a.py:9"
    assert sigs["a.py::Foo.Inner.m"].src == "a.py:15"
    assert sigs["a.py::co"].text == "async def co(y):"
    assert sigs["a.py::co"].src == "a.py:19"
    for f in scan.facts:
        assert f.origin == "ast"
        assert _origin_in_line(SAMPLE, f)
    # SAMPLE 顶部有 import os：第 2 项起 scan.facts 里除 signature 外还有 import
    assert {f.kind for f in scan.facts} == {"signature", "import"}


def test_nested_function_not_collected(make_repo):
    scan = _one(make_repo, SAMPLE)
    assert not any("inner" in q for q in scan.symbols)


def test_only_top_level_statements_collected(make_repo):
    src = "if True:\n    def cond():\n        pass\n\ndef real():\n    pass\n"
    scan = _one(make_repo, src)
    assert scan.symbols == {"real": "function"}


def test_facts_sorted_by_line(make_repo):
    scan = _one(make_repo, SAMPLE)
    lines = [int(f.src.rsplit(":", 1)[1]) for f in scan.facts]
    assert lines == sorted(lines)
    assert KIND_ORDER == ("signature", "docstring", "example", "raise", "import")


# ---------- 2) 头部表驱动 ----------

HEADER_CASES = [
    ("@deco\ndef f(x):\n    pass\n", "def f(x):"),
    ("@a.b(1)\n@c\nclass K(Base):\n    pass\n", "class K(Base):"),
    ('def f(x: Dict[str, int] = {"a": ":#"}) -> List[int]:\n    pass\n',
     'def f(x: Dict[str, int] = {"a": ":#"}) -> List[int]:'),
    ("def f(): return 1\n", "def f():"),
    ("async def f(a):\n    pass\n", "async def f(a):"),
    ("def f(a, b=lambda: 1) -> int:  # c: d\n    pass\n",
     "def f(a, b=lambda: 1) -> int:"),
    ("def f(a='it\\'s:', b=r'\\'x:') -> int:\n    pass\n",
     "def f(a='it\\'s:', b=r'\\'x:') -> int:"),
    ("def f(a='''x:\ny:''', b=b'#') -> int:\n    pass\n",
     "def f(a='''x:\ny:''', b=b'#') -> int:"),
    ('def f(a=f"{1}:", b=rb"\\"") :\n    pass\n', 'def f(a=f"{1}:", b=rb"\\"") :'),
    ("s = '中文'\ndef f(x):\n    pass\n", "def f(x):"),
    ("s = '中文'; t = 1\nclass A: pass\n", "class A:"),
]


@pytest.mark.parametrize("source,expected", HEADER_CASES)
def test_header_table(make_repo, source, expected):
    scan = _one(make_repo, source)
    assert scan.error is None
    first = scan.facts[0]
    assert first.text == expected
    assert _origin_in_line(source, first)


def test_non_ascii_same_line_before_def(make_repo):
    src = "s = '中文'; x = 1\nclass Z(object): pass\n"
    scan = _one(make_repo, src)
    assert _sigs(scan)["a.py::Z"].text == "class Z(object):"
    # 非 ASCII 同一行上的 def 起点（分号后）
    src2 = "if 1: s = '中文'\nclass Q:\n    def m(self, é=1): return 'é'\n"
    scan2 = _one(make_repo, src2, "b.py")
    assert _sigs(scan2)["b.py::Q.m"].text == "def m(self, é=1):"


@pytest.mark.parametrize("nl", ["\n", "\r\n", "\r"])
def test_multiline_header_keeps_newlines(make_repo, nl):
    src = nl.join([
        "x = 1",
        "def f(a,",
        "      b: int = 2,",
        "      ) -> None:",
        "    pass",
        "",
    ])
    scan = _one(make_repo, src)
    assert scan.error is None
    fact = scan.facts[0]
    expected = nl.join(["def f(a,", "      b: int = 2,", "      ) -> None:"])
    assert fact.text == expected
    assert fact.src == "a.py:2"
    assert _origin_in_line(src, fact)


def test_header_text_direct():
    text = "def f(a): return ':'\n"
    assert header_text(text, 0) == "def f(a):"
    text2 = "xx\ndef f(a=1):  # c:\n"
    assert header_text(text2, 3) == "def f(a=1):"


def test_line_table_offsets():
    table = LineTable("a\r\nb\rc\nd")
    assert table.starts == [0, 3, 5, 7]
    assert table.line_of(0) == 1
    assert table.line_of(3) == 2
    assert table.line_of(5) == 3
    assert table.line_of(7) == 4
    t2 = LineTable("s='中文'; def\n")
    # s=' 占 3 字节，中文各 3 字节
    assert t2.offset_of(1, 3) == 3
    assert t2.offset_of(1, 9) == 5
    t3 = LineTable("ab\n中x\n")
    assert t3.offset_of(2, 3) == 3 + 1
    assert t3.offset_of(2, 4) == 3 + 2


# ---------- 3) 重名方法 ----------

def test_same_method_name_in_two_classes(make_repo):
    src = "class A:\n    def login(self): pass\n\nclass B:\n    def login(self): pass\n"
    scan = _one(make_repo, src)
    sigs = _sigs(scan)
    assert sigs["a.py::A.login"].src == "a.py:2"
    assert sigs["a.py::B.login"].src == "a.py:5"
    assert {"A.login", "B.login"} <= set(scan.symbols)


# ---------- 4) error 分类 ----------

def test_error_classification(make_repo, tmp_path, monkeypatch):
    repo = make_repo({
        "x.txt": "hi\n",
        "bad.py": "def (:\n",
        "nul.py": "x = 1\x00\n",
        "ok.py": "def f(): pass\n",
    })
    (repo / "bin.py").write_bytes(b"\xff\xfe\x00\x80abc")
    (repo / "dir.py").mkdir()
    res = scan_files(repo, ["x.txt", "missing.py", "bad.py", "nul.py", "bin.py",
                            "dir.py", "ok.py"])
    assert res["x.txt"].error == "not_python"
    assert res["missing.py"].error == "not_found"
    assert res["bad.py"].error == "syntax_error"
    assert res["nul.py"].error == "syntax_error"
    assert res["bin.py"].error == "decode_error"
    assert res["dir.py"].error == "read_error"
    assert res["ok.py"].error is None
    for k, v in res.items():
        if v.error is not None:
            assert v.facts == [] and v.symbols == {}

    def boom(root, rel):
        raise OSError("unsupported")

    monkeypatch.setattr(scope, "read_text_raw", boom)
    assert scan_files(repo, ["ok.py"])["ok.py"].error == "read_error"


@need_symlink
def test_outside_root_symlink(make_repo, tmp_path):
    repo = make_repo({"ok.py": "x = 1\n"})
    outside = tmp_path / "outside.py"
    outside.write_text("def g(): pass\n")
    os.symlink(str(outside), str(repo / "link.py"))
    res = scan_files(repo, ["link.py"])
    assert res["link.py"].error == "outside_root"
    assert res["link.py"].facts == [] and res["link.py"].symbols == {}


@need_symlink
def test_dangling_symlink_is_not_not_found(make_repo, tmp_path):
    repo = make_repo({"ok.py": "x = 1\n"})
    os.symlink(str(tmp_path / "nowhere.py"), str(repo / "dang.py"))
    res = scan_files(repo, ["dang.py"])
    assert res["dang.py"].error not in (None, "not_found")


def test_value_error_from_reader_is_outside_root(make_repo, monkeypatch):
    repo = make_repo({"ok.py": "x = 1\n"})

    def boom(root, rel):
        raise ValueError("escape")

    monkeypatch.setattr(scope, "read_text_raw", boom)
    assert scan_files(repo, ["ok.py"])["ok.py"].error == "outside_root"


def test_dotdot_outside_root(make_repo, tmp_path):
    repo = make_repo({"ok.py": "x = 1\n"})
    (tmp_path / "up.py").write_text("x = 1\n")
    assert scan_files(repo, ["../up.py"])["../up.py"].error == "outside_root"


def test_non_string_path_does_not_raise(make_repo):
    repo = make_repo({"a.py": "x = 1\n"})
    assert list(scan_files(repo, [["a.py"], None, "a.py"])) == ["a.py"]


def test_keys_sorted_and_equal_to_input(make_repo):
    repo = make_repo({"b.py": "x = 1\n", "a.py": "x = 1\n"})
    res = scan_files(repo, ["b.py", "z.py", "a.py"])
    assert list(res) == ["a.py", "b.py", "z.py"]
    assert scan_files(repo, []) == {}


# ---------- 5) BOM ----------

def test_bom_file_parses(make_repo):
    src = "\ufeffdef f(x):\n    pass\n"
    scan = _one(make_repo, src)
    assert scan.error is None
    assert scan.facts[0].text == "def f(x):"
    assert scan.facts[0].src == "a.py:1"


# ---------- 6) code_symbols ----------

def test_code_symbols(make_repo):
    repo = make_repo({"b.py": SAMPLE, "a.py": "def z(): pass\n", "x.txt": "", "bad.py": "def (:\n"})
    scans = scan_files(repo, ["b.py", "a.py", "x.txt", "bad.py", "none.py"])
    syms = code_symbols(scans)
    entities = [s.entity for s in syms]
    assert entities == sorted(entities)
    expected = {entity_id(p, q) for p in ("a.py", "b.py") for q in scans[p].symbols}
    assert set(entities) == expected and len(entities) == len(expected)
    by = {s.entity: s for s in syms}
    assert by["b.py::Foo"].kind == "class"
    assert by["b.py::Foo.bar"].kind == "function"
    assert by["b.py::Foo"].path == "b.py"
    assert by["b.py::Foo"].qualname == "Foo"
    for s in syms:
        assert s.signature is not None
        assert s.signature.kind == "signature" and s.signature.entity == s.entity
    assert not any(s.path in ("x.txt", "bad.py", "none.py") for s in syms)


def test_code_symbols_signature_none_when_missing():
    scan = FileScan("a.py", [], {"f": "function"}, None)
    syms = code_symbols({"a.py": scan})
    assert len(syms) == 1 and syms[0].signature is None


def test_code_symbols_empty():
    assert code_symbols({}) == []


# ---------- 7) 确定性与换行 ----------

def test_deterministic(make_repo):
    repo = make_repo({"a.py": SAMPLE})
    assert scan_files(repo, ["a.py"]) == scan_files(repo, ["a.py"])


@pytest.mark.parametrize("nl", ["\r\n", "\r"])
def test_crlf_same_line_numbers_as_lf(make_repo, nl):
    lf = scan_files(make_repo({"a.py": SAMPLE}), ["a.py"])["a.py"]
    other_src = SAMPLE.replace("\n", nl)
    other = _one_in_new_repo(make_repo, other_src)
    assert other.symbols == lf.symbols
    assert [(f.entity, f.src) for f in other.facts] == [(f.entity, f.src) for f in lf.facts]
    for f in other.facts:
        assert _origin_in_line(other_src, f)


def _one_in_new_repo(make_repo, source):
    # make_repo 每个测试内只能建一个 repo 目录（同一路径），这里直接复用并覆盖文件
    repo = make_repo({"a.py": source})
    return scan_files(repo, ["a.py"])["a.py"]


def test_module_attribute_used_for_reader(make_repo, monkeypatch):
    repo = make_repo({"a.py": "def f(): pass\n"})
    calls = []
    real = ast_adapter.scope.read_text_raw

    def spy(root, rel):
        calls.append(rel)
        return real(root, rel)

    monkeypatch.setattr(scope, "read_text_raw", spy)
    scan_files(repo, ["a.py"])
    assert calls == ["a.py"]


# ---------- 第 2 项：import / docstring / example / raise ----------

FACT_SRC = '''"""mod doc"""
import os
from a import (b,
               c)


def top(x):
    """Top doc.

    >>> top(1)
    1
    >>> top(
    ...     2)
    2

    done
    """
    import json
    if x:
        raise ValueError("bad")
    try:
        pass
    except Exception:
        raise


class K:
    """K doc"""
    import sys

    def m(self):
        def inner():
            import re
            raise KeyError
        for i in range(2):
            raise RuntimeError(
                "multi")
        return inner
'''

MOD = "a.py::<module>"
# （行号, kind, entity, text），text 里的 \n 在换行变体里替换成对应换行符
FACT_EXPECTED = [
    (2, "import", MOD, "import os"),
    (3, "import", MOD, "from a import (b,\n               c)"),
    (7, "signature", "a.py::top", "def top(x):"),
    (8, "docstring", "a.py::top",
     '"""Top doc.\n\n    >>> top(1)\n    1\n    >>> top(\n    ...     2)\n    2\n\n'
     '    done\n    """'),
    (10, "example", "a.py::top", ">>> top(1)\n    1"),
    (12, "example", "a.py::top", ">>> top(\n    ...     2)\n    2"),
    (18, "import", "a.py::top", "import json"),
    (20, "raise", "a.py::top", 'raise ValueError("bad")'),
    (24, "raise", "a.py::top", "raise"),
    (27, "signature", "a.py::K", "class K:"),
    (28, "docstring", "a.py::K", '"""K doc"""'),
    (29, "import", "a.py::K", "import sys"),
    (31, "signature", "a.py::K.m", "def m(self):"),
    (33, "import", "a.py::K.m", "import re"),
    (36, "raise", "a.py::K.m", 'raise RuntimeError(\n                "multi")'),
]


def _triples(scan):
    return [(int(f.src.rsplit(":", 1)[1]), f.kind, f.entity, f.text)
            for f in scan.facts]


def _assert_traceable(raw, scan):
    """通用回查：按 \\n/\\r\\n/\\r 建行起点，text 必须从 src 行内某偏移处原样开始。"""
    import re
    starts = [0] + [m.end() for m in re.finditer(r"\r\n|\r|\n", raw)]
    for f in scan.facts:
        assert f.origin == "ast"
        line = int(f.src.rsplit(":", 1)[1])
        lo = starts[line - 1]
        hi = starts[line] if line < len(starts) else len(raw)
        line_text = raw[lo:hi].rstrip("\r\n")
        offsets = [k for k in range(len(line_text) + 1)
                   if raw.startswith(f.text, lo + k)]
        assert offsets, (f.kind, f.src, f.text)
        assert f.text == f.text.lstrip()


@pytest.mark.parametrize("nl", ["\n", "\r\n", "\r"])
def test_facts_kinds_entities_lines_and_traceback(make_repo, nl):
    src = FACT_SRC.replace("\n", nl)
    scan = _one(make_repo, src)
    assert scan.error is None
    expected = [(l, k, e, t.replace("\n", nl)) for l, k, e, t in FACT_EXPECTED]
    assert _triples(scan) == expected
    _assert_traceable(src, scan)


def test_symbols_unchanged_by_new_facts(make_repo):
    scan = _one(make_repo, FACT_SRC)
    assert scan.symbols == {"top": "function", "K": "class", "K.m": "function"}


def test_facts_sorted_by_line_then_kind_order(make_repo):
    src = 'def f(): "doc >>> x"; import os; raise E\n'
    scan = _one(make_repo, src)
    kinds = [f.kind for f in scan.facts]
    assert kinds == ["signature", "docstring", "example", "raise", "import"]
    assert all(f.src == "a.py:1" for f in scan.facts)


# ---------- import 归属 ----------

IMPORT_SRC = '''import a0
if True:
    import a1
else:
    import a2
try:
    import a3
except ImportError:
    import a4
finally:
    import a5
with open("x") as fh:
    import a6


def f():
    import b1
    def g():
        import b2
        class Hidden:
            import b3
    return g


class C:
    import c1

    class D:
        import d1

        def n(self):
            import d2

    async def am(self):
        import c2


if True:
    def not_collected():
        import m1
'''


def test_import_owner_levels(make_repo):
    scan = _one(make_repo, IMPORT_SRC)
    owner = {f.text: f.entity for f in scan.facts if f.kind == "import"}
    mod = "a.py::<module>"
    assert owner == {
        "import a0": mod, "import a1": mod, "import a2": mod, "import a3": mod,
        "import a4": mod, "import a5": mod, "import a6": mod,
        "import b1": "a.py::f", "import b2": "a.py::f", "import b3": "a.py::f",
        "import c1": "a.py::C", "import d1": "a.py::C.D",
        "import d2": "a.py::C.D.n", "import c2": "a.py::C.am",
        "import m1": mod,
    }
    # 同一语句只出一条
    assert len([f for f in scan.facts if f.kind == "import"]) == 15
    lines = IMPORT_SRC.split("\n")
    for f in scan.facts:
        if f.kind == "import":
            assert lines[int(f.src.rsplit(":", 1)[1]) - 1].strip() == f.text
    assert set(scan.symbols) == {"f", "C", "C.D", "C.D.n", "C.am"}


def test_import_from_and_alias_text(make_repo):
    src = "from . import x as y, z\nimport os.path as p, sys\n"
    scan = _one(make_repo, src)
    assert [(f.kind, f.text, f.src) for f in scan.facts] == [
        ("import", "from . import x as y, z", "a.py:1"),
        ("import", "import os.path as p, sys", "a.py:2"),
    ]


# ---------- docstring / raise 不串 ----------

def test_same_method_name_docstring_and_raise_not_mixed(make_repo):
    src = (
        "class A:\n"
        "    def login(self):\n"
        '        """A doc"""\n'
        "        raise AError\n"
        "\n"
        "class B:\n"
        "    def login(self):\n"
        '        """B doc"""\n'
        "        raise BError\n"
    )
    scan = _one(make_repo, src)
    got = {(f.kind, f.entity): (f.text, f.src) for f in scan.facts
           if f.kind in ("docstring", "raise")}
    assert got == {
        ("docstring", "a.py::A.login"): ('"""A doc"""', "a.py:3"),
        ("raise", "a.py::A.login"): ("raise AError", "a.py:4"),
        ("docstring", "a.py::B.login"): ('"""B doc"""', "a.py:8"),
        ("raise", "a.py::B.login"): ("raise BError", "a.py:9"),
    }


def test_nested_function_raise_not_counted_for_outer(make_repo):
    src = (
        "def outer():\n"
        "    def inner():\n"
        "        raise A\n"
        "    f = lambda: 1\n"
        "    class K:\n"
        "        def z(self):\n"
        "            raise B\n"
        "    return inner\n"
    )
    scan = _one(make_repo, src)
    assert [f for f in scan.facts if f.kind == "raise"] == []


def test_raise_inside_blocks_and_bare_raise(make_repo):
    src = (
        "def f(xs):\n"
        "    for x in xs:\n"
        "        while x:\n"
        "            with open(x):\n"
        "                if x:\n"
        "                    raise V(x)\n"
        "    try:\n"
        "        pass\n"
        "    except E:\n"
        "        raise\n"
        "    else:\n"
        "        raise R from None\n"
        "    finally:\n"
        "        raise F\n"
    )
    scan = _one(make_repo, src)
    got = [(f.src, f.text) for f in scan.facts if f.kind == "raise"]
    assert got == [("a.py:6", "raise V(x)"), ("a.py:10", "raise"),
                   ("a.py:12", "raise R from None"), ("a.py:14", "raise F")]
    assert all(f.entity == "a.py::f" for f in scan.facts if f.kind == "raise")


def test_class_body_raise_not_emitted(make_repo):
    src = "class K:\n    if True:\n        raise X\n"
    scan = _one(make_repo, src)
    assert [f for f in scan.facts if f.kind == "raise"] == []


def test_async_function_raise_and_docstring(make_repo):
    src = 'async def f():\n    """d"""\n    raise E\n'
    scan = _one(make_repo, src)
    assert [(f.kind, f.entity) for f in scan.facts] == [
        ("signature", "a.py::f"), ("docstring", "a.py::f"), ("raise", "a.py::f")]


# ---------- docstring 存在条件 ----------

def test_no_docstring_no_fact(make_repo):
    src = (
        "def a():\n    return 1\n\n"
        "def b():\n    1\n\n"
        "def c():\n    x = 'str'\n\n"
        "def d():\n    pass\n    'late string'\n\n"
        "def e():\n    f'{1}'\n\n"
        "def g():\n    b'bytes'\n\n"
        "class K:\n    x = 1\n"
    )
    scan = _one(make_repo, src)
    assert [f for f in scan.facts if f.kind in ("docstring", "example")] == []


def test_docstring_variants_text(make_repo):
    src = (
        "def a():\n    r'''raw \\d'''\n\n"
        "def b(): 'one' 'two'\n\n"
        "class K:\n    '''doc\n    line'''\n"
    )
    scan = _one(make_repo, src)
    docs = {f.entity: (f.text, f.src) for f in scan.facts if f.kind == "docstring"}
    assert docs == {
        "a.py::a": ("r'''raw \\d'''", "a.py:2"),
        "a.py::b": ("'one' 'two'", "a.py:4"),
        "a.py::K": ("'''doc\n    line'''", "a.py:7"),
    }


# ---------- >>> 抽取 ----------

def test_examples_two_with_output_and_src_lines(make_repo):
    src = (
        "def f():\n"
        '    """Intro\n'
        "\n"
        "    >>> f(1)\n"
        "    'a'\n"
        "    >>> f(2)\n"
        "    'b'\n"
        "    'c'\n"
        '    """\n'
    )
    scan = _one(make_repo, src)
    ex = [(f.src, f.text, f.entity) for f in scan.facts if f.kind == "example"]
    assert ex == [
        ("a.py:4", ">>> f(1)\n    'a'", "a.py::f"),
        ("a.py:6", ">>> f(2)\n    'b'\n    'c'", "a.py::f"),
    ]


def test_example_stops_at_closing_quote_and_blank(make_repo):
    src = 'def f():\n    """>>> f()\n    5"""\n\ndef g():\n    """x\n    >>> g()"""\n'
    scan = _one(make_repo, src)
    ex = [(f.entity, f.src, f.text) for f in scan.facts if f.kind == "example"]
    assert ex == [("a.py::f", "a.py:2", ">>> f()\n    5"),
                  ("a.py::g", "a.py:7", ">>> g()")]


def test_two_prompts_on_one_line_each_emit(make_repo):
    src = 'def f():\n    """a >>> x >>> y\n    out\n    """\n'
    scan = _one(make_repo, src)
    ex = [(f.src, f.text) for f in scan.facts if f.kind == "example"]
    assert len(ex) == 2
    assert [s for s, _ in ex] == ["a.py:2", "a.py:2"]
    assert ex[0][1].startswith(">>> x") and ex[1][1] == ">>> y\n    out"


def test_class_docstring_example_entity(make_repo):
    src = 'class K:\n    """\n    >>> K()\n    <K>\n    """\n'
    scan = _one(make_repo, src)
    ex = [f for f in scan.facts if f.kind == "example"]
    assert [(f.entity, f.src, f.text) for f in ex] == [
        ("a.py::K", "a.py:3", ">>> K()\n    <K>")]


@pytest.mark.parametrize("nl", ["\r\n", "\r"])
def test_example_src_line_counts_crlf_as_one(make_repo, nl):
    src = nl.join(['def f():', '    """', '    x', '    >>> f()', '    1', '    """', ''])
    scan = _one(make_repo, src)
    ex = [f for f in scan.facts if f.kind == "example"]
    assert [(f.src, f.text) for f in ex] == [("a.py:4", ">>> f()" + nl + "    1")]
    _assert_traceable(src, scan)


# ---------- 非 ASCII 列偏移 ----------

def test_non_ascii_offsets_for_new_facts(make_repo):
    src = (
        'x = "中文"; import os\n'
        'def f():\n'
        '    s = "é"; raise ValueError("中")\n'
        '\n'
        'def g():\n'
        '    """中文 é >>> g()\n'
        '    "é"\n'
        '    """\n'
        'é = 1; from m import ü\n'
    )
    scan = _one(make_repo, src)
    got = [(f.kind, f.src, f.text) for f in scan.facts if f.kind != "signature"]
    assert got == [
        ("import", "a.py:1", "import os"),
        ("raise", "a.py:3", 'raise ValueError("中")'),
        ("docstring", "a.py:6", '"""中文 é >>> g()\n    "é"\n    """'),
        ("example", "a.py:6", '>>> g()\n    "é"'),
        ("import", "a.py:9", "from m import ü"),
    ]
    _assert_traceable(src, scan)


@pytest.mark.parametrize("nl", ["\n", "\r\n", "\r"])
def test_new_facts_same_line_numbers_across_newlines(make_repo, nl):
    lf = _one(make_repo, FACT_SRC)
    other = _one(make_repo, FACT_SRC.replace("\n", nl))
    assert [(f.kind, f.entity, f.src) for f in other.facts] == [
        (f.kind, f.entity, f.src) for f in lf.facts]


def test_bom_with_new_facts(make_repo):
    src = "\ufeffimport os\n\ndef f():\n    raise E\n"
    scan = _one(make_repo, src)
    assert [(f.kind, f.text, f.src) for f in scan.facts] == [
        ("import", "import os", "a.py:1"),
        ("signature", "def f():", "a.py:3"),
        ("raise", "raise E", "a.py:4"),
    ]


def test_code_symbols_unaffected_by_new_facts(make_repo):
    repo = make_repo({"a.py": FACT_SRC})
    scans = scan_files(repo, ["a.py"])
    syms = code_symbols(scans)
    assert [s.entity for s in syms] == ["a.py::K", "a.py::K.m", "a.py::top"]
    assert all(s.signature is not None and s.signature.kind == "signature"
               for s in syms)


# ---------- 第 3 项：边界用例补充 ----------

EXTRA_HEADERS = [
    ("@d1\n@d2(1, 2)\n@d3\ndef f(a):\n    pass\n", "def f(a):"),
    ("def f(a) -> dict[str, list[int]]:\n    pass\n",
     "def f(a) -> dict[str, list[int]]:"),
    ('def f(x=":#"):\n    pass\n', 'def f(x=":#"):'),
    ("def f(x='#'):\n    pass\n", "def f(x='#'):"),
    ("def f(a,  # a:b\n      b):\n    pass\n", "def f(a,  # a:b\n      b):"),
    ("async def f(a, b):\n    pass\n", "async def f(a, b):"),
    ("def f(): return 1\n", "def f():"),
    ("class A(B, metaclass=M):\n    pass\n", "class A(B, metaclass=M):"),
    ("def f(k=lambda x: x):\n    pass\n", "def f(k=lambda x: x):"),
    ('def f(k="""a:\n#b"""):\n    pass\n', 'def f(k="""a:\n#b"""):'),
    ('"""中文文档"""\ns = "中文"\ndef f(名字="中文:#"):\n    pass\n',
     'def f(名字="中文:#"):'),
]


@pytest.mark.parametrize("source,expected", EXTRA_HEADERS)
def test_extra_header_table(make_repo, source, expected):
    scan = _one(make_repo, source)
    assert scan.error is None
    sig = [f for f in scan.facts if f.kind == "signature"][0]
    assert sig.text == expected
    assert _origin_in_line(source, sig)


NL_SRC = (
    "def f(a,\n      b=1):\n"
    '    """doc line1\n    line2\n    """\n'
    "    raise ValueError(\n        'x')\n"
)


@pytest.mark.parametrize("nl", ["\n", "\r\n", "\r"])
def test_newline_variants_match_lf(make_repo, nl):
    lf = _one(make_repo, NL_SRC)
    src = NL_SRC.replace("\n", nl)
    scan = _one(make_repo, src)
    assert scan.error is None
    assert [(f.kind, f.entity, f.src) for f in scan.facts] == [
        (f.kind, f.entity, f.src) for f in lf.facts]
    assert [f.text for f in scan.facts] == [
        f.text.replace("\n", nl) for f in lf.facts]
    assert any(nl in f.text for f in scan.facts)
    _assert_traceable(src, scan)
    for f in scan.facts:
        assert _origin_in_line(src, f)


def test_bom_first_fact_line_one_no_bom(make_repo):
    scan = _one(make_repo, "\ufeffimport os\ndef f(): pass\n")
    assert scan.error is None
    first = scan.facts[0]
    assert first.src == "a.py:1" and first.text == "import os"
    assert all("\ufeff" not in f.text for f in scan.facts)


@need_symlink
def test_outside_root_symlink_and_swap_after_check(make_repo, tmp_path,
                                                   monkeypatch):
    repo = make_repo({"ok.py": "x = 1\n", "late.py": "x = 2\n"})
    outside = tmp_path / "outside.py"
    outside.write_text("def g(): pass\n")
    os.symlink(str(outside), str(repo / "link.py"))
    assert scan_files(repo, ["link.py"])["link.py"].error == "outside_root"

    def swap(rel):
        t = repo / rel
        t.unlink()
        t.symlink_to(outside)

    monkeypatch.setattr(scope, "_after_check_hook", swap)
    res = scan_files(repo, ["late.py"])["late.py"]
    assert res.error == "outside_root"
    assert res.facts == [] and res.symbols == {}


def test_read_error_unsupported_platform(make_repo, monkeypatch):
    repo = make_repo({"ok.py": "x = 1\n"})
    with monkeypatch.context() as m:
        m.setattr(os, "supports_dir_fd", set())
        assert scan_files(repo, ["ok.py"])["ok.py"].error == "read_error"

    def boom(*a, **k):
        raise OSError("no")

    with monkeypatch.context() as m:
        m.setattr(os, "open", boom)
        assert scan_files(repo, ["ok.py"])["ok.py"].error == "read_error"


def test_decode_error_cases(make_repo):
    repo = make_repo({})
    (repo / "u.py").write_bytes(b"\xff\xfe\x00")
    (repo / "g.py").write_bytes('s = "中文"\n'.encode("gbk"))
    res = scan_files(repo, ["u.py", "g.py"])
    for k in res:
        assert res[k].error == "decode_error"
        assert res[k].facts == [] and res[k].symbols == {}


@pytest.mark.parametrize("src", ["", "# only comment\n# more\n"])
def test_empty_and_comment_only(make_repo, src):
    scan = _one(make_repo, src)
    assert scan.error is None and scan.symbols == {} and scan.facts == []


def test_scan_files_repeat_order_dupes(make_repo):
    repo = make_repo({"a.py": SAMPLE, "b.py": "def q(): pass\n"})
    a = scan_files(repo, ["b.py", "a.py", "b.py"])
    assert a == scan_files(repo, ["b.py", "a.py", "b.py"])
    assert list(a) == ["a.py", "b.py"]


def test_nesting_rules(make_repo):
    src = (
        "class A:\n"
        "    class B:\n"
        "        def m(self):\n"
        "            def inner(): pass\n"
        "            class Hid: pass\n"
        "    async def am(self): pass\n"
        "    def meth(self):\n"
        "        def deep(): pass\n"
    )
    scan = _one(make_repo, src)
    assert scan.symbols == {"A": "class", "A.B": "class",
                            "A.B.m": "function", "A.am": "function",
                            "A.meth": "function"}
    sigs = _sigs(scan)
    assert "a.py::A.B.m" in sigs and "a.py::A.am" in sigs
    assert not any("inner" in e or "Hid" in e or "deep" in e for e in sigs)


def test_code_symbols_mixed_errors(make_repo):
    repo = make_repo({"b.py": "class K:\n    def m(self, x): pass\n",
                      "a.py": "def z(q): pass\n", "bad.py": "def (:\n"})
    scans = scan_files(repo, ["b.py", "bad.py", "a.py"])
    syms = code_symbols(scans)
    assert [s.entity for s in syms] == ["a.py::z", "b.py::K", "b.py::K.m"]
    by = {s.entity: s for s in syms}
    assert by["a.py::z"].signature.text == "def z(q):"
    assert by["b.py::K.m"].signature.text == "def m(self, x):"
    assert by["b.py::K.m"].signature.entity == "b.py::K.m"
    assert code_symbols({}) == []
