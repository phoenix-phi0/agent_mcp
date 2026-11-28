from __future__ import annotations

import dataclasses
import json

import pytest

from task_prompt import config
from task_prompt import models
from task_prompt.models import (
    STATE_EVIDENCE,
    STATE_NA,
    STATE_UNKNOWN,
    STATES,
    CodeSymbol,
    Declared,
    DriftItem,
    Evidence,
    LintItem,
    MissingItem,
    RulingItem,
    TaskFacts,
    ToolError,
    category_of,
    empty_evidence,
    entity_id,
    json_safe_line,
)

ALL_KINDS = (
    'signature', 'docstring', 'raise', 'import', 'example',
    'contract_signature', 'contract_behavior', 'contract_error', 'contract_use',
    'note',
)


def _fact(**over):
    base = dict(kind='signature', entity='a.py::f', text='def f(x):',
                src='a.py:1', origin='ast')
    base.update(over)
    return TaskFacts(**base)


# ---------- 验收 1：TaskFacts ----------

def test_taskfacts_valid_and_ref_defaults_empty():
    f = _fact()
    assert f.ref == ''
    assert f.origin == 'ast'


def test_taskfacts_is_frozen():
    f = _fact()
    with pytest.raises(dataclasses.FrozenInstanceError):
        f.text = 'changed'


def test_taskfacts_invalid_kind_raises():
    with pytest.raises(ValueError):
        _fact(kind='bogus')


@pytest.mark.parametrize('origin', ['Bad Name', '1x', ''])
def test_taskfacts_invalid_origin_raises(origin):
    with pytest.raises(ValueError):
        _fact(origin=origin)


def test_taskfacts_open_origin_accepted():
    assert _fact(origin='openapi').origin == 'openapi'


@pytest.mark.parametrize('kind', ALL_KINDS)
def test_taskfacts_all_ten_kinds_constructible(kind):
    assert _fact(kind=kind).kind == kind


# ---------- 验收 2：to_dict ----------

def test_missing_item_to_dict_key_order_and_bool():
    d = MissingItem(key='k', reason='r', blocking=True).to_dict()
    assert list(d.keys()) == ['key', 'reason', 'blocking']
    assert d['blocking'] is True
    d2 = MissingItem(key='k', reason='r', blocking=False).to_dict()
    assert d2['blocking'] is False
    assert isinstance(d2['blocking'], bool)


def test_lint_item_to_dict_key_order():
    d = LintItem(rule='vague', where='change_text:3').to_dict()
    assert list(d.keys()) == ['rule', 'where']
    assert d == {'rule': 'vague', 'where': 'change_text:3'}


def test_drift_item_to_dict_field_order():
    item = DriftItem(entity='a.py::f', kind='signature_mismatch',
                     contract_text='c', contract_src='CONTRACT.json:4',
                     code_text='k', code_src='a.py:1')
    d = item.to_dict()
    assert list(d.keys()) == [
        'entity', 'kind', 'contract_text', 'contract_src', 'code_text', 'code_src',
    ]


def test_drift_item_invalid_kind_raises():
    with pytest.raises(ValueError):
        DriftItem(entity='e', kind='other', contract_text='', contract_src='',
                  code_text='', code_src='')


def test_drift_item_symbol_missing_with_empty_code_constructible():
    item = DriftItem(entity='a.py::f', kind='symbol_missing',
                     contract_text='c', contract_src='CONTRACT.json:4',
                     code_text='', code_src='')
    assert item.to_dict()['code_text'] == ''


# ---------- 验收 3：CodeSymbol / Declared ----------

def test_code_symbol_invalid_kind_raises():
    with pytest.raises(ValueError):
        CodeSymbol(path='a.py', qualname='C.m', kind='method',
                   entity='a.py::C.m', signature=None)


def test_code_symbol_signature_none_constructible():
    s = CodeSymbol(path='a.py', qualname='f', kind='function',
                   entity='a.py::f', signature=None)
    assert s.signature is None


@pytest.mark.parametrize('status', [
    'resolved', 'unresolved', 'ambiguous', 'no_code', 'unchecked', 'unscanned',
])
def test_declared_all_six_statuses_constructible(status):
    d = Declared(entity='m::f', path=None, qualname=None, label='f',
                 module='m', status=status, signature_fact=_fact(),
                 error_facts=[])
    assert d.status == status


def test_declared_invalid_status_raises():
    with pytest.raises(ValueError):
        Declared(entity='m::f', path=None, qualname=None, label='f',
                 module='m', status='bad', signature_fact=_fact(),
                 error_facts=[])


# ---------- 验收 4：ToolError ----------

