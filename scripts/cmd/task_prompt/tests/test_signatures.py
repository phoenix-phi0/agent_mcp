from __future__ import annotations

import dataclasses

import pytest

from task_prompt.signatures import ParsedSig, parse_signature, signatures_equivalent


def _sig(qualname, params=(), returns=None, has_parens=True, kinds=(),
         required=(), defaults=(), annotations=(), is_class=False, bases=()):
    return ParsedSig(
        qualname, params, returns, has_parens, kinds, required, defaults,
        annotations, is_class, bases,
    )


CASES = [
    # 验收 1：自由文本签名。
    (
        'UserService.login(username: str, password: str) -> dict',
        _sig('UserService.login', ('username', 'password'), 'dict', True,
             ('pos_or_kw', 'pos_or_kw'), (True, True), (None, None),
             ('str', 'str')),
    ),
    # 验收 2：无括号类名、无法识别的文本。
    ('UserService', _sig('UserService', (), None, False)),
    ('GET /api/x', None),
    ('', None),
    ('(a)', None),
    ('   ', None),
    ('123abc', None),
    ('def', None),
    ('class', None),
    ('def f(a', None),
    # 验收 3：'/'、'*'、'*args'、'**kw' 的 kinds；self/cls 去掉。
    (
        'def f(self, a, /, b, *, c=1, **kw):',
        _sig('f', ('a', 'b', 'c', '**kw'), None, True,
             ('pos_only', 'pos_or_kw', 'kw_only', 'var_kw'),
             (True, True, False, False), (None, None, '1', None),
             (None, None, None, None)),
    ),
    (
        'def g(x, *args, y)',
        _sig('g', ('x', '*args', 'y'), None, True,
             ('pos_or_kw', 'var_pos', 'kw_only'), (True, False, True),
             (None, None, None), (None, None, None)),
    ),
    (
        'def f(cls, x)',
        _sig('f', ('x',), None, True, ('pos_or_kw',), (True,), (None,),
             (None,)),
    ),
    (
        'def f(a, /)',
        _sig('f', ('a',), None, True, ('pos_only',), (True,), (None,),
             (None,)),
    ),
    (
        'def f(*, a)',
        _sig('f', ('a',), None, True, ('kw_only',), (True,), (None,),
             (None,)),
    ),
    # 验收 4：默认值（字符串内空白保留、元组、列表、逗号不切开、前缀）。
    (
        'def f(s="a b", t=(1, 2), u = [1,2])',
        _sig('f', ('s', 't', 'u'), None, True,
             ('pos_or_kw', 'pos_or_kw', 'pos_or_kw'),
             (False, False, False), ('"a b"', '(1,2)', '[1,2]'),
             (None, None, None)),
    ),
    (
        "f(s = 'a  b')",
        _sig('f', ('s',), None, True, ('pos_or_kw',), (False,),
             ("'a  b'",), (None,)),
    ),
    (
        "def f(s=r'x y')",
        _sig('f', ('s',), None, True, ('pos_or_kw',), (False,),
             ("r'x y'",), (None,)),
    ),
    (
        "def f(sep=', ')",
        _sig('f', ('sep',), None, True, ('pos_or_kw',), (False,),
             ("', '",), (None,)),
    ),
    (
        'def f(s="""a b""")',
        _sig('f', ('s',), None, True, ('pos_or_kw',), (False,),
             ('"""a b"""',), (None,)),
    ),
    (
        'def f(x=a==b)',
        _sig('f', ('x',), None, True, ('pos_or_kw',), (False,),
             ('a==b',), (None,)),
    ),
    # 验收 5：标注与返回标注。
    (
        'def f(x: dict[str, int] = None) -> list[str]:',
        _sig('f', ('x',), 'list[str]', True, ('pos_or_kw',), (False,),
             ('None',), ('dict[str,int]',)),
    ),
    (
        'def f(a: Callable[[int, str], int])',
        _sig('f', ('a',), None, True, ('pos_or_kw',), (True,), (None,),
             ('Callable[[int,str],int]',)),
    ),
    (
        'def f(a: int) -> int | None:',
        _sig('f', ('a',), 'int|None', True, ('pos_or_kw',), (True,),
             (None,), ('int',)),
    ),
    (
        'def f(x: str = "a:b")',
        _sig('f', ('x',), None, True, ('pos_or_kw',), (False,),
             ('"a:b"',), ('str',)),
    ),
    # 验收 6：async def。
    (
        'async def f(a)',
        _sig('f', ('a',), None, True, ('pos_or_kw',), (True,), (None,),
             (None,)),
    ),
    (
        'async def f(a):',
        _sig('f', ('a',), None, True, ('pos_or_kw',), (True,), (None,),
             (None,)),
    ),
    # 验收 7：class 头部。
    (
        'class A(B, C):',
        _sig('A', (), None, True, (), (), (), (), True, ('B', 'C')),
    ),
    (
        'class A:',
        _sig('A', (), None, False, (), (), (), (), True, ()),
    ),
    (
        'class A',
        _sig('A', (), None, False, (), (), (), (), True, ()),
    ),
    (
        'class A(Base[int], metaclass=M)',
        _sig('A', (), None, True, (), (), (), (), True,
             ('Base[int]', 'metaclass=M')),
    ),
    # 验收 8：多行头部（含 CRLF）。
    (
        'def f(\r\n    a: int,\r\n    b: str = "x,y",\r\n) -> None:\r\n',
        _sig('f', ('a', 'b'), 'None', True,
             ('pos_or_kw', 'pos_or_kw'), (True, False),
             (None, '"x,y"'), ('int', 'str')),
    ),
    # 其余：空参数表、混合参数、自由文本返回标注。
    ('def f()', _sig('f', (), None, True)),
    (
        'def f(a, b=2, *args, c, d=3, **kw)',
        _sig('f', ('a', 'b', '*args', 'c', 'd', '**kw'), None, True,
             ('pos_or_kw', 'pos_or_kw', 'var_pos', 'kw_only', 'kw_only',
              'var_kw'),
             (True, False, False, True, False, False),
             (None, '2', None, None, '3', None),
             (None, None, None, None, None, None)),
    ),
    (
        'f(a) -> dict',
        _sig('f', ('a',), 'dict', True, ('pos_or_kw',), (True,), (None,),
             (None,)),
    ),
]


