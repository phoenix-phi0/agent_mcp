from __future__ import annotations

import pytest

from task_prompt import config
from task_prompt.models import LintItem
from task_prompt.text_lint import lint_text


def rules(items):
    return [(i.rule, i.where) for i in items]


def test_vague_words_per_line():
    r = rules(lint_text('应该做\n尽量做'))
    assert r == [
        ('vague_word:应该', 'change_text:1'),
        ('vague_word:尽量', 'change_text:2'),
    ]


def test_backtick_and_plain_fence_not_excluded():
    r = rules(lint_text('用 `应该`\n```python\n应该\n```'))
    assert ('vague_word:应该', 'change_text:1') in r
    assert ('vague_word:应该', 'change_text:3') in r


def test_short_quote_lines_excluded():
    assert lint_text('> 应该') == []
    assert lint_text('> 尽量') == []


def test_quote_fence_excluded_and_after_fence_checked():
    text = '```quote\n应该\n```\n应该'
    assert rules(lint_text(text)) == [('vague_word:应该', 'change_text:4')]


def test_indented_quote_fence_and_trailing_cr():
    text = '  ```quote\r\n应该\n  ```\n尽量'
    assert rules(lint_text(text)) == [('vague_word:尽量', 'change_text:4')]


def test_quote_fence_with_extra_text_is_not_a_fence():
    r = rules(lint_text('```quoted\n应该\n```'))
    assert r == [('vague_word:应该', 'change_text:2')]


def test_unclosed_quote_fence_to_end():
    assert lint_text('先写\n```quote\n应该\n尽量\n应该') == []


def test_same_sentence_outside_boundary_still_reported():
    sentence = '该函数应该返回列表'
    assert lint_text('> ' + sentence) == []
    assert rules(lint_text(sentence)) == [('vague_word:应该', 'change_text:1')]


def test_gt_must_be_first_char():
    assert rules(lint_text(' > 应该')) == [('vague_word:应该', 'change_text:1')]


def test_custom_aliases():
    a = {'lint_text': ['check_text']}
    r = rules(lint_text('用 check_text 和 `check_text`', aliases=a))
    assert r == [('alias:check_text->lint_text', 'change_text:1')]
    assert lint_text('check_text_all', aliases=a) == []
    assert lint_text('xcheck_text', aliases=a) == []


def test_default_aliases_empty():
    assert config.IDENTIFIER_ALIASES == {}
    assert lint_text('check_text') == []


def test_monkeypatched_default_aliases(monkeypatch):
    monkeypatch.setattr(config, 'IDENTIFIER_ALIASES', {'lint_text': ('check_text',)})
    assert rules(lint_text('a\ncheck_text')) == [
        ('alias:check_text->lint_text', 'change_text:2')
    ]


def test_chinese_alias_substring_and_empty_alias():
    a = {'登录': ['登入', '']}
    assert rules(lint_text('请登入系统', aliases=a)) == [
        ('alias:登入->登录', 'change_text:1')
    ]
    assert rules(lint_text('用户登入过', aliases=a)) != []


def test_alias_in_quote_excluded():
    assert lint_text('> check_text', aliases={'x': ['check_text']}) == []


def test_custom_label():
    r = lint_text('应该', label='template:验收条件')
    assert r == [LintItem('vague_word:应该', 'template:验收条件:1')]


def test_lone_surrogate():
    r = rules(lint_text('ok\n> a\ud800b\n```quote\n\udc00\n```\nx\ud800'))
    assert ('lone_surrogate', 'change_text:2') in r
    assert ('lone_surrogate', 'change_text:4') in r
    assert ('lone_surrogate', 'change_text:6') in r
    assert len(r) == 3


def test_lone_surrogate_with_vague_word_does_not_crash():
    r = rules(lint_text('应该\ud800'))
    assert r == [
        ('lone_surrogate', 'change_text:1'),
        ('vague_word:应该', 'change_text:1'),
    ]


def test_deterministic_empty_and_dedup_sorting():
    text = '尽量 应该 应该\n应该'
    first = lint_text(text)
    assert first == lint_text(text)
    assert lint_text('') == []
    assert rules(first) == [
        ('vague_word:尽量', 'change_text:1'),
        ('vague_word:应该', 'change_text:1'),
        ('vague_word:应该', 'change_text:2'),
    ]