def test_tool_error_is_exception_with_code_and_message():
    err = ToolError('ARGS_INVALID', 'x')
    assert isinstance(err, Exception)
    assert err.code == 'ARGS_INVALID'
    assert err.message == 'x'
    assert str(err) == 'x'


def test_tool_error_can_be_raised_and_caught():
    with pytest.raises(ToolError) as info:
        raise ToolError('ROOT_INVALID', 'bad root')
    assert info.value.code == 'ROOT_INVALID'
    assert info.value.message == 'bad root'


# ---------- 验收 5：empty_evidence / 三态 ----------

def test_empty_evidence_returns_independent_objects():
    a = empty_evidence()
    b = empty_evidence()
    assert a is not b
    for name in ('facts', 'declared', 'rulings', 'missing',
                 'module_names', 'unowned'):
        assert getattr(a, name) == []
        assert getattr(b, name) == []
    assert a.facts is not b.facts
    assert isinstance(a, Evidence)


def test_empty_evidence_append_does_not_leak():
    a = empty_evidence()
    b = empty_evidence()
    a.facts.append(_fact())
    assert b.facts == []
    assert len(a.facts) == 1


def test_evidence_requires_all_fields():
    with pytest.raises(TypeError):
        Evidence()  # type: ignore[call-arg]


def test_state_constants_values():
    assert STATE_EVIDENCE == '有证据'
    assert STATE_NA == '明确不适用'
    assert STATE_UNKNOWN == '未知'
    assert STATES == ('有证据', '明确不适用', '未知')
    assert models.STATES == STATES


# ---------- 验收 6：entity_id / category_of / json_safe_line ----------

def test_entity_id_joins_path_and_qualname():
    assert entity_id('a/b.py', 'Foo.bar') == 'a/b.py::Foo.bar'


@pytest.mark.parametrize('kind,expected', [
    ('docstring', '算法细节/行为'),
    ('raise', '算法细节/行为'),
    ('contract_behavior', '算法细节/行为'),
    ('contract_error', '算法细节/行为'),
    ('signature', '输入输出'),
    ('contract_signature', '输入输出'),
    ('example', '例子'),
    ('import', '后置条件'),
    ('contract_use', '后置条件'),
    ('note', None),
    ('xyz', None),
])
def test_category_of_table(kind, expected):
    assert category_of(kind) == expected


def test_category_of_results_in_category_order():
    for kind in ALL_KINDS:
        result = category_of(kind)
        if result is not None:
            assert result in config.CATEGORY_ORDER


def test_json_safe_line_lone_surrogate_and_line_separator():
    result = json_safe_line('a\ud800b\u2028')
    assert result == 'a\\ud800b\\u2028'
    assert json.loads('"' + result + '"') == 'a\ud800b\u2028'


@pytest.mark.parametrize('ch', ['\udfff', '\u0085', '\u2029'])
def test_json_safe_line_single_special_char(ch):
    s = 'a' + ch + 'b'
    result = json_safe_line(s)
    assert ch not in result
    assert json.loads('"' + result + '"') == s
    result.encode('utf-8')
    assert len(result.splitlines()) == 1


def test_json_safe_line_no_escape_returns_same_object():
    s = '中文普通 emoji \U0001F600 abc'
    assert json_safe_line(s) is s
    literal = 'a\\nb'
    assert json_safe_line(literal) is literal


def test_json_safe_line_json_dumps_roundtrip():
    s = 'a\ud800b\u2028c\u0085d'
    dumped = json.dumps(s, ensure_ascii=False)
    assert json.loads(json_safe_line(dumped)) == s


# ================= 第3项：边界用例补充 =================

@pytest.mark.parametrize('origin', ['a', 'a1_b'])
def test_taskfacts_origin_valid_edge(origin):
    assert _fact(origin=origin).origin == origin


@pytest.mark.parametrize('origin', ['A', 'a-b', 'a b', '_a', 'a\n'])
def test_taskfacts_origin_rejects_bad_forms(origin):
    with pytest.raises(ValueError):
        _fact(origin=origin)


def test_taskfacts_empty_kind_raises():
    with pytest.raises(ValueError):
        _fact(kind='')


def test_taskfacts_equal_and_hashable():
    a, b = _fact(), _fact()
    assert a == b
    assert hash(a) == hash(b)
    assert len({a, b}) == 1


def test_taskfacts_lone_surrogate_text_unchanged():
    f = _fact(text='\ud800')
    assert f.text == '\ud800'


