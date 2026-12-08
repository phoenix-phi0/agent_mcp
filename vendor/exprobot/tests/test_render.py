from __future__ import annotations

import pytest

from exprobot.render import (
    _iso,
    _table,
    format_number,
    render_compare,
    render_json,
    render_overview,
    render_registered,
    render_results,
    render_run,
)


@pytest.mark.parametrize(("value", "expected"), [
    (None, "-"), (3, "3"), (-2, "-2"), (2.0, "2"),
    (0.30000000000000004, "0.3"), (1234567.0, "1.23457e+06"),
    (0.5, "0.5"), (True, "True"),
])
def test_format_number(value, expected):
    assert format_number(value) == expected


def test_render_json_sorted_and_unicode():
    assert render_json({'b': 1, 'a': {'z': 1, 'y': 2}, '中文': '你好'}) == (
        '{\n  "a": {\n    "y": 2,\n    "z": 1\n  },\n'
        '  "b": 1,\n  "中文": "你好"\n}'
    )


@pytest.mark.parametrize(("timeout", "display"), [(30.0, "30s"), (None, "-")])
def test_render_registered(timeout, display):
    experiment = {'timeout_seconds': timeout, 'result_file': 'result.json',
                  'cwd': '/work', 'command': ['python', '-c', 'print(1)'],
                  'name': 'demo'}
    assert render_registered(experiment) == (
        "experiment: demo\ncommand: python -c 'print(1)'\n"
        "cwd: /work\nresult_file: result.json\ntimeout: " + display
    )


def test_iso():
    assert _iso(1704164645) == '2024-01-02T03:04:05Z'
    assert _iso(0) == '1970-01-01T00:00:00Z'


def test_table_alignment_and_empty_rows():
    assert _table(['group', 'metric', 'value'], [['a', 'long metric', '2'], ['longer', 'x', '']]) == [
        'group   metric       value', 'a       long metric  2', 'longer  x'
    ]
    assert _table(['group', 'metric', 'value'], []) == ['group  metric  value']


def test_rendering_is_deterministic():
    experiment = {'name': 'demo', 'command': ['x', 'a b'], 'cwd': '/',
                  'result_file': 'r', 'timeout_seconds': None}
    for call in (lambda: render_json(experiment), lambda: render_registered(experiment),
                 lambda: format_number(0.5), lambda: _iso(0),
                 lambda: _table(['a', 'b'], [['x', 'y']])):
        assert call() == call()


@pytest.fixture
def completed_run():
    return {
        'run_id': 'demo-0001',
        'experiment': 'demo',
        'status': 'ok',
        'exit_code': 0,
        'pid': 123,
        'started_at': 1704164645.0,
        'finished_at': 1704164647.5,
        'duration_seconds': 2.5,
        'log_file': '/work/output.log',
        'error': None,
    }


COMPLETED_RUN_TEXT = (
    'run: demo-0001\n'
    'experiment: demo\n'
    'status: ok\n'
    'exit_code: 0\n'
    'pid: 123\n'
    'started_at: 2024-01-02T03:04:05Z\n'
    'finished_at: 2024-01-02T03:04:07Z\n'
    'duration: 2.500s\n'
    'log: /work/output.log'
)


def test_render_run_complete(completed_run):
    assert render_run(completed_run) == COMPLETED_RUN_TEXT


def test_render_run_running_with_error(completed_run):
    completed_run.update(status='running', exit_code=None, pid=None, finished_at=None,
                         duration_seconds=None, error='watcher_lost')
    assert render_run(completed_run) == (
        'run: demo-0001\n'
        'experiment: demo\n'
        'status: running\n'
        'exit_code: -\n'
        'pid: -\n'
        'started_at: 2024-01-02T03:04:05Z\n'
        'finished_at: -\n'
        'duration: -\n'
        'log: /work/output.log\n'
        'error: watcher_lost'
    )


def test_render_run_omits_empty_error(completed_run):
    completed_run['error'] = ''
    assert render_run(completed_run) == COMPLETED_RUN_TEXT


def test_render_results_sorts_and_aligns_metrics(completed_run):
    result = {
        'run': completed_run,
        'metrics': {'eval': {'f1': 1, 'acc': 0.9}, 'a': {'x': 2.0}, '': {'loss': 0.5}},
        'result_error': None,
        'log_tail': [],
    }
    assert render_results(result) == COMPLETED_RUN_TEXT + (
        '\n\nmetrics:\n'
        'group  metric  value\n'
        '-      loss    0.5\n'
        'a      x       2\n'
        'eval   acc     0.9\n'
        'eval   f1      1\n'
        '\nlog tail (0 lines):\n(empty)'
    )


