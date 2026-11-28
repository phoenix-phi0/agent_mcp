from __future__ import annotations

import dataclasses

import pytest

from task_prompt import config
from task_prompt.models import MissingItem, TaskFacts
from task_prompt.reconcile import (
    Aspect,
    ChangeRef,
    Reconciliation,
    RulingState,
    SigDecl,
    SymbolPair,
    classify_error_codes,
    find_signature_decl,
    find_signature_in_text,
    mentioned_symbols,
    return_changes,
)
from task_prompt.signatures import parse_signature

AMBIG_REASON = '需求写的名字对应多个符号，请改用「路径::限定名」'

# 同一文件两个类里都有 login
REFS_CLASSES = [
    ('a.py::A.login', 'a.py', 'A.login'),
    ('a.py::B.login', 'a.py', 'B.login'),
]
# 两个文件各有顶层 login
REFS_FILES = [
    ('tools/a.py::login', 'tools/a.py', 'login'),
    ('tools/ba.py::login', 'tools/ba.py', 'login'),
]
REFS_ONE = [('a.py::login', 'a.py', 'login')]
A_LOGIN = 'a.py::A.login'
B_LOGIN = 'a.py::B.login'
ONE = 'a.py::login'


def _fact(kind='note', entity='x.py::f', text='t', src='CONTRACT.json:1', origin='contract'):
    return TaskFacts(kind, entity, text, src, origin)


# ---------------------------------------------------------------- 数据类

def test_change_ref_valid_and_frozen():
    c = ChangeRef('returns', 'add', ('user_id',), 3)
    assert (c.dim, c.op, c.fields, c.line) == ('returns', 'add', ('user_id',), 3)
    with pytest.raises(dataclasses.FrozenInstanceError):
        c.line = 4  # type: ignore[misc]


@pytest.mark.parametrize('dim,op', [
    ('params', 'add'), ('', 'add'), ('returns', 'rename'), ('returns', ''),
])
def test_change_ref_invalid(dim, op):
    with pytest.raises(ValueError):
        ChangeRef(dim, op, ('a',), 1)


@pytest.mark.parametrize('op', ['add', 'delete', 'replace'])
def test_change_ref_all_ops(op):
    assert ChangeRef('returns', op, ('a',), 1).op == op


def test_sig_decl_frozen():
    d = SigDecl(1, 2, 'f(a)')
    assert (d.start_line, d.end_line, d.text) == (1, 2, 'f(a)')
    with pytest.raises(dataclasses.FrozenInstanceError):
        d.text = 'x'  # type: ignore[misc]


@pytest.mark.parametrize('kind', ['requirement', 'ruling', 'contract', 'returns_only', 'unknown'])
def test_symbol_pair_valid_kinds(kind):
    p = SymbolPair('e', None, kind, None, 1, 1, None, ())
    assert p.after_kind == kind
    with pytest.raises(dataclasses.FrozenInstanceError):
        p.entity = 'x'  # type: ignore[misc]


@pytest.mark.parametrize('kind', ['', 'Requirement', 'returns', 'other'])
def test_symbol_pair_invalid_kind(kind):
    with pytest.raises(ValueError):
        SymbolPair('e', None, kind, None, 1, 1, None, ())


def test_aspect_and_reconciliation_construct():
    a = Aspect('e', '有证据', '未知', '未知', '明确不适用')
    assert a.examples == '明确不适用'
    r = Reconciliation([], [], [], [], [], [], set(), [])
    assert r.mentioned_entities == set() and r.pairs == []
    r2 = Reconciliation([], [], [], [], [], [], {'e'}, [a])
    r2.missing.append(MissingItem('k', 'r', False))  # 普通 dataclass，可变
    assert r2.aspects == [a]


def _state(mentioned, superseded_for=(), applies=None, is_global=False):
    return RulingState(0, _fact(), is_global,
                       tuple(applies if applies is not None else mentioned),
                       tuple(mentioned), tuple(superseded_for))


def test_ruling_state_targets_sorted_and_remove_superseded():
    s = _state(('b', 'a', 'c'), ('a',))
    assert s.targets() == ('b', 'c')
    assert not s.is_superseded()


def test_ruling_state_fully_superseded():
    s = _state(('a', 'b'), ('b', 'a'))
    assert s.targets() == ()
    assert s.is_superseded()


def test_ruling_state_empty_mentioned_is_not_superseded():
    s = _state((), (), applies=('a',))
    assert s.targets() == ()
    assert not s.is_superseded()


def test_ruling_state_no_supersede():
    s = _state(('z', 'a'))
    assert s.targets() == ('a', 'z')
    assert not s.is_superseded()


def test_ruling_state_frozen():
    with pytest.raises(dataclasses.FrozenInstanceError):
        _state(('a',)).index = 3  # type: ignore[misc]


# ---------------------------------------------------------------- mentioned_symbols

def _ment(text, refs):
    ents, items = mentioned_symbols(text, refs)
    return ents, [(i.key, i.reason, i.blocking) for i in items]


def test_qualified_name_picks_only_that_class():
    assert _ment('请修改 A.login 的行为', REFS_CLASSES) == ({A_LOGIN}, [])
    assert _ment('请修改 B.login', REFS_CLASSES) == ({B_LOGIN}, [])


def test_both_qualified_names():
    assert _ment('A.login 与 B.login', REFS_CLASSES) == ({A_LOGIN, B_LOGIN}, [])


def test_bare_name_ambiguous_in_one_file():
    ents, items = _ment('login 要加参数', REFS_CLASSES)
    assert ents == set()
    assert items == [('ambiguous_mention:login', AMBIG_REASON, False)]


def test_bare_name_ambiguous_across_files():
    ents, items = _ment('login 要加参数', REFS_FILES)
    assert ents == set()
    assert items == [('ambiguous_mention:login', AMBIG_REASON, False)]


def test_ambiguous_reported_once_per_token_and_sorted():
    refs = REFS_FILES + [
        ('tools/a.py::logout', 'tools/a.py', 'logout'),
        ('tools/ba.py::logout', 'tools/ba.py', 'logout'),
    ]
    ents, items = _ment('logout 和 login，再说一次 login', refs)
    assert ents == set()
    assert [i[0] for i in items] == ['ambiguous_mention:login', 'ambiguous_mention:logout']


def test_path_ref_picks_only_that_file():
    assert _ment('改 tools/a.py::login', REFS_FILES) == ({'tools/a.py::login'}, [])
    assert _ment('改 tools/ba.py::login', REFS_FILES) == ({'tools/ba.py::login'}, [])


def test_path_ref_suffix_is_whole_segment():
    # 'a.py' 只能对上 tools/a.py，不能对上 tools/ba.py
    assert _ment('a.py::login', REFS_FILES) == ({'tools/a.py::login'}, [])


def test_path_ref_no_match_mentions_nothing_and_no_bare_fallback():
    # 路径对不上时，限定名部分不再按裸名匹配
    assert _ment('other.py::login', REFS_FILES) == (set(), [])
    assert _ment('other.py::login', REFS_ONE) == (set(), [])


def test_path_ref_qualname_must_match():
    assert _ment('a.py::B.login', REFS_CLASSES) == ({B_LOGIN}, [])
    assert _ment('a.py::login', REFS_CLASSES) == (set(), [])


def test_path_ref_exact_path_preferred_over_longer_suffix_match():
    refs = [
        ('x/tools/a.py::login', 'x/tools/a.py', 'login'),
        ('tools/a.py::login', 'tools/a.py', 'login'),
    ]
    assert _ment('改 tools/a.py::login', refs) == ({'tools/a.py::login'}, [])
    assert _ment('改 x/tools/a.py::login', refs) == ({'x/tools/a.py::login'}, [])
    # 只有后缀能对上多个文件时，选不出那一个：都不算，也不报歧义
    assert _ment('改 a.py::login', refs) == (set(), [])


def test_path_ref_leading_dot_slash_ignored():
    assert _ment('改 ./tools/a.py::login', REFS_FILES) == ({'tools/a.py::login'}, [])


def test_path_ref_trailing_dot_stripped():
    assert _ment('见 tools/a.py::login.', REFS_FILES) == ({'tools/a.py::login'}, [])


def test_unique_bare_name_matches_method_by_last_segment():
    assert _ment('login 改一下', [('a.py::A.login', 'a.py', 'A.login')]) == ({A_LOGIN}, [])