def test_sorted_by_line_then_rule():
    r = lint_text('x\n应该 \ud800 尽量\n', aliases={})
    assert [i.rule for i in r] == [
        'lone_surrogate', 'vague_word:尽量', 'vague_word:应该'
    ]
    assert all(i.where == 'change_text:2' for i in r)


# ---- orphan_otherwise ----

def orphan(text):
    return [i.where for i in lint_text(text) if i.rule == 'orphan_otherwise']


@pytest.mark.parametrize('text', [
    '如果无权限则报错，否则返回数据',
    '当无权限时报错，否则返回数据',
])
def test_otherwise_with_condition_in_same_sentence(text):
    assert orphan(text) == []


def test_lone_otherwise_reported_with_line():
    assert orphan('否则返回错误') == ['change_text:1']
    assert orphan('先写好\n\n否则返回错误') == ['change_text:3']


def test_previous_condition_sentence_counts():
    assert orphan('如果无权限则报错。\n否则返回错误') == []
    assert orphan('如果无权限则报错。否则返回错误') == []
    # 空行不影响“上一个非空句子”
    assert orphan('如果无权限则报错。\n\n否则返回错误') == []


def test_previous_sentence_without_condition_reported():
    assert orphan('先查询数据。\n否则返回错误') == ['change_text:2']
    # 条件句不是紧邻的上一句时不算
    assert orphan('如果无权限则报错。\n先查询数据。\n否则返回错误') == ['change_text:3']


@pytest.mark.parametrize('text', [
    '需要登录，否则返回错误',
    '若干项，否则忽略',
    'verify 后否则报错',
    'notify_if_ready 否则报错',
])
def test_non_condition_words_still_orphan(text):
    assert orphan(text) == ['change_text:1']


@pytest.mark.parametrize('text', [
    'if x, 否则 y',
    'when ready 否则 y',
    'IF x 否则 y',
    'When ready 否则 y',
    'unless x 否则 y',
])
def test_english_conditions(text):
    assert orphan(text) == []


def test_condition_after_otherwise_does_not_count():
    assert orphan('否则报错，如果有权限则返回') == ['change_text:1']


def test_multiple_otherwise_in_one_sentence():
    # 第二个「否则」之前的文字含条件（整段前缀），第一个孤立 → 该行仍报
    assert orphan('先做事，否则报错，如果有权限则返回，否则忽略') == ['change_text:1']
    assert orphan('如果A则B，否则C，否则D') == []


def test_quote_lines_excluded_and_not_previous_sentence():
    assert orphan('> 否则返回错误') == []
    assert orphan('```quote\n否则返回错误\n```') == []
    # 引用行里的条件不当作上一句
    assert orphan('> 如果无权限则报错\n否则返回错误') == ['change_text:2']
    # 引用行不影响其他行
    assert orphan('> 否则 a\n否则 b\n```quote\n否则 c\n```\n否则 d') == [
        'change_text:2', 'change_text:6'
    ]


def test_unclosed_quote_fence_excludes_rest():
    assert orphan('否则 a\n```quote\n否则 b') == ['change_text:1']


def test_otherwise_result_dedup_and_label():
    items = lint_text('否则 a，否则 b', label='template:验收条件')
    assert rules(items) == [('orphan_otherwise', 'template:验收条件:1')]


def test_condition_patterns_read_from_config(monkeypatch):
    assert orphan('如果x，否则y') == []
    monkeypatch.setattr(config, 'CONDITION_PATTERNS', (r'zzz',))
    assert orphan('如果x，否则y') == ['change_text:1']
    assert orphan('zzz x，否则y') == []


# ---- 边界补充 ----
def test_empty_and_deterministic_and_order_independent():
    assert lint_text('') == []
    t = '应该\n尽量'
    assert lint_text(t) == lint_text(t)
    a = lint_text('应该')
    lint_text('尽量\n否则')
    assert lint_text('应该') == a


def test_vague_word_line_numbers_with_blank_lines():
    r = rules(lint_text('a\n应该\n\n尽量'))
    assert r == [('vague_word:应该', 'change_text:2'), ('vague_word:尽量', 'change_text:4')]


def test_results_sorted_by_line_then_rule_and_deduped():
    items = lint_text('尽量应该\n否则\n应该应该', aliases={})
    keys = [(int(i.where.rsplit(':', 1)[1]), i.rule) for i in items]
    assert keys == sorted(keys)
    assert len(keys) == len(set(keys))
    assert [k for k in keys if k[0] == 3] == [(3, 'vague_word:应该')]
    assert (2, 'orphan_otherwise') in keys