@pytest.mark.parametrize('code', ['RESULT_MISSING', 'RESULT_INVALID', 'INVALID_RESULT_PATH'])
def test_render_results_unavailable_metrics(completed_run, code):
    result = {
        'run': completed_run,
        'metrics': None,
        'result_error': {'code': code, 'message': 'Cannot read results'},
        'log_tail': ['last line'],
    }
    assert render_results(result) == COMPLETED_RUN_TEXT + (
        f'\n\nmetrics: unavailable ({code}: Cannot read results)\n'
        '\nlog tail (1 lines):\nlast line'
    )


@pytest.mark.parametrize(('log_tail', 'log_text'), [
    (['a', 'b'], 'log tail (2 lines):\na\nb'),
    ([], 'log tail (0 lines):\n(empty)'),
])
def test_render_results_empty_metrics_and_log_tail(completed_run, log_tail, log_text):
    result = {'run': completed_run, 'metrics': {}, 'result_error': None, 'log_tail': log_tail}
    assert render_results(result) == (
        COMPLETED_RUN_TEXT + '\n\nmetrics:\ngroup  metric  value\n\n' + log_text
    )


def test_render_run_and_results_are_byte_deterministic(completed_run):
    result = {
        'run': completed_run,
        'metrics': {'eval': {'acc': 0.9}, '': {'loss': 0.5}},
        'result_error': None,
        'log_tail': ['完成'],
    }
    assert render_run(completed_run).encode('utf-8') == render_run(completed_run).encode('utf-8')
    assert render_results(result).encode('utf-8') == render_results(result).encode('utf-8')


def test_render_results_preserves_large_integer(completed_run):
    result = {
        'run': completed_run,
        'metrics': {'': {'count': -(10 ** 5000)}},
        'result_error': None,
        'log_tail': [],
    }
    assert render_results(result) == (
        COMPLETED_RUN_TEXT + '\n\nmetrics:\ngroup  metric  value\n'
        '-      count   -1' + '0' * 5000 + '\n\nlog tail (0 lines):\n(empty)'
    )


def test_render_run_preserves_lone_surrogate(completed_run):
    completed_run['error'] = '\ud800'
    assert render_run(completed_run) == COMPLETED_RUN_TEXT + '\nerror: \ud800'


def test_render_results_preserves_lone_surrogate(completed_run):
    result = {
        'run': completed_run,
        'metrics': {'': {'\ud800': 1}},
        'result_error': None,
        'log_tail': [],
    }
    assert render_results(result) == COMPLETED_RUN_TEXT + (
        '\n\nmetrics:\ngroup  metric  value\n-      \ud800       1\n'
        '\nlog tail (0 lines):\n(empty)'
    )


@pytest.fixture
def comparison():
    return {
        'experiment': 'demo', 'old_run': 'demo-0001', 'new_run': 'demo-0002',
        'rows': [
            {'group': 'eval', 'metric': 'zero', 'old': 0, 'new': 0, 'delta': -0.0,
             'percent': None, 'note': ''},
            {'group': 'eval', 'metric': 'old', 'old': 3, 'new': None, 'delta': None,
             'percent': None, 'note': 'only_old'},
            {'group': '', 'metric': 'gain', 'old': 1.0, 'new': 1.5, 'delta': 0.5,
             'percent': 50.0, 'note': ''},
            {'group': 'eval', 'metric': 'loss', 'old': 2, 'new': 1.75, 'delta': -0.25,
             'percent': -12.5, 'note': ''},
            {'group': 'eval', 'metric': 'new', 'old': None, 'new': 4, 'delta': None,
             'percent': None, 'note': 'only_new'},
        ],
        'summary': {'both': 3, 'only_old': 1, 'only_new': 1},
    }


def test_render_compare_formats_and_aligns_metrics(comparison):
    assert render_compare(comparison) == (
        'experiment: demo\nold: demo-0001\nnew: demo-0002\n\n'
        'group  metric  old  new   delta  change   note\n'
        '-      gain    1    1.5   +0.5   +50.00%\n'
        'eval   loss    2    1.75  -0.25  -12.50%\n'
        'eval   new     -    4     -      -        only_new\n'
        'eval   old     3    -     -      -        only_old\n'
        'eval   zero    0    0     0      -\n\n'
        'summary: both=3 only_old=1 only_new=1'
    )