def test_longest_qualname_suffix_wins():
    refs = [
        ('a.py::UserService.login', 'a.py', 'UserService.login'),
        ('b.py::login', 'b.py', 'login'),
    ]
    # t='UserService.login' 同时以 login 结尾，只留限定名最长的
    assert _ment('UserService.login', refs) == ({'a.py::UserService.login'}, [])
    # 裸 login：X0 = 顶层 login（t==q），方法只在末段兜底里出现，不参与
    assert _ment('login', refs) == ({'b.py::login'}, [])


def test_dotted_prefix_still_matches_suffix():
    assert _ment('self.login(x)', REFS_ONE) == ({ONE}, [])


def test_dotted_token_without_match_is_ignored():
    assert _ment('X.login', REFS_CLASSES) == (set(), [])


def test_unresolved_declared_symbol_with_no_path():
    refs = [('module:auth::login', None, 'login')]
    assert _ment('login 增加参数', refs) == ({'module:auth::login'}, [])


def test_path_none_never_matches_path_ref():
    refs = [('module:auth::login', None, 'login')]
    assert _ment('a.py::login', refs) == (set(), [])


def test_duplicate_refs_of_same_entity_are_not_ambiguous():
    refs = REFS_ONE + REFS_ONE
    assert _ment('login', refs) == ({ONE}, [])


def test_not_mentioned_and_empty():
    assert _ment('只改 logout', REFS_ONE) == (set(), [])
    assert _ment('', REFS_ONE) == (set(), [])
    assert _ment('login', []) == (set(), [])


def test_cjk_adjacent_token_is_still_a_token():
    assert _ment('login返回', REFS_ONE) == ({ONE}, [])


def test_refs_may_be_a_generator():
    assert _ment('login', (r for r in REFS_ONE)) == ({ONE}, [])


# ---------------------------------------------------------------- find_signature_decl

def _decl(text, refs=REFS_ONE, entity=ONE):
    d = find_signature_decl(text, entity, refs)
    return None if d is None else (d.start_line, d.end_line, d.text)


DECL_CASES = [
    ('login(username, password, device) 增加设备参数', (1, 1, 'login(username, password, device)')),
    ('签名改为 login(a, b)', (1, 1, 'login(a, b)')),
    ('def login(a, b) -> dict', (1, 1, 'login(a, b) -> dict')),
    ('def login(a, b) -> dict:', (1, 1, 'login(a, b) -> dict')),
    ('async def login(a, b=1, *args, **kw) -> Dict[str, int]:', (1, 1, 'login(a, b=1, *args, **kw) -> Dict[str, int]')),
    ('class login(Base):', (1, 1, 'login(Base)')),
    ('先说明\n```python\ndef login(a, b) -> dict\n```', (3, 3, 'login(a, b) -> dict')),
    ('- def login(a: int = 1, /, *, b) -> None。', (1, 1, 'login(a: int = 1, /, *, b) -> None')),
    ('1. login(a, b) -> dict', (1, 1, 'login(a, b) -> dict')),
    ('改为 login (a, b)', (1, 1, 'login(a, b)')),
    ('改成 login()', (1, 1, 'login()')),
    ('新增 login(a, b,)', (1, 1, 'login(a, b,)')),
    ('增加 login(a: "str")', (1, 1, 'login(a: "str")')),
    ('Signature: login(a, b)', (1, 1, 'login(a, b)')),
    ('SIGNATURE login(a, b)', (1, 1, 'login(a, b)')),
    ('login(a, b) -> dict 并增加设备参数', (1, 1, 'login(a, b) -> dict')),
    ('前面一行\n新签名 login(a, b)', (2, 2, 'login(a, b)')),
    ('A 不变。\n签名改为 login(a,\n  b,\n  c)', (2, 4, 'login(a,\n  b,\n  c)')),
    ('签名改为 login(\n    a,\n    b,\n) -> dict', (1, 4, 'login(\n    a,\n    b,\n) -> dict')),
    # 后面的标记词覆盖前面的调用词
    ('例如之前调用，现在改为 login(a, b)', (1, 1, 'login(a, b)')),
]


@pytest.mark.parametrize('text,expected', DECL_CASES, ids=[c[0][:30] for c in DECL_CASES])
def test_find_signature_decl_recognised(text, expected):
    assert _decl(text) == expected
    # find_signature_in_text 是简化形式
    assert find_signature_in_text(text, ONE, REFS_ONE) == (expected[0], expected[1])
    # 文本可直接交给 parse_signature
    ps = parse_signature(expected[2])
    assert ps is not None and ps.has_parens


NOT_DECL_CASES = [
    '例如 login(1) 的调用',
    '调用 login(x) 返回',
    'login("a")',
    "login('a')",
    'login(x) 返回字段',
    'login(x)',
    '改为 login(1, 2)',          # 字面量实参不算
    '签名改为 login("a", b)',
    '签名改为 login(a, 2)',
    '比如 login(a, b)',
    '用法：login(a, b)',
    'e.g. login(a, b)',
    'E.G. login(a, b)',
    '签名改为 x，但 调用 login(a, b)',   # 最近的是调用词
    '签名改为 login',             # 没有括号
    '签名改为 login(a, b',        # 括号不配平
    '签名改为 login(a b)',        # 不是参数形式
    '签名改为 login(a, , b)',
    '签名改为 login(**)',
    '签名改为 login(a.b)',
    '签名改为 login(f(x))',
    '',
    '没有这个符号 logout(a, b) 改为',
]


@pytest.mark.parametrize('text', NOT_DECL_CASES)
def test_find_signature_decl_rejected(text):
    assert _decl(text) is None
    assert find_signature_in_text(text, ONE, REFS_ONE) is None


def test_decl_requires_exact_entity():
    text = '签名改为 login(a, b)'
    assert find_signature_decl(text, 'other.py::login', REFS_ONE) is None
    assert find_signature_decl(text, ONE, []) is None


def test_decl_for_ambiguous_bare_name_is_none_but_qualified_works():
    text = '签名改为 A.login(a, b)'
    assert _decl(text, REFS_CLASSES, A_LOGIN) == (1, 1, 'A.login(a, b)')
    assert _decl(text, REFS_CLASSES, B_LOGIN) is None
    assert _decl('签名改为 login(a, b)', REFS_CLASSES, A_LOGIN) is None


def test_decl_picks_first_valid_one_and_skips_calls():
    text = '例如 login(1)\n签名改为 login(a, b)\n签名改为 login(c)'
    assert _decl(text) == (2, 2, 'login(a, b)')


def test_decl_only_for_requested_entity():
    refs = REFS_ONE + [('a.py::logout', 'a.py', 'logout')]
    text = '签名改为 logout(x)\n签名改为 login(a)'
    assert _decl(text, refs, ONE) == (2, 2, 'login(a)')
    assert _decl(text, refs, 'a.py::logout') == (1, 1, 'logout(x)')


def test_decl_paren_spanning_max_lines_boundary():
    n = config.MAX_SIGNATURE_LINES
    ok = '签名改为 login(\n' + ''.join('a%d,\n' % i for i in range(n - 2)) + ')'
    assert ok.count('\n') + 1 == n
    assert _decl(ok) is not None
    too_long = '签名改为 login(\n' + ''.join('a%d,\n' % i for i in range(n - 1)) + ')'
    assert too_long.count('\n') + 1 == n + 1
    assert _decl(too_long) is None


def test_decl_with_path_ref():
    refs = REFS_FILES
    text = '签名改为 tools/a.py::login(a, b)'
    assert _decl(text, refs, 'tools/a.py::login') == (1, 1, 'login(a, b)')
    assert _decl(text, refs, 'tools/ba.py::login') is None


def test_decl_annotation_stops_at_punctuation():
    assert _decl('def login(a) -> dict，然后') == (1, 1, 'login(a) -> dict')
    assert _decl('def login(a) -> dict。') == (1, 1, 'login(a) -> dict')
    assert _decl('def login(a) -> typing.Dict[str, int] 其它') == (
        1, 1, 'login(a) -> typing.Dict[str, int]')
    # 括号后只有箭头没有标注：不带箭头
    assert _decl('def login(a) ->') == (1, 1, 'login(a)')


def test_decl_positions_use_text_not_trimmed():
    text = '\n\n  签名改为 login(a)'
    assert _decl(text) == (3, 3, 'login(a)')


# ---------------------------------------------------------------- classify_error_codes