@pytest.mark.parametrize('kind', ['signature_mismatch', 'symbol_missing'])
def test_drift_item_both_kinds_to_dict(kind):
    d = DriftItem('e', kind, 'ct', 'cs', 'kt', 'ks').to_dict()
    assert d == {'entity': 'e', 'kind': kind, 'contract_text': 'ct',
                 'contract_src': 'cs', 'code_text': 'kt', 'code_src': 'ks'}


def test_missing_item_blocking_true_is_bool_true():
    assert MissingItem('k', 'r', blocking=True).to_dict()['blocking'] is True


def test_declared_is_mutable():
    d = Declared('m::f', None, None, 'f', 'm', 'unchecked', _fact(), [])
    new = _fact(text='def g():')
    d.signature_fact = new
    assert d.signature_fact is new
    d.status = 'ambiguous'
    assert d.status == 'ambiguous'


@pytest.mark.parametrize('status,path', [('resolved', 'a.py'), ('unresolved', None),
                                         ('no_code', None)])
def test_declared_path_status_not_validated(status, path):
    d = Declared('m::f', path, None, 'f', 'm', status, _fact(), [])
    assert d.path == path and d.error_facts == []


def test_ruling_item_construct():
    f = _fact(kind='note')
    r0 = RulingItem(0, None, f)
    r1 = RulingItem(1, 'f', f)
    assert (r0.index, r0.symbol, r0.fact) == (0, None, f)
    assert (r1.index, r1.symbol, r1.fact) == (1, 'f', f)


def test_evidence_manual_construct_keeps_same_lists():
    lists = [[_fact()], [], [], [], ['m'], ['x.py']]
    e = Evidence(*lists)
    assert e.facts is lists[0]
    assert e.declared is lists[1]
    assert e.rulings is lists[2]
    assert e.missing is lists[3]
    assert e.module_names is lists[4]
    assert e.unowned is lists[5]


def test_empty_evidence_three_calls_no_shared_lists():
    names = ('facts', 'declared', 'rulings', 'missing', 'module_names', 'unowned')
    evs = [empty_evidence() for _ in range(3)]
    objs = [getattr(e, n) for e in evs for n in names]
    for i in range(len(objs)):
        assert objs[i] == []
        for j in range(i + 1, len(objs)):
            assert objs[i] is not objs[j]


@pytest.mark.parametrize('kind', ['nope', '', 'Signature'])
def test_category_of_unknown_is_none(kind):
    assert category_of(kind) is None


@pytest.mark.parametrize('kind,expected', [
    ('signature', '输入输出'), ('docstring', '算法细节/行为'),
    ('raise', '算法细节/行为'), ('import', '后置条件'),
    ('example', '例子'), ('contract_signature', '输入输出'),
    ('contract_behavior', '算法细节/行为'), ('contract_error', '算法细节/行为'),
    ('contract_use', '后置条件'), ('note', None),
])
def test_category_of_ten_kinds(kind, expected):
    assert category_of(kind) == expected


def test_json_safe_line_empty_same_object():
    s = ''
    assert json_safe_line(s) is s


def test_json_safe_line_only_nel():
    r = json_safe_line('\x85')
    assert r == '\\u0085'
    assert json.loads('"' + r + '"') == '\x85'


def test_json_safe_line_repeated_separators_roundtrip():
    s = '   x  '
    r = json_safe_line(s)
    assert json.loads('"' + r + '"') == s


def test_json_safe_line_output_has_no_unsafe_chars():
    # 高低代理之间隔开，避免 json.loads 把相邻转义合并成一个合法字符
    s = 'a'.join(chr(c) for c in (0xd800, 0xdbff, 0xdc00, 0xdfff, 0x85, 0x2028, 0x2029)) + 'ok'
    r = json_safe_line(s)
    for ch in r:
        o = ord(ch)
        assert not (0xD800 <= o <= 0xDFFF)
        assert o not in (0x85, 0x2028, 0x2029)
    assert json.loads('"' + r + '"') == s


def test_json_safe_line_surrogate_hex_lowercase():
    assert json_safe_line('\ud800') == '\\ud800'
    assert json_safe_line('\udc00') == '\\udc00'
    assert json_safe_line('a\udc00b\ud800') == 'a\\udc00b\\ud800'


@pytest.mark.parametrize('code', [
    'ARGS_INVALID', 'NOT_IMPLEMENTED', 'ROOT_INVALID', 'CHANGE_PATH_UNREADABLE',
    'FILES_INVALID', 'CONTRACT_INVALID', 'OUTPUT_TOO_LARGE', 'INTERNAL_ERROR',
])
def test_tool_error_all_codes(code):
    with pytest.raises(ToolError) as info:
        raise ToolError(code, 'msg ' + code)
    assert info.value.code == code
    assert info.value.message == 'msg ' + code