def test_render_compare_empty_metrics(comparison):
    comparison.update(rows=[], summary={'both': 0, 'only_old': 0, 'only_new': 0})
    assert render_compare(comparison) == (
        'experiment: demo\nold: demo-0001\nnew: demo-0002\n\n'
        'group  metric  old  new  delta  change  note\n'
        '(no metrics)\n\nsummary: both=0 only_old=0 only_new=0'
    )


def test_render_compare_infers_missing_notes(comparison):
    rows = [row for row in comparison['rows'] if row['note']]
    comparison.update(rows=rows, summary={'both': 0, 'only_old': 1, 'only_new': 1})
    for row in rows:
        del row['note']
    assert render_compare(comparison) == (
        'experiment: demo\nold: demo-0001\nnew: demo-0002\n\n'
        'group  metric  old  new  delta  change  note\n'
        'eval   new     -    4    -      -       only_new\n'
        'eval   old     3    -    -      -       only_old\n\n'
        'summary: both=0 only_old=1 only_new=1'
    )


@pytest.fixture
def overview_items(completed_run):
    return [
        {'experiment': {'name': 'alpha', 'command': ['echo', 'one two'], 'cwd': '/alpha',
                        'result_file': 'out.json', 'timeout_seconds': None}, 'runs': []},
        {'experiment': {'name': 'demo', 'command': ['python', '-c', 'print(1)'],
                        'cwd': '/work', 'result_file': 'result.json', 'timeout_seconds': 2.5},
         'runs': [dict(completed_run, run_id='demo-0002', status='running', exit_code=None,
                       started_at=1704164650.0, duration_seconds=None), completed_run]},
    ]


def test_render_overview_empty():
    assert render_overview([]) == 'no experiments'


def test_render_overview_experiments_and_runs(overview_items):
    assert render_overview(overview_items) == (
        "experiment: alpha\n  command: echo 'one two'\n  cwd: /alpha\n"
        '  result_file: out.json\n  timeout: -\n  runs: (none)\n\n'
        "experiment: demo\n  command: python -c 'print(1)'\n  cwd: /work\n"
        '  result_file: result.json\n  timeout: 2.5s\n  runs:\n'
        '    demo-0002  running  exit=-  started=2024-01-02T03:04:10Z  duration=-\n'
        '    demo-0001  ok  exit=0  started=2024-01-02T03:04:05Z  duration=2.500s'
    )


def test_render_compare_and_overview_are_byte_deterministic(comparison, overview_items):
    for render, data in [(render_compare, comparison), (render_overview, overview_items)]:
        assert render(data).encode('utf-8') == render(data).encode('utf-8')


def test_render_compare_preserves_large_integer_and_lone_surrogate(comparison):
    big = 10 ** 5000
    comparison['rows'] = [{'group': '', 'metric': '\ud800', 'old': 0, 'new': big,
                           'delta': big, 'percent': None, 'note': ''}]
    row = render_compare(comparison).splitlines()[5]
    digits = '1' + '0' * 5000
    assert row.split() == ['-', '\ud800', '0', digits, '+' + digits, '-']


def test_render_overview_preserves_lone_surrogate(overview_items):
    item = overview_items[0]
    item['experiment']['command'] = ['echo', '\ud800']
    assert render_overview([item]).splitlines()[1] == "  command: echo '\ud800'"


# ---- 边界用例（第4项补充）----
import copy as _copy
import shlex as _shlex


def _view(**kw):
    v = {'run_id': 'e-0001', 'experiment': 'e', 'status': 'ok', 'exit_code': 0,
         'pid': 5, 'started_at': 1704164645, 'finished_at': 1704164650,
         'duration_seconds': 5.0, 'log_file': '/l/output.log', 'error': None}
    v.update(kw)
    return v


def _exp(**kw):
    e = {'name': 'demo', 'command': ['python', '-c', 'print(1)'], 'cwd': '/w',
         'result_file': 'r.json', 'timeout_seconds': None}
    e.update(kw)
    return e


def _res(metrics, log_tail=()):
    return {'run': _view(), 'metrics': metrics, 'result_error': None,
            'log_tail': list(log_tail)}


def _cmp(rows):
    return {'experiment': 'e', 'old_run': 'e-0001', 'new_run': 'e-0002', 'rows': rows,
            'summary': {'both': 1, 'only_old': 0, 'only_new': 0}}


@pytest.mark.parametrize(("value", "expected"), [
    (0.0, '0'), (-0.5, '-0.5'), (1e-7, '1e-07'), (100000.0, '100000'),
    (1e6, '1e+06'), (0, '0'),
])
def test_format_number_edge_values(value, expected):
    assert format_number(value) == expected