CLASSIFY_CASES = [
    ('抛出 AUTH_FAILED', (['AUTH_FAILED'], [])),
    ('不要使用 X_Y', ([], ['X_Y'])),
    ('例如 FOO_BAR', ([], [])),
    ('比如 FOO_BAR 这样的码', ([], [])),
    ('e.g. FOO_BAR', ([], [])),
    ('E.G. FOO_BAR', ([], [])),
    ('示例：FOO_BAR', ([], [])),
    ('允许 B_ONE, A_ONE；禁止使用 C_ONE', (['A_ONE', 'B_ONE'], ['C_ONE'])),
    ('允许 A_ONE。允许 A_ONE', (['A_ONE'], [])),
    ('抛出 A_ONE，不要使用 B_ONE', (['A_ONE'], ['B_ONE'])),
    ('禁用 OLD_CODE 和 OLD_TWO', ([], ['OLD_CODE', 'OLD_TWO'])),
    ('废弃 OLD_CODE', ([], ['OLD_CODE'])),
    ('不允许使用 OLD_CODE', ([], ['OLD_CODE'])),
    # 禁止词在码之后：不是禁止
    ('A_ONE 不要使用', (['A_ONE'], [])),
    # 禁止词不跨句
    ('不要使用 A_ONE。抛出 B_ONE', (['B_ONE'], ['A_ONE'])),
    ('不要使用。抛出 B_ONE', (['B_ONE'], [])),
    # 示例句里的码两类都不收（含禁止词的句子）
    ('例如不要使用 X_Y', ([], [])),
    ('抛出 A_ONE\n例如 FOO_BAR', (['A_ONE'], [])),
    ('', ([], [])),
    ('没有错误码，只有 lowercase_code 和 Mixed_Case', ([], [])),
]


@pytest.mark.parametrize('text,expected', CLASSIFY_CASES, ids=[c[0][:30] for c in CLASSIFY_CASES])
def test_classify_error_codes(text, expected):
    assert classify_error_codes(text) == expected


def test_classify_forbid_window_boundary():
    w = config.FORBID_WINDOW
    near = '不要使用' + ' ' * (w - 1) + 'NEAR_CODE'
    far = '不要使用' + ' ' * (w + 5) + 'FAR_CODE'
    assert classify_error_codes(near) == ([], ['NEAR_CODE'])
    assert classify_error_codes(far) == (['FAR_CODE'], [])


def test_classify_result_types_are_sorted_lists():
    a, f = classify_error_codes('Z_ONE B_ONE A_ONE；不要使用 Y_TWO X_TWO')
    assert a == ['A_ONE', 'B_ONE', 'Z_ONE'] and f == ['X_TWO', 'Y_TWO']
    assert isinstance(a, list) and isinstance(f, list)


# ---------------------------------------------------------------- return_changes

def _rc(text, refs=REFS_ONE, entity=ONE):
    return [(c.dim, c.op, c.fields, c.line) for c in return_changes(text, entity, refs)]


RC_CASES = [
    ('login 返回字段增加 user_id', [('returns', 'add', ('user_id',), 1)]),
    ('login 返回字段新增 `user_id`', [('returns', 'add', ('user_id',), 1)]),
    ('login 返回字段删除 token', [('returns', 'delete', ('token',), 1)]),
    ('login 删除返回字段 token', [('returns', 'delete', ('token',), 1)]),
    ('login 不再返回 token', [('returns', 'delete', ('token',), 1)]),
    ('login 返回字段改为 b, a', [('returns', 'replace', ('a', 'b'), 1)]),
    ('login 返回字段改为：z_1, b, a, b', [('returns', 'replace', ('a', 'b', 'z_1'), 1)]),
    ('login 返回改成 a、b', [('returns', 'replace', ('a', 'b'), 1)]),
    ('login returns adds user_id', [('returns', 'add', ('user_id',), 1)]),
    ('login Returns 改为 x', [('returns', 'replace', ('x',), 1)]),
    # 行号
    ('先说明\nlogin 返回字段增加 user_id', [('returns', 'add', ('user_id',), 2)]),
    # 多处：按 (line, op) 升序
    ('login 返回字段增加 a；\nlogin 返回字段删除 b\nlogin 返回字段增加 c',
     [('returns', 'add', ('a',), 1), ('returns', 'delete', ('b',), 2), ('returns', 'add', ('c',), 3)]),
    # 同一行里 add 排在 delete 之前（op 升序）
    ('login 返回字段删除 b，增加 a',
     [('returns', 'add', ('a',), 1), ('returns', 'delete', ('b',), 1)]),
    # 没提到 entity
    ('logout 返回字段增加 user_id', []),
    # 没有返回词
    ('login 增加 user_id', []),
    # 同行前一句提到、后一句不提 → 不算
    ('login 修改。返回字段增加 user_id', []),
    ('', []),
]


@pytest.mark.parametrize('text,expected', RC_CASES, ids=[c[0][:30] for c in RC_CASES])
def test_return_changes(text, expected):
    assert _rc(text) == expected


def test_return_changes_entity_judged_per_sentence_with_refs():
    refs = REFS_CLASSES
    text = 'A.login 返回字段增加 x\nB.login 返回字段增加 y\nlogin 返回字段增加 z'
    assert _rc(text, refs, A_LOGIN) == [('returns', 'add', ('x',), 1)]
    assert _rc(text, refs, B_LOGIN) == [('returns', 'add', ('y',), 2)]


def test_return_changes_returns_changeref_instances():
    out = return_changes('login 返回字段增加 user_id', ONE, REFS_ONE)
    assert out == [ChangeRef('returns', 'add', ('user_id',), 1)]


def test_return_changes_replace_without_identifiers_is_skipped():
    assert _rc('login 返回字段改为 无') == []


# ---------------------------------------------------------------- reconcile 主干

from task_prompt.models import CodeSymbol, Declared, DriftItem, Evidence, RulingItem  # noqa: E402
from task_prompt.reconcile import reconcile  # noqa: E402


def _csym(path, qualname, sig_text, kind='function', origin='ast'):
    ent = path + '::' + qualname
    sig = TaskFacts('signature', ent, sig_text, path + ':1', origin) if sig_text else None
    return CodeSymbol(path, qualname, kind, ent, sig)


def _declared(path, qualname, sig_text, status='resolved', line=5, module='m'):
    if status == 'resolved':
        ent = path + '::' + qualname
    else:
        ent = 'module:%s::%s' % (module, qualname)
    sf = TaskFacts('contract_signature', ent, sig_text, 'CONTRACT.json:%d' % line, 'contract')
    return Declared(ent, path if status == 'resolved' else None, qualname,
                    qualname, module, status, sf, [])


def _ruling(index, text, symbol=None, line=None):
    src = 'CONTRACT.json:%d' % (line if line is not None else 10 + index)
    return RulingItem(index, symbol, TaskFacts('note', 'CONTRACT.json::notes', text, src, 'contract'))


def _ev(declared=(), rulings=(), missing=()):
    return Evidence(facts=[], declared=list(declared), rulings=list(rulings),
                    missing=list(missing), module_names=[], unowned=[])


def _rec(text, symbols, evidence=None, selected=('a.py',)):
    return reconcile(text, list(selected), symbols, [], evidence or _ev())


LOGIN = _csym('a.py', 'login', 'def login(a, b):')
LOGOUT = _csym('a.py', 'logout', 'def logout(a):')


def _non_aspect(missing):
    """去掉三态产生的 <entity>:<项> 未知项（第3项起 reconcile 会给出它们）。"""
    return [m for m in missing
            if m.key.rsplit(':', 1)[-1] not in ('input', 'output', 'exception', 'examples')]


def _pair(rec, entity):
    return [p for p in rec.pairs if p.entity == entity][0]


# ----- 提及与身份

def test_reconcile_mention_by_qualified_name_only_marks_one_entity():
    syms = [_csym('a.py', 'A.login', 'def login(self, a):'),
            _csym('a.py', 'B.login', 'def login(self, a):')]
    rec = _rec('改 A.login 的逻辑', syms)
    assert rec.mentioned_entities == {A_LOGIN}
    assert [p.entity for p in rec.pairs] == [A_LOGIN]


def test_reconcile_bare_ambiguous_name_not_mentioned_and_hinted():
    syms = [_csym('a.py', 'A.login', 'def login(self, a):'),
            _csym('a.py', 'B.login', 'def login(self, a):')]
    rec = _rec('改 login 的逻辑', syms)
    assert rec.mentioned_entities == set()
    assert rec.pairs == []
    assert [m.key for m in _non_aspect(rec.missing)] == ['ambiguous_mention:login']
    assert _non_aspect(rec.missing)[0].blocking is False