def test_indented_quote_fence_excluded():
    assert lint_text('  ```quote\n应该\n```') == []


def test_quote_fence_with_extra_info_not_a_quote_fence():
    r = rules(lint_text('```quote extra\n应该\n```'))
    assert ('vague_word:应该', 'change_text:2') in r


def test_python_fence_not_excluded_again():
    assert ('vague_word:应该', 'change_text:2') in rules(lint_text('```python\n应该\n```'))


def test_lines_after_quote_fence_close_checked():
    r = rules(lint_text('```quote\n应该\n```\n应该'))
    assert r == [('vague_word:应该', 'change_text:4')]


def test_two_quote_fences_in_one_text():
    t = '```quote\n应该\n```\n尽量\n```quote\n应该\n```'
    assert rules(lint_text(t)) == [('vague_word:尽量', 'change_text:4')]


def test_quote_line_followed_by_plain_line():
    assert rules(lint_text('> 应该\n应该')) == [('vague_word:应该', 'change_text:2')]


def test_space_before_gt_is_not_quote_line():
    assert rules(lint_text(' > 应该')) == [('vague_word:应该', 'change_text:1')]


def test_lone_surrogate_in_quote_line_and_fence():
    assert rules(lint_text('> 应该\ud800')) == [('lone_surrogate', 'change_text:1')]
    r = rules(lint_text('```quote\n应该\ud800\n```'))
    assert r == [('lone_surrogate', 'change_text:2')]


def test_lone_surrogate_does_not_hide_other_rules():
    r = rules(lint_text('应该\ud800'))
    assert ('lone_surrogate', 'change_text:1') in r
    assert ('vague_word:应该', 'change_text:1') in r


def test_alias_ascii_word_boundaries_extra():
    al = {'canon': ['check']}
    assert lint_text('a_check', aliases=al) == []
    assert lint_text('check_', aliases=al) == []
    assert rules(lint_text('check.', aliases=al)) == [('alias:check->canon', 'change_text:1')]


def test_alias_cjk_substring():
    r = rules(lint_text('请登入系统', aliases={'login': ['登入']}))
    assert r == [('alias:登入->login', 'change_text:1')]


def test_alias_empty_dict_and_override_default(monkeypatch):
    monkeypatch.setattr(config, 'IDENTIFIER_ALIASES', {'a': ('foo',)})
    assert lint_text('foo', aliases={}) == []
    assert lint_text('foo', aliases={'b': ['bar']}) == []
    assert rules(lint_text('bar', aliases={'b': ['bar']})) == [('alias:bar->b', 'change_text:1')]


def test_alias_default_via_monkeypatch_and_restore(monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(config, 'IDENTIFIER_ALIASES', {'a': ('foo',)})
        assert rules(lint_text('foo')) == [('alias:foo->a', 'change_text:1')]
    assert lint_text('foo') == []


def test_alias_not_reported_in_quote_line():
    assert lint_text('> foo', aliases={'a': ['foo']}) == []


def test_label_in_where():
    assert lint_text('应该', label='template:验收条件')[0].where == 'template:验收条件:1'
    assert lint_text('应该', label='x')[0].where == 'x:1'


def test_vague_words_monkeypatched(monkeypatch):
    monkeypatch.setattr(config, 'VAGUE_WORDS', ('尽可能',))
    assert rules(lint_text('尽可能\n应该')) == [('vague_word:尽可能', 'change_text:1')]


def test_orphan_otherwise_with_condition_same_sentence():
    assert lint_text('如果A则B，否则C') == []


def test_orphan_otherwise_in_quote_not_reported():
    assert lint_text('> 否则返回错误') == []
    assert lint_text('```quote\n否则返回错误\n```') == []


def test_orphan_otherwise_identifier_if_is_not_condition():
    for t in ('verify 后否则报错', 'notify_if_ready 否则报错'):
        assert rules(lint_text(t)) == [('orphan_otherwise', 'change_text:1')]


def test_orphan_otherwise_uppercase_conditions():
    assert lint_text('IF x，否则C') == []
    assert lint_text('When x，否则C') == []


def test_orphan_otherwise_previous_sentence():
    assert lint_text('如果A则B。\n否则C') == []
    assert rules(lint_text('做事。\n否则C')) == [('orphan_otherwise', 'change_text:2')]


def test_orphan_otherwise_line_number_multiline():
    r = rules(lint_text('a\n\nb\n否则c'))
    assert r == [('orphan_otherwise', 'change_text:4')]