def test_render_registered_fractional_timeout():
    assert render_registered(_exp(timeout_seconds=0.5)).splitlines()[-1] == 'timeout: 0.5s'


def test_render_registered_command_with_spaces_and_quotes():
    cmd = ['python', 'a b', "it's", 'say "hi"']
    out = render_registered(_exp(command=cmd))
    assert out.splitlines()[1] == 'command: ' + _shlex.join(cmd)


def test_render_run_tiny_duration_rounds_to_zero():
    assert 'duration: 0.000s' in render_run(_view(duration_seconds=0.0004)).splitlines()


def test_render_run_empty_error_has_no_error_line():
    out = render_run(_view(error=''))
    assert not any(line.startswith('error') for line in out.splitlines())


def test_render_run_epoch_zero():
    assert 'started_at: 1970-01-01T00:00:00Z' in render_run(_view(started_at=0)).splitlines()


def test_render_results_empty_metrics_has_no_rows():
    lines = render_results(_res({})).splitlines()
    i = lines.index('metrics:')
    assert lines[i + 1] == 'group  metric  value'
    assert lines[i + 2] == ''
    assert lines[i + 3] == 'log tail (0 lines):'
    assert lines[-1] == '(empty)'


def test_render_results_log_blank_and_non_ascii_verbatim():
    out = render_results(_res({}, ['中文', '', 'x']))
    assert out.endswith('log tail (3 lines):\n中文\n\nx')


def test_render_results_sorted_by_string_comparison():
    metrics = {'a': {'z': 1, 'B': 2}, 'B': {'m': 3}, '': {'y': 4}}
    lines = render_results(_res(metrics)).splitlines()
    i = lines.index('metrics:')
    rows = [l.split() for l in lines[i + 2:i + 6]]
    assert [(r[0], r[1]) for r in rows] == [('-', 'y'), ('B', 'm'), ('a', 'B'), ('a', 'z')]


def test_render_compare_alignment_and_no_trailing_spaces():
    rows = [
        {'group': 'g' * 20, 'metric': 'm', 'old': 1, 'new': 2, 'delta': 1,
         'percent': 100.0, 'note': ''},
        {'group': '', 'metric': 'very_long_metric_name', 'old': None, 'new': 3,
         'delta': None, 'percent': None, 'note': 'only_new'},
    ]
    out = render_compare(_cmp(rows))
    for line in out.splitlines():
        assert line == line.rstrip()
    table = out.splitlines()[4:7]
    assert table[0].startswith('group' + ' ' * 15 + '  metric')
    assert table[1].startswith('-' + ' ' * 19 + '  very_long_metric_name')
    assert table[2].startswith('g' * 20 + '  m' + ' ' * 20)


def test_render_compare_no_rows():
    out = render_compare(_cmp([]))
    assert '(no metrics)' in out.splitlines()
    assert all(l == l.rstrip() for l in out.splitlines())


def test_render_overview_blocks_separated_by_one_blank_line():
    items = [{'experiment': _exp(name=n), 'runs': []} for n in ('a', 'b', 'c')]
    out = render_overview(items)
    assert not out.endswith('\n')
    assert '\n\n\n' not in out
    assert out.count('\n\nexperiment: ') == 2
    assert out.startswith('experiment: a\n')


def test_render_overview_timeout_none():
    out = render_overview([{'experiment': _exp(), 'runs': []}])
    assert '  timeout: -' in out.splitlines()


def test_all_renderers_deterministic_three_calls():
    cmp_ = _cmp([{'group': '', 'metric': 'm', 'old': 1, 'new': 2, 'delta': 1,
                  'percent': 100.0, 'note': ''}])
    calls = [
        lambda: render_json({'b': 1, 'a': [1, 2]}),
        lambda: format_number(0.1 + 0.2),
        lambda: render_registered(_exp()),
        lambda: render_run(_view()),
        lambda: render_results(_res({'g': {'m': 1.5}}, ['l'])),
        lambda: render_compare(cmp_),
        lambda: render_overview([{'experiment': _exp(), 'runs': [
            {'run_id': 'demo-0001', 'status': 'ok', 'exit_code': 0,
             'started_at': 0, 'duration_seconds': 1.0}]}]),
    ]
    for call in calls:
        first = call()
        assert call() == first and call() == first


def test_render_json_key_order_independent_and_input_unchanged():
    a = {'x': 1, 'y': {'p': 1, 'q': [3, 2]}}
    b = {'y': {'q': [3, 2], 'p': 1}, 'x': 1}
    snap = _copy.deepcopy(a)
    assert render_json(a) == render_json(b)
    assert a == snap