def test_reconcile_drift_of_other_file_same_name_still_recorded():
    syms = [_csym('tools/a.py', 'login', 'def login(a, b):'),
            _csym('tools/ba.py', 'login', 'def login(a, b):')]
    ev = _ev([_declared('tools/a.py', 'login', 'login(a, b, c)'),
              _declared('tools/ba.py', 'login', 'login(a, b, c)', line=6)])
    rec = _rec('改 tools/a.py::login 的逻辑', syms, ev, selected=('tools/a.py', 'tools/ba.py'))
    assert rec.mentioned_entities == {'tools/a.py::login'}
    assert [(d.entity, d.kind) for d in rec.drift] == [('tools/ba.py::login', 'signature_mismatch')]


def test_reconcile_nothing_mentioned_gives_no_pairs():
    rec = _rec('改一下文档', [LOGIN])
    assert rec.pairs == [] and rec.mentioned_entities == set() and _non_aspect(rec.missing) == []


# ----- 签名目标

def test_pair_requirement_keeps_old_contract_as_ref():
    ev = _ev([_declared('a.py', 'login', 'login(a, b)')])
    rec = _rec('第一行\n签名改为 login(a, b, device)', [LOGIN], ev)
    p = _pair(rec, ONE)
    assert (p.after_kind, p.after, p.after_line, p.after_end_line) == ('requirement', None, 2, 2)
    assert p.contract_ref is ev.declared[0].signature_fact
    assert p.before is LOGIN.signature
    assert not [m for m in rec.missing if m.key.startswith('after:')]


def test_pair_requirement_multiline_lines():
    rec = _rec('签名改为 login(\n  a,\n  b,\n  device)', [LOGIN])
    p = _pair(rec, ONE)
    assert (p.after_kind, p.after_line, p.after_end_line) == ('requirement', 1, 4)


def test_pair_returns_only_when_contract_equivalent():
    ev = _ev([_declared('a.py', 'login', 'login(a, b)')])
    rec = _rec('login 的返回字段增加 user_id', [LOGIN], ev)
    p = _pair(rec, ONE)
    assert p.after_kind == 'returns_only' and p.after is None
    assert p.after_line == p.after_end_line == 1
    assert p.changes == (ChangeRef('returns', 'add', ('user_id',), 1),)
    assert not [m for m in rec.missing if m.key.startswith('after:')]


def test_pair_returns_only_without_contract():
    rec = _rec('x\nlogin 的返回字段增加 user_id', [LOGIN])
    p = _pair(rec, ONE)
    assert p.after_kind == 'returns_only' and p.after_line == 2 and p.contract_ref is None


def test_pair_ruling_signature_with_returns_changes_kept():
    ev = _ev([], [_ruling(0, 'login 签名: login(a, b, device)', line=7)])
    rec = _rec('login 的返回字段增加 user_id', [LOGIN], ev)
    p = _pair(rec, ONE)
    assert p.after_kind == 'ruling' and p.after is ev.rulings[0].fact
    assert p.after_line == p.after_end_line == 7
    assert p.changes == (ChangeRef('returns', 'add', ('user_id',), 1),)


def test_pair_ruling_first_by_index_wins():
    ev = _ev([], [_ruling(1, 'login 签名: login(x)', line=20),
                  _ruling(0, 'login 签名: login(y)', line=10)])
    rec = _rec('改 login', [LOGIN], ev)
    p = _pair(rec, ONE)
    assert p.after_kind == 'ruling' and p.after_line == 10


def test_pair_contract_when_not_equivalent_to_code():
    ev = _ev([_declared('a.py', 'login', 'login(a, b, c)', line=9)])
    rec = _rec('改 login 的逻辑', [LOGIN], ev)
    p = _pair(rec, ONE)
    assert p.after_kind == 'contract' and p.after is p.contract_ref
    assert p.after_line == p.after_end_line == 9


def test_pair_contract_with_returns_change_keeps_changes():
    ev = _ev([_declared('a.py', 'login', 'login(a, b, c)')])
    rec = _rec('login 的返回字段增加 user_id', [LOGIN], ev)
    p = _pair(rec, ONE)
    assert p.after_kind == 'contract' and len(p.changes) == 1


def test_pair_unknown_and_nonblocking_after_missing():
    rec = _rec('先说点别的\n\n再改 login 的逻辑', [LOGIN])
    p = _pair(rec, ONE)
    assert (p.after_kind, p.after, p.after_line, p.after_end_line) == ('unknown', None, 3, 3)
    assert _non_aspect(rec.missing) == [MissingItem(
        'after:a.py::login', '需求没有给出变更后的完整签名，目标签名未知', False)]


def test_pair_unknown_when_contract_equivalent_to_code():
    ev = _ev([_declared('a.py', 'login', 'login(a, b)')])
    assert _pair(_rec('改 login', [LOGIN], ev), ONE).after_kind == 'unknown'


def test_pair_before_none_when_code_has_no_signature():
    sym = _csym('a.py', 'login', None)
    ev = _ev([_declared('a.py', 'login', 'login(a)')])
    p = _pair(_rec('改 login', [sym], ev), ONE)
    assert p.before is None and p.after_kind == 'contract'


@pytest.mark.parametrize('status', ['unresolved', 'no_code'])
def test_pair_new_symbol_takes_contract(status):
    ev = _ev([_declared(None, 'login', 'login(a, b)', status=status)])
    rec = _rec('新增 login 功能', [], ev, selected=())
    ent = 'module:m::login'
    p = _pair(rec, ent)
    assert p.before is None and p.after_kind == 'contract'
    assert p.after is p.contract_ref is ev.declared[0].signature_fact


def test_pair_new_symbol_duplicate_declaration_is_unknown():
    ev = _ev([_declared(None, 'login', 'login(a)', status='no_code', line=5),
              _declared(None, 'login', 'login(a, b)', status='no_code', line=6)])
    rec = _rec('新增 login 功能', [], ev, selected=())
    p = _pair(rec, 'module:m::login')
    assert p.after_kind == 'unknown' and p.contract_ref is None
    assert [m.key for m in rec.missing] == ['after:module:m::login']


def test_pair_superseded_ruling_signature_not_target_but_other_symbol_is():
    syms = [_csym('a.py', 'A.login', 'def login(self, a):'),
            _csym('a.py', 'B.login', 'def login(self, a):')]
    ev = _ev([], [_ruling(0, 'A.login 与 B.login 签名: A.login(x) 和 B.login(y)')])
    rec = _rec('改 A.login 和 B.login。\n取代裁决[0]，A.login 不再适用', syms, ev)
    assert _pair(rec, A_LOGIN).after_kind == 'unknown'
    assert _pair(rec, B_LOGIN).after_kind == 'ruling'


# ----- 裁决状态与取代声明

def _two_syms():
    return [_csym('a.py', 'A.login', 'def login(self, a):'),
            _csym('a.py', 'B.login', 'def login(self, a):')]


def test_ruling_partial_supersede():
    ev = _ev([], [_ruling(0, 'A.login 与 B.login 都必须记录日志')])
    rec = _rec('改 A.login 和 B.login。\n取代裁决[0]，A.login 不再适用', _two_syms(), ev)
    st = rec.ruling_states[0]
    assert st.applies == (A_LOGIN, B_LOGIN)
    assert st.mentioned == (A_LOGIN, B_LOGIN)
    assert st.superseded_for == (A_LOGIN,)
    assert st.targets() == (B_LOGIN,)
    assert st.is_superseded() is False and st.is_global is False
    assert rec.rulings == [ev.rulings[0].fact] and rec.superseded == []


def test_ruling_fully_superseded_goes_to_superseded():
    ev = _ev([], [_ruling(0, 'A.login 与 B.login 都必须记录日志')])
    rec = _rec('改 A.login 和 B.login。\n取代裁决[0]，A.login 与 B.login 不再适用', _two_syms(), ev)
    assert rec.ruling_states[0].is_superseded() is True
    assert rec.rulings == [] and rec.superseded == [ev.rulings[0].fact]


def test_ruling_ref_without_symbols_covers_all_mentioned():
    ev = _ev([], [_ruling(0, 'A.login 与 B.login 都必须记录日志')])
    rec = _rec('改 A.login 和 B.login。取代裁决[0]', _two_syms(), ev)
    assert rec.ruling_states[0].is_superseded() is True