@pytest.mark.parametrize('text,expected', CASES)
def test_parse_signature(text, expected):
    assert parse_signature(text) == expected


def test_same_input_twice_equal():
    text = 'def f(a: int, b: str = "x,y") -> list[str]:'
    first = parse_signature(text)
    second = parse_signature(text)
    assert first == second
    assert first is not second
    assert hash(first) == hash(second)


def test_field_order():
    assert [f.name for f in dataclasses.fields(ParsedSig)] == [
        'qualname', 'params', 'returns', 'has_parens', 'kinds', 'required',
        'defaults', 'annotations', 'is_class', 'bases',
    ]


def test_frozen():
    sig = parse_signature('def f(a)')
    assert sig is not None
    with pytest.raises(dataclasses.FrozenInstanceError):
        sig.qualname = 'g'


# 第 2 项 signatures_equivalent 的验收用例（任务验收 1–9），表驱动，
# 每条一个断言。qualname 不参与比较。
EQ_CASES = [
    # 验收 1：相同签名；仅关键字标记改变 params/kinds。
    ('f(a, b)', 'f(a, b)', True),
    ('f(a)', 'f(a, *, b)', False),
    ('f(a, *, b)', 'f(a, b)', False),
    # 验收 2：必填变可选。
    ('f(a, b)', 'f(a, b=1)', False),
    # 验收 3：默认值。
    ('f(a=5)', 'f(a=10)', False),
    ('f(a=5)', 'f(a=...)', True),
    ('f(a=...)', 'f(a=...)', True),
    ('f(a)', 'f(a=...)', False),
    ('f(x = 5)', 'f(x=5)', True),
    ('f(s="a b")', 'f(s="ab")', False),
    # 验收 4：self 有无。
    ('def f(self, a)', 'f(a)', True),
    # 验收 5：class 头部。
    ('class A(B)', 'class A(C)', False),
    ('class A:', 'class A(B):', False),
    ('class A(B):', 'class A(B)', True),
    ('class A(B)', 'A(x)', None),
    ('class A:', 'A', None),
    # 验收 6：参数标注。
    ('f(x: int)', 'f(x: str)', False),
    ('f(x: int)', 'f(x)', True),
    ('f(x: dict[str, int])', 'f(x: dict[str,int])', True),
    # 验收 7：返回标注。
    ('f(a) -> int', 'f(a) -> str', False),
    ('f(a) -> int', 'f(a)', True),
    # 验收 8：无法比较返回 None。
    ('GET /api/x', 'f(a)', None),
    ('UserService', 'f(a)', None),
    ('f(a)', '', None),
    # 验收 9：async def 与普通写法等价；qualname 不参与比较。
    ('async def f(a):', 'f(a)', True),
    ('A.login(x)', 'login(x)', True),
]