def test_ruling_global_applies_to_every_mentioned():
    ev = _ev([], [_ruling(0, '所有接口必须保留 timeout 参数')])
    rec = _rec('改 login 和 logout', [LOGIN, LOGOUT], ev)
    st = rec.ruling_states[0]
    assert st.is_global is True and st.applies == ()
    assert st.mentioned == ('a.py::login', 'a.py::logout')
    assert st.targets() == st.mentioned
    assert rec.rulings == [ev.rulings[0].fact]


def test_ruling_global_with_nothing_mentioned_stays_in_rulings():
    ev = _ev([], [_ruling(0, '所有接口必须保留 timeout 参数')])
    rec = _rec('改文档', [LOGIN], ev)
    st = rec.ruling_states[0]
    assert st.is_global and st.mentioned == () and st.is_superseded() is False
    assert rec.rulings == [ev.rulings[0].fact]


def test_ruling_global_can_be_superseded():
    ev = _ev([], [_ruling(0, '所有接口必须保留 timeout 参数')])
    rec = _rec('改 login。取代裁决[0]', [LOGIN], ev)
    assert rec.superseded == [ev.rulings[0].fact] and rec.rulings == []


def test_ruling_symbol_out_of_scope_dropped():
    ev = _ev([], [_ruling(0, '必须记录日志', symbol='nothere')])
    rec = _rec('改 login', [LOGIN], ev)
    assert rec.ruling_states == [] and rec.rulings == [] and rec.superseded == []


def test_ruling_symbol_field_used_for_applies():
    ev = _ev([], [_ruling(0, '必须记录日志', symbol='login')])
    rec = _rec('改 login 和 logout', [LOGIN, LOGOUT], ev)
    st = rec.ruling_states[0]
    assert st.applies == (ONE,) and st.mentioned == (ONE,) and st.is_global is False


def test_ruling_applies_not_mentioned_gives_empty_mentioned():
    ev = _ev([], [_ruling(0, 'logout 必须记录日志')])
    rec = _rec('改 login', [LOGIN, LOGOUT], ev)
    st = rec.ruling_states[0]
    assert st.applies == ('a.py::logout',) and st.mentioned == ()
    assert rec.rulings == [ev.rulings[0].fact]


@pytest.mark.parametrize('text,expected_superseded', [
    ('取代裁决[0]，login 不再适用', {0}),
    ('取代裁决[1]，login 不再适用', {1}),
    ('取代裁决，login 不再适用', {0, 1}),
    ('取代裁决[0]', {0}),
    ('推翻裁决 #1', {1}),
    ('覆盖裁决 0 和 裁决 1', {0, 1}),
    ('不取代裁决[0]，login 不变', set()),
    ('请不要推翻裁决[0]', set()),
    ('并非取代裁决[0]', set()),
    ('取代裁决，其余不变', set()),
    ('取代裁决，logout 不再适用', set()),
    ('取代裁决[9]，login 不再适用', set()),
])
def test_supersede_declarations_table(text, expected_superseded):
    ev = _ev([], [_ruling(0, 'login 必须记录日志'), _ruling(1, 'login 必须校验密码')])
    rec = _rec('改 login。\n' + text, [LOGIN, LOGOUT], ev)
    got = {st.index for st in rec.ruling_states if st.is_superseded()}
    assert got == expected_superseded


def test_supersede_symbol_only_covers_named_symbol():
    ev = _ev([], [_ruling(0, 'login 与 logout 都要记录日志')])
    rec = _rec('改 login 和 logout。取代裁决，login 不再适用', [LOGIN, LOGOUT], ev)
    st = rec.ruling_states[0]
    assert st.superseded_for == (ONE,) and st.targets() == ('a.py::logout',)


def test_ruling_states_sorted_by_index():
    ev = _ev([], [_ruling(2, 'login 甲'), _ruling(0, 'login 乙'), _ruling(1, 'login 丙')])
    rec = _rec('改 login', [LOGIN], ev)
    assert [s.index for s in rec.ruling_states] == [0, 1, 2]
    assert [f.text for f in rec.rulings] == ['login 乙', 'login 丙', 'login 甲']


# ----- drift

@pytest.mark.parametrize('code,contract', [
    ('def login(a, b=1):', 'login(a, b=2)'),
    ('class Foo(Base):', 'class Foo(Other)'),
    ('def login(a, *, b):', 'login(a, b)'),
    ('def login(a, b):', 'login(a, b=None)'),
    ('def login(a: int):', 'login(a: str)'),
])
def test_drift_signature_mismatch(code, contract):
    kind = 'class' if code.startswith('class') else 'function'
    qn = 'Foo' if kind == 'class' else 'login'
    syms = [_csym('a.py', qn, code, kind=kind)]
    ev = _ev([_declared('a.py', qn, contract, line=8)])
    rec = _rec('改别的文档', syms, ev)
    assert rec.drift == [DriftItem('a.py::' + qn, 'signature_mismatch', contract,
                                   'CONTRACT.json:8', code, 'a.py:1')]


def test_drift_not_recorded_when_mentioned():
    ev = _ev([_declared('a.py', 'login', 'login(a, b, c)')])
    rec = _rec('改 login', [LOGIN], ev)
    assert rec.drift == [] and _pair(rec, ONE).after_kind == 'contract'


def test_drift_not_recorded_when_equivalent_or_unparsable():
    ev = _ev([_declared('a.py', 'login', 'login(a,   b)'),
              _declared('a.py', 'logout', 'GET /api/x')])
    assert _rec('改文档', [LOGIN, LOGOUT], ev).drift == []


def test_drift_symbol_missing():
    ev = _ev([_declared(None, 'ghost', 'ghost(a)', status='unresolved', line=4)])
    rec = _rec('改文档', [LOGIN], ev)
    assert rec.drift == [DriftItem('module:m::ghost', 'symbol_missing', 'ghost(a)',
                                   'CONTRACT.json:4', '', '')]


def test_drift_symbol_missing_not_recorded_when_mentioned():
    ev = _ev([_declared(None, 'ghost', 'ghost(a)', status='unresolved')])
    rec = _rec('新增 ghost', [LOGIN], ev)
    assert rec.drift == []


def test_drift_resolved_path_not_selected_not_recorded():
    ev = _ev([_declared('other.py', 'f', 'f(a, b)')])
    rec = _rec('改文档', [LOGIN], ev)
    assert rec.drift == [] and _non_aspect(rec.missing) == []


@pytest.mark.parametrize('status', ['ambiguous', 'no_code', 'unchecked', 'unscanned'])
def test_drift_other_statuses_never_recorded(status):
    d = _declared(None, 'ghost', 'ghost(a)', status='unresolved')
    d.status = status
    rec = _rec('改文档', [LOGIN], _ev([d]))
    assert rec.drift == [] and _non_aspect(rec.missing) == []


def test_drift_sorted_by_entity():
    syms = [LOGIN, LOGOUT]
    ev = _ev([_declared('a.py', 'logout', 'logout(a, b)'),
              _declared('a.py', 'login', 'login(a)')])
    rec = _rec('改文档', syms, ev)
    assert [d.entity for d in rec.drift] == ['a.py::login', 'a.py::logout']


# ----- missing

def test_missing_merges_evidence_missing_sorted_and_keeps_blocking():
    blocking = MissingItem('files:unreadable', 'x', True)
    ev = _ev([], [], [MissingItem('zzz', 'z', False), blocking])
    rec = _rec('改 login', [LOGIN], ev)
    assert [m.key for m in _non_aspect(rec.missing)] == [
        'after:a.py::login', 'files:unreadable', 'zzz']
    assert blocking in rec.missing


def test_missing_empty_evidence_and_no_mention_is_empty():
    assert _non_aspect(_rec('改文档', [LOGIN]).missing) == []


# ----- 无适配器 / 确定性

def test_reconcile_with_openapi_origin_facts():
    code = TaskFacts('signature', 'api.py::login', 'def login(a, b):', 'api.py:3', 'openapi')
    sym = CodeSymbol('api.py', 'login', 'function', 'api.py::login', code)
    sf = TaskFacts('contract_signature', 'api.py::login', 'login(a, b, c)', 'spec.yaml:12', 'openapi')
    other = TaskFacts('signature', 'api.py::ping', 'def ping(a):', 'api.py:9', 'openapi')
    sym2 = CodeSymbol('api.py', 'ping', 'function', 'api.py::ping', other)
    sf2 = TaskFacts('contract_signature', 'api.py::ping', 'ping()', 'spec.yaml:20', 'openapi')
    note = TaskFacts('note', 'spec.yaml::notes', 'login 签名: login(a, b, c, d)', 'spec.yaml:30', 'openapi')
    ev = Evidence([], [Declared('api.py::login', 'api.py', 'login', 'login', 'm', 'resolved', sf, []),
                       Declared('api.py::ping', 'api.py', 'ping', 'ping', 'm', 'resolved', sf2, [])],
                  [RulingItem(0, None, note)], [], ['m'], [])
    rec = reconcile('改 login 的逻辑', ['api.py'], [sym, sym2], [], ev)
    p = _pair(rec, 'api.py::login')
    assert p.after_kind == 'ruling' and p.after is note and p.contract_ref is sf
    assert [d.entity for d in rec.drift] == ['api.py::ping']


def test_reconcile_deterministic():
    ev = _ev([_declared('a.py', 'logout', 'logout(a, b)')],
             [_ruling(0, 'login 签名: login(x)')])
    text = '改 login 的返回字段增加 user_id'
    assert _rec(text, [LOGIN, LOGOUT], ev) == _rec(text, [LOGIN, LOGOUT], ev)


def test_reconcile_hooks_placeholders_return_empty():
    from task_prompt import reconcile as mod
    assert mod._conflicts('', [], [], [], _ev(), []) == []
    assert mod._unowned_items(_ev()) == []
    assert mod._aspects([], [], [], _ev(), set()) == ([], [])
    rec = _rec('改 login', [LOGIN])
    assert [a.entity for a in rec.aspects] == [ONE]


# ---------------------------------------------------------------- 冲突

def _keys(rec, prefix=''):
    return [m.key for m in rec.missing if m.key.startswith(prefix)]


def _sym_ev(*rulings, **kw):
    return _ev(rulings=[_ruling(i, t) for i, t in enumerate(rulings)], **kw)


def _fct(kind, entity, text, src='a.py:3', origin='ast'):
    return TaskFacts(kind, entity, text, src, origin)


def _rec_f(text, symbols, evidence, facts=(), selected=('a.py',)):
    return reconcile(text, list(selected), symbols, list(facts), evidence)


# --- 返回字段

@pytest.mark.parametrize('req,conflict', [
    ('login 返回字段增加 c', True),
    ('login 的返回字段增加 a', False),
    ('login 删除返回字段 a', True),
    ('login 返回字段删除 b', True),
    ('login 返回字段删除 z', False),
    ('login 返回字段改为 a, c', True),
    ('login 返回字段改为 b, a', False),
    ('login 的逻辑改一下', False),
])
def test_conflict_returns_table(req, conflict):
    rec = _rec(req, [LOGIN], _sym_ev('返回字段: a, b'))
    got = [k for k in _keys(rec, 'conflict:')]
    assert got == (['conflict:0:a.py::login:returns'] if conflict else [])
    assert 'ruling_unchecked:0' not in _keys(rec)


def test_conflict_returns_is_blocking_and_reason():
    rec = _rec('login 返回字段增加 c', [LOGIN], _sym_ev('返回字段: a, b'))
    m = [x for x in rec.missing if x.key.startswith('conflict:')][0]
    assert m.blocking is True
    assert '裁决（CONTRACT.json:10）' in m.reason and '取代裁决[0]' in m.reason
    assert 'add c' in m.reason


# --- 签名

def test_conflict_signature_differs():
    ev = _sym_ev('login 签名: login(username, password)')
    rec = _rec('login 签名改为 login(username, password, device)', [LOGIN], ev)
    assert _keys(rec, 'conflict:') == ['conflict:0:a.py::login:signature']
    assert [x for x in rec.missing if x.key.startswith('conflict:')][0].blocking is True


def test_conflict_signature_equivalent_or_absent_or_unparsable():
    ev = _sym_ev('login 签名: login(username, password)')
    rec = _rec('login 签名改为 login(username, password)', [LOGIN], ev)
    assert _keys(rec, 'conflict:') == []
    rec = _rec('改 login 的逻辑', [LOGIN], ev)
    assert _keys(rec, 'conflict:') == []
    assert _keys(rec, 'ruling_unchecked') == []


def test_conflict_signature_none_equivalence_not_conflict():
    ev = _sym_ev('login 签名: login(a)')
    rec = _rec('login 签名改为 login', [LOGIN], ev)
    assert _keys(rec, 'conflict:') == []


# --- 参数

@pytest.mark.parametrize('req,conflict', [
    ('删除 login 的 timeout 参数', True),    # 由 PARAM_DELETE_BOUND_PATTERN 匹配，按句中符号绑定
    ('删除 logout 的 timeout 参数；login 加日志', False),  # 所删参数绑定给 logout，不算删 login 的
    ('删除 `timeout` 参数；login 加日志', False),            # 无符号前缀的写法与 login 不在同一句
    ('login 删除 timeout 参数', True),
    ('login 签名改为 login(a, b)', True),
    ('login 签名改为 login(a, timeout, x)', False),
    ('login 增加 x 参数', False),
])
def test_conflict_params_table(req, conflict):
    rec = _rec(req, [LOGIN], _sym_ev('login 必须保留 timeout 参数'))
    assert [k for k in _keys(rec, 'conflict:')] == (
        ['conflict:0:a.py::login:params'] if conflict else [])
    assert 'ruling_unchecked:0' not in _keys(rec)


def test_conflict_params_reason_and_blocking():
    rec = _rec('login 删除 timeout 参数', [LOGIN], _sym_ev('login 必须保留 timeout 参数'))
    m = [x for x in rec.missing if x.key.endswith(':params')][0]
    assert m.blocking is True and '参数 timeout 须保留' in m.reason


def test_conflict_params_global_ruling_checks_every_mentioned_symbol():
    ev = _sym_ev('所有接口必须保留 timeout 参数')
    rec = _rec('login 删除 timeout 参数；logout 删除 timeout 参数；其余不动', [LOGIN, LOGOUT], ev)
    assert _keys(rec, 'conflict:') == [
        'conflict:0:a.py::login:params', 'conflict:0:a.py::logout:params']


def test_conflict_params_only_for_sentence_mentioning_symbol():
    ev = _sym_ev('所有接口必须保留 timeout 参数')
    rec = _rec('login 保留 x 参数；logout 删除 timeout 参数', [LOGIN, LOGOUT], ev)
    assert _keys(rec, 'conflict:') == ['conflict:0:a.py::logout:params']


def test_conflict_params_bound_to_symbol_in_same_sentence():
    # 同一句里两个符号：所删参数按「<符号> 的」绑定，只有 logout 被判冲突
    ev = _sym_ev('所有接口必须保留 timeout 参数')
    rec = _rec('login 加日志，并删除 logout 的 timeout 参数', [LOGIN, LOGOUT], ev)
    assert _keys(rec, 'conflict:') == ['conflict:0:a.py::logout:params']
    rec = _rec('删除 login 的 timeout 参数；删除 logout 的 timeout 参数', [LOGIN, LOGOUT], ev)
    assert _keys(rec, 'conflict:') == [
        'conflict:0:a.py::login:params', 'conflict:0:a.py::logout:params']


@pytest.mark.parametrize('req,decl', [
    ('login(username, password) 去掉超时', True),
    ('login(a) 取消 x', True),
    ('login(1) 去掉超时', False),     # 字面量实参不是签名声明
])
def test_signature_decl_after_marker_removal_wording(req, decl):
    refs = [(LOGIN.entity, 'a.py', 'login')]
    assert (find_signature_decl(req, LOGIN.entity, refs) is not None) is decl


def test_param_delete_patterns_old_kept_and_bound_is_wider():
    import re
    assert config.PARAM_DELETE_PATTERN == (
        r'(?:删除|移除|去掉|去除|取消|removes?|drops?)\s*[`"“]?([A-Za-z_]\w*)[`"“]?\s*参数')
    bound = re.compile(config.PARAM_DELETE_BOUND_PATTERN, re.ASCII)
    for s in ('删除 timeout 参数', '去掉`timeout`参数', 'remove timeout 参数'):
        m = bound.search(s)
        assert m and m.group(1) is None and m.group(2) == 'timeout', s
    m = bound.search('删除 login 的 timeout 参数')
    assert m.group(1) == 'login' and m.group(2) == 'timeout'


# --- 错误码