@pytest.mark.parametrize('a,b,expected', EQ_CASES)
def test_signatures_equivalent(a, b, expected):
    assert signatures_equivalent(a, b) is expected


def test_signatures_equivalent_same_input_twice_equal():
    assert signatures_equivalent('f(a, b=1)', 'f(a, b=1)') == (
        signatures_equivalent('f(a, b=1)', 'f(a, b=1)')
    )
    assert signatures_equivalent('GET /api/x', 'f(a)') is None
    assert signatures_equivalent('GET /api/x', 'f(a)') is None


# ---------------------------------------------------------------------------
# 第3项：边界用例（表驱动）
# ---------------------------------------------------------------------------

DEFAULT_CASES = [
    ('f(a=g(1, (2, 3)), b=[1, {2: 3}])', ('a', 'b'),
     ('g(1,(2,3))', '[1,{2:3}]')),
    ('f(s=")(,")', ('s',), ('")(,"',)),
    ('f(s="a\\"b c")', ('s',), ('"a\\"b c"',)),
    ('f(s="""a\nb  c""")', ('s',), ('"""a\nb  c"""',)),
]


@pytest.mark.parametrize('text,params,defaults', DEFAULT_CASES)
def test_parse_signature_default_literals_edge(text, params, defaults):
    sig = parse_signature(text)
    assert sig is not None
    assert sig.params == params
    assert sig.defaults == defaults


KIND_CASES = [
    ('def f(a, /, b, *, c)', ('a', 'b', 'c'),
     ('pos_only', 'pos_or_kw', 'kw_only'), (True, True, True)),
    ('def f(*args, **kw)', ('*args', '**kw'), ('var_pos', 'var_kw'),
     (False, False)),
    ('def f(self)', (), (), ()),
    ('def f(cls, x)', ('x',), ('pos_or_kw',), (True,)),
    ('def f(x, self)', ('x', 'self'), ('pos_or_kw', 'pos_or_kw'),
     (True, True)),
    ('def f()', (), (), ()),
]


@pytest.mark.parametrize('text,params,kinds,required', KIND_CASES)
def test_parse_signature_kinds_and_self_edge(text, params, kinds, required):
    sig = parse_signature(text)
    assert sig is not None
    assert sig.has_parens is True
    assert sig.params == params
    assert sig.kinds == kinds
    assert sig.required == required


def test_parse_signature_crlf_multiline_class_bases():
    sig = parse_signature('class A(\r\n    B,\r\n    C,\r\n):\r\n')
    assert sig is not None
    assert sig.is_class is True
    assert sig.bases == ('B', 'C')
    assert sig.params == ()


@pytest.mark.parametrize('text', ['f(a', 'async def', '123abc(x)'])
def test_parse_signature_unparseable_edge_returns_none(text):
    assert parse_signature(text) is None


def test_parse_signature_returns_with_spaces_and_trailing_colon():
    sig = parse_signature('def f(a) -> dict[str, int] :')
    assert sig is not None
    assert sig.returns == 'dict[str,int]'


EQUIV_CASES = [
    ('f(a, b)', 'f(b, a)', False),
    ('f(a, b)', 'f(a)', False),
    ('f(a="x y")', 'f(a="x  y")', False),
    ('f(a="x")', "f(a='x')", False),
    ('f(a)', 'f(a=1)', False),
    ('f(a, /, b)', 'f(a, b)', False),
    ('f(*args)', 'f(*args)', True),
    ('f(a: int) -> int', 'f(a) -> int', True),
]


@pytest.mark.parametrize('a,b,expected', EQUIV_CASES)
def test_signatures_equivalent_edge_table(a, b, expected):
    assert signatures_equivalent(a, b) is expected


@pytest.mark.parametrize('a,b,expected', EQUIV_CASES)
def test_signatures_equivalent_is_symmetric(a, b, expected):
    assert signatures_equivalent(a, b) == signatures_equivalent(b, a)


def test_signatures_deterministic_and_frozen():
    text = 'def f(a: int = 1, *, b="x y") -> dict'
    results = [parse_signature(text) for _ in range(3)]
    assert results[0] == results[1] == results[2]
    eq = [signatures_equivalent('f(a)', 'f(a=1)') for _ in range(3)]
    assert eq == [False, False, False]
    with pytest.raises(dataclasses.FrozenInstanceError):
        results[0].qualname = 'g'