def _code_ev(text='login 只许使用 AUTH_FAIL，禁止使用 OLD_CODE'):
    return _sym_ev(text)


@pytest.mark.parametrize('req,conflict', [
    ('login 失败时抛 AUTH_FAIL', False),
    ('login 失败时抛 NEW_CODE', True),
    ('login 失败时抛 OLD_CODE', True),
    ('login 失败时例如 FOO_BAR', False),
    ('login 不要使用 FOO_BAR', False),
    ('logout 抛 NEW_CODE', False),
    ('login 的逻辑改一下', False),
])
def test_conflict_error_codes_table(req, conflict, ):
    rec = _rec(req, [LOGIN, LOGOUT], _code_ev())
    assert _keys(rec, 'conflict:') == (['conflict:0:a.py::login'] if conflict else [])
    assert 'ruling_unchecked:0' not in _keys(rec)


def test_conflict_error_codes_reason():
    rec = _rec('login 抛 NEW_CODE', [LOGIN], _code_ev())
    m = [x for x in rec.missing if x.key == 'conflict:0:a.py::login'][0]
    assert m.blocking is True
    assert '错误码 NEW_CODE' in m.reason and 'AUTH_FAIL' in m.reason and 'OLD_CODE' in m.reason


def test_conflict_error_codes_from_declared_errors_and_raise_facts():
    d = _declared('a.py', 'login', 'login(a, b)')
    d.error_facts.append(_fct('contract_error', 'a.py::login', 'NEW_CODE', 'CONTRACT.json:7', 'contract'))
    rec = _rec('改 login', [LOGIN], _ev([d], [_ruling(0, 'login 只许使用 AUTH_FAIL')]))
    assert _keys(rec, 'conflict:') == ['conflict:0:a.py::login']
    ev = _sym_ev('login 只许使用 AUTH_FAIL')
    rec = _rec_f('改 login', [LOGIN], ev, [_fct('raise', 'a.py::login', 'raise Err("OTHER_CODE")')])
    assert _keys(rec, 'conflict:') == ['conflict:0:a.py::login']
    rec = _rec_f('改 login', [LOGIN], ev, [_fct('raise', 'a.py::login', 'raise Err("AUTH_FAIL")')])
    assert _keys(rec, 'conflict:') == []


def test_conflict_error_codes_only_forbidden_ruling():
    ev = _sym_ev('login 禁止使用 OLD_CODE')
    assert _keys(_rec('login 抛 ANY_CODE', [LOGIN], ev), 'conflict:') == []
    assert _keys(_rec('login 抛 OLD_CODE', [LOGIN], ev), 'conflict:') == ['conflict:0:a.py::login']


# --- ruling_unchecked 与取代

def test_ruling_unchecked_for_unrecognized_wording():
    rec = _rec('改 login', [LOGIN], _sym_ev('login 要记录日志'))
    m = [x for x in rec.missing if x.key.startswith('ruling_unchecked')]
    assert [(x.key, x.blocking) for x in m] == [('ruling_unchecked:0', False)]
    assert m[0].reason == '裁决 0 不是可自动核对的写法，请人工核对需求是否与它冲突'
    assert _keys(rec, 'conflict:') == []


def test_ruling_unchecked_not_when_not_mentioned_or_rule_applies_without_conflict():
    assert _keys(_rec('改 logout', [LOGIN, LOGOUT], _sym_ev('login 要记录日志')), 'ruling_unchecked') == []
    rec = _rec('login 返回字段增加 a', [LOGIN], _sym_ev('返回字段: a, b'))
    assert _keys(rec, 'ruling_unchecked') == [] and _keys(rec, 'conflict:') == []


def test_ruling_unchecked_global_without_mention_is_empty():
    assert _keys(_rec('改文档', [LOGIN], _sym_ev('要记录日志')), 'ruling_unchecked') == []


def test_ruling_unchecked_global_one_item_for_ruling():
    rec = _rec('改 login 和 logout', [LOGIN, LOGOUT], _sym_ev('要记录日志'))
    assert _keys(rec, 'ruling_unchecked') == ['ruling_unchecked:0']


def test_superseded_for_a_skips_conflict_and_unchecked_but_b_checked():
    syms = _two_syms()
    ev = _sym_ev('A.login 与 B.login 返回字段: a, b')
    rec = _rec('A.login 返回字段增加 c；B.login 返回字段增加 c\n取代裁决[0]，A.login 不再适用', syms, ev)
    assert _keys(rec, 'conflict:') == ['conflict:0:a.py::B.login:returns']
    ev2 = _sym_ev('A.login 与 B.login 要记录日志')
    rec = _rec('改 A.login 和 B.login\n取代裁决[0]，A.login 不再适用', syms, ev2)
    assert _keys(rec, 'ruling_unchecked') == ['ruling_unchecked:0']
    rec = _rec('改 A.login\n取代裁决[0]', syms, ev2)
    assert _keys(rec, 'ruling_unchecked') == [] and _keys(rec, 'conflict:') == []


def test_fully_superseded_gives_nothing():
    ev = _sym_ev('login 返回字段: a, b')
    rec = _rec('login 返回字段增加 c\n取代裁决[0]', [LOGIN], ev)
    assert _keys(rec, 'conflict:') == [] and _keys(rec, 'ruling_unchecked') == []


def test_conflict_and_unchecked_are_exclusive_per_ruling():
    rec = _rec('login 返回字段增加 c', [LOGIN], _sym_ev('返回字段: a, b', '要记录日志'))
    assert _keys(rec, 'conflict:') == ['conflict:0:a.py::login:returns']
    assert _keys(rec, 'ruling_unchecked') == ['ruling_unchecked:1']


def test_conflict_multiple_kinds_for_one_ruling():
    ev = _sym_ev('login 签名: login(a, b)，返回字段: x，必须保留 timeout 参数，只许 AUTH_FAIL')
    rec = _rec('login 抛 NEW_CODE，签名改为 login(a, b, c) 返回字段增加 y', [LOGIN], ev)
    assert _keys(rec, 'conflict:') == [
        'conflict:0:a.py::login', 'conflict:0:a.py::login:params',
        'conflict:0:a.py::login:returns', 'conflict:0:a.py::login:signature']


# ---------------------------------------------------------------- 模块归属 / missing

def test_unowned_items_and_empty():
    ev = _ev()
    ev.unowned = ['z.py', 'a/b.py']
    rec = _rec('改文档', [], ev)
    assert [(m.key, m.reason, m.blocking) for m in rec.missing] == [
        ('module:a/b.py', '文件不属于 CONTRACT.json 里任何模块', False),
        ('module:z.py', '文件不属于 CONTRACT.json 里任何模块', False)]
    assert not any(m.key.startswith('module:') for m in _rec('改文档', [LOGIN]).missing)


def test_evidence_blocking_missing_kept_as_is_with_conflicts_sorted():
    blocking = MissingItem('files:unreadable', 'x', True)
    rec = _rec('login 返回字段增加 c', [LOGIN], _ev([], [_ruling(0, '返回字段: a')], [blocking]))
    keys = [m.key for m in rec.missing]
    assert keys == sorted(keys) and blocking in rec.missing
    assert 'conflict:0:a.py::login:returns' in keys


# ---------------------------------------------------------------- 三态

def _fsym(sig_text, name='f', path='a.py'):
    return _csym(path, name, sig_text)


def _doc(text, name='f', path='a.py', kind='docstring'):
    return TaskFacts(kind, '%s::%s' % (path, name), text, path + ':2', 'ast')


def _asp(sig, texts=(), facts=(), evidence=None, name='f'):
    sym = _fsym(sig, name)
    fs = [_doc(t, name) for t in texts] + list(facts)
    rec = reconcile('改文档', ['a.py'], [sym], fs, evidence or _ev())
    assert len(rec.aspects) == 1
    return rec.aspects[0], {m.key: m for m in rec.missing}


E_, N_, U_ = '有证据', '明确不适用', '未知'


def test_aspect_input_table():
    a, miss = _asp('def f():')
    assert a.input == E_ and 'a.py::f:input' not in miss
    a, _ = _asp('def f()', ['"""无参数"""'])
    assert a.input == N_
    a, _ = _asp('def f(self):', ['该函数无参数'])
    assert a.input == N_
    a, miss = _asp('def f(x):', ['无参数'])
    assert a.input == U_ and '证据矛盾' in miss['a.py::f:input'].reason
    a, miss = _asp('def f(x):', ['x 是数字'])
    assert a.input == E_


def test_aspect_input_unknown_when_signature_missing():
    sym = _csym('a.py', 'f', None)
    rec = reconcile('改文档', ['a.py'], [sym], [], _ev())
    assert rec.aspects[0].input == U_
    assert {m.key: m.reason for m in rec.missing}['a.py::f:input'] == 'input未知'
    rec = reconcile('改文档', ['a.py'], [sym], [_doc('无参数')], _ev())
    assert rec.aspects[0].input == N_


def test_aspect_output_table():
    a, miss = _asp('def f(x):')
    assert a.output == U_ and miss['a.py::f:output'].reason == 'output未知'
    a, miss = _asp('def f(x) -> None:')
    assert a.output == E_ and 'a.py::f:output' not in miss
    a, _ = _asp('def f(x):', ['无返回值'])
    assert a.output == N_
    a, _ = _asp('def f(x) -> None:', ['无返回值'])
    assert a.output == N_
    a, miss = _asp('def f(x) -> dict:', ['无返回值'])
    assert a.output == U_ and '证据矛盾' in miss['a.py::f:output'].reason
    a, _ = _asp('def f(x):', ['返回用户信息'])
    assert a.output == E_
    a, miss = _asp('def f(x):', ['不返回空列表'])
    assert a.output == U_ and miss['a.py::f:output'].reason == 'output未知'
    a, miss = _asp('def f(x):', ['无返回值，返回用户'])
    assert a.output == U_ and '证据矛盾' in miss['a.py::f:output'].reason
    a, _ = _asp('def f(x):', ['Returns: None'])
    assert a.output == N_


def test_aspect_exception_table():
    a, miss = _asp('def f(x):')
    assert a.exception == U_
    assert miss['a.py::f:exception'].reason == '未见直接 raise（不等于不抛异常）'
    a, _ = _asp('def f(x):', facts=[_fct('raise', 'a.py::f', 'raise ValueError()')])
    assert a.exception == E_
    a, _ = _asp('def f(x):', ['不抛异常'])
    assert a.exception == N_
    a, miss = _asp('def f(x):', ['不抛出 ValueError'])
    assert a.exception == U_ and miss['a.py::f:exception'].reason.startswith('未见直接 raise')
    a, miss = _asp('def f(x):', ['不抛异常'], [_fct('raise', 'a.py::f', 'raise E()')])
    assert a.exception == U_ and '证据矛盾' in miss['a.py::f:exception'].reason
    a, _ = _asp('def f(x):', facts=[_fct('contract_error', 'a.py::f', 'AUTH_FAIL', 'CONTRACT.json:3', 'contract')])
    assert a.exception == E_
    d = _declared('a.py', 'f', 'f(x)')
    d.error_facts.append(_fct('contract_error', 'a.py::f', 'AUTH_FAIL', 'CONTRACT.json:3', 'contract'))
    a, _ = _asp('def f(x):', evidence=_ev([d]))
    assert a.exception == E_


@pytest.mark.parametrize('text,state', [
    ('"""Example"""', U_), ('"""示例："""', U_), ('"""Examples:"""', U_),
    ('"""Example\n\n    Other"""', U_),
    ('"""例如 f(1)"""', E_), ('"""示例：f(1)"""', E_),
    ('"""Examples:\n    >>> f(1)\n    2"""', E_),
    ('无例子', N_), ('无需例子', N_),
])
def test_aspect_examples_table(text, state):
    a, miss = _asp('def f(x):', [text])
    assert a.examples == state
    if state == U_:
        assert miss['a.py::f:examples'].reason == 'examples未知'


@pytest.mark.parametrize('text', [
    'Examples:', 'Examples:\n', 'Example', 'Examples', '示例：', 'Example:',
    'Examples:\nlogin(1)',
])
def test_aspect_examples_title_only_is_unknown_not_contradiction(text):
    a, miss = _asp('def f(x):', ['"""%s"""' % text])
    assert a.examples == U_
    assert miss['a.py::f:examples'].reason == 'examples未知'
    assert '证据矛盾' not in miss['a.py::f:examples'].reason


@pytest.mark.parametrize('text', [
    'Examples: login(1)', 'Example login(1)', '例如 login(1)', '示例：login(1)',
])
def test_aspect_examples_with_content_is_evidence(text):
    a, miss = _asp('def f(x):', ['"""%s"""' % text])
    assert a.examples == E_
    assert 'a.py::f:examples' not in miss


def test_aspect_examples_title_only_with_example_fact_is_evidence():
    a, miss = _asp('def f(x):', ['"""Examples:"""'], [_fct('example', 'a.py::f', '>>> f(1)\n2')])
    assert a.examples == E_ and 'a.py::f:examples' not in miss


def test_config_example_content_pattern_value():
    assert config.EXAMPLE_CONTENT_PATTERN == (
        r'(?:例如|示例|Examples?(?![A-Za-z]))[ \t]*(?:[:：,，][ \t]*)?(?![:：,，])[^\s:：,，]')
    assert config.EXAMPLE_TEXT_PATTERN == (
        r'(?:例如|示例|Examples?)[ \t]*(?:[:：,，][ \t]*)?(?![:：,，])[^\s:：,，]')


def test_aspect_examples_from_example_fact_and_contradiction():
    a, _ = _asp('def f(x):', facts=[_fct('example', 'a.py::f', '>>> f(1)\n2')])
    assert a.examples == E_
    a, miss = _asp('def f(x):', ['无例子'], [_fct('example', 'a.py::f', '>>> f(1)\n2')])
    assert a.examples == U_ and '证据矛盾' in miss['a.py::f:examples'].reason


def test_aspect_uses_contract_behavior_text():
    a, _ = _asp('def f(x):', facts=[_fct('contract_behavior', 'a.py::f', '无返回值', 'CONTRACT.json:4', 'contract')])
    assert a.output == N_
    ev = _ev()
    ev.facts.append(_fct('contract_behavior', 'a.py::f', '无参数', 'CONTRACT.json:4', 'contract'))
    a, _ = _asp('def f():', evidence=ev)
    assert a.input == N_


def test_aspect_clause_normalization():
    a, _ = _asp('def f()', ['  该函数  无参数 .'])
    assert a.input == N_
    a, _ = _asp('def f()', ['其他说明，本函数无返回值。'])
    assert a.output == N_


def test_aspects_selection_mentioned_only_else_all_sorted_functions_only():
    cls = _csym('a.py', 'C', 'class C:', kind='class')
    syms = [LOGOUT, LOGIN, cls, _csym('b.py', 'g', 'def g():')]
    rec = reconcile('改文档', ['a.py'], syms, [], _ev())
    assert [a.entity for a in rec.aspects] == ['a.py::login', 'a.py::logout']
    rec = reconcile('改 logout', ['a.py'], syms, [], _ev())
    assert [a.entity for a in rec.aspects] == ['a.py::logout']
    assert all(m.key.startswith('a.py::logout:') or m.key.startswith('after:')
               for m in rec.missing)


def test_aspect_missing_keys_format_and_nonblocking():
    rec = reconcile('改文档', ['a.py'], [_fsym('def f(x):')], [], _ev())
    assert [m.key for m in rec.missing] == [
        'a.py::f:examples', 'a.py::f:exception', 'a.py::f:output']
    assert not any(m.blocking for m in rec.missing)


# ---------------------------------------------------------------- 无适配器 / 确定性（第3项）

def test_openapi_origin_conflict_and_aspects_without_adapters():
    code = TaskFacts('signature', 'api.py::login', 'def login(a, b) -> dict:', 'api.py:3', 'openapi')
    sym = CodeSymbol('api.py', 'login', 'function', 'api.py::login', code)
    note = TaskFacts('note', 'spec.yaml::notes', 'login 返回字段: a, b', 'spec.yaml:30', 'openapi')
    doc = TaskFacts('docstring', 'api.py::login', '"""无返回值"""', 'api.py:4', 'openapi')
    ev = Evidence([], [], [RulingItem(0, None, note)], [], [], ['x.py'])
    rec = reconcile('login 返回字段增加 c', ['api.py'], [sym], [doc], ev)
    keys = [m.key for m in rec.missing]
    assert 'conflict:0:api.py::login:returns' in keys
    assert 'module:x.py' in keys
    assert 'api.py::login:output' in keys
    assert rec.aspects[0].output == '未知'
    assert rec == reconcile('login 返回字段增加 c', ['api.py'], [sym], [doc], ev)
