from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from exprobot import store
from exprobot.errors import ExprobotError
from exprobot.results import compare_runs, get_results, read_metrics, tail_log
from exprobot.runstate import get_run, read_record, run_paths
from exprobot.validate import parse_run_id


def make_run(
    home, run_id, *, status='ok', cwd, result_file='result.json',
    started_at=1000.0, finished_at=1001.0, log_bytes=None,
) -> None:
    experiment, _ = parse_run_id(run_id)
    paths = run_paths(home, run_id)
    paths.dir.mkdir(parents=True, exist_ok=True)
    store.write_json_atomic(paths.record, {
        'run_id': run_id,
        'experiment': experiment,
        'status': status,
        'command': [sys.executable, '-c', 'pass'],
        'cwd': str(cwd),
        'result_file': result_file,
        'timeout_seconds': None,
        'started_at': started_at,
        'finished_at': finished_at,
        'pid': None,
        'pgid': None,
        'watcher_pid': None,
        'exit_code': 0 if status == 'ok' else None,
        'error': None,
    })
    if log_bytes is not None:
        paths.log.write_bytes(log_bytes)


@pytest.mark.parametrize(('raw', 'expected'), [
    ({'g': {'count': 2, 'score': 2.0}}, {'g': {'count': 2, 'score': 2.0}}),
    ({'count': 2, 'score': 2.0}, {'': {'count': 2, 'score': 2.0}}),
    ({'count': 2, 'g': {'score': 2.0}}, {'': {'count': 2}, 'g': {'score': 2.0}}),
    ({}, {}),
    ({'g': {}}, {'g': {}}),
], ids=['grouped', 'flat', 'mixed', 'empty', 'empty-group'])
def test_read_metrics_normalizes(home, workdir, raw, expected):
    make_run(home, 'e-0001', cwd=workdir, result_file='metrics.json')
    (workdir / 'metrics.json').write_text(json.dumps(raw), encoding='utf-8')
    metrics = read_metrics(home, 'e-0001')
    assert metrics == expected
    for group, values in expected.items():
        for name, value in values.items():
            assert type(metrics[group][name]) is type(value)


def test_read_metrics_preserves_large_integer(home, workdir):
    make_run(home, 'e-0001', cwd=workdir)
    (workdir / 'result.json').write_text('{"count": -1' + '0' * 5000 + '}', encoding='utf-8')
    assert read_metrics(home, 'e-0001') == {'': {'count': -(10 ** 5000)}}


def test_read_metrics_rejects_external_symlink(home, workdir, tmp_path):
    make_run(home, 'e-0001', cwd=workdir)
    outside = tmp_path / 'outside.json'
    outside.write_text('{}', encoding='utf-8')
    (workdir / 'result.json').symlink_to(outside)
    with pytest.raises(ExprobotError) as exc:
        read_metrics(home, 'e-0001')
    assert exc.value.code == 'INVALID_RESULT_PATH'


def test_read_metrics_rejects_unencodable_result_path(home, workdir):
    make_run(home, 'e-0001', cwd=workdir, result_file='\ud800')
    with pytest.raises(ExprobotError) as exc:
        read_metrics(home, 'e-0001')
    assert exc.value.code == 'INVALID_RESULT_PATH'


@pytest.mark.parametrize('is_directory', [False, True], ids=['missing', 'directory'])
def test_read_metrics_requires_a_file(home, workdir, is_directory):
    make_run(home, 'e-0001', cwd=workdir)
    if is_directory:
        (workdir / 'result.json').mkdir()
    with pytest.raises(ExprobotError) as exc:
        read_metrics(home, 'e-0001')
    assert exc.value.code == 'RESULT_MISSING'


@pytest.mark.parametrize('raw', [
    b'{', b'\xff', b'[]', b'{"": 1}', b'{"g": {"": 1}}', b'{"g": {"m": {"x": 1}}}',
    b'{"m": true}', b'{"m": null}', b'{"m": "1"}', b'{"m": []}',
    b'{"g": {"m": true}}', b'{"g": {"m": null}}', b'{"g": {"m": "1"}}',
    b'{"g": {"m": []}}', b'{"m": NaN}', b'{"m": Infinity}', b'{"m": -Infinity}',
    b'{"m": 1e999}', b'{"g": {"m": -1e999}}',
])
def test_read_metrics_rejects_invalid_results(home, workdir, raw):
    make_run(home, 'e-0001', cwd=workdir)
    (workdir / 'result.json').write_bytes(raw)
    with pytest.raises(ExprobotError) as exc:
        read_metrics(home, 'e-0001')
    assert exc.value.code == 'RESULT_INVALID'
    assert exc.value.message


@pytest.mark.parametrize('func', [read_metrics, tail_log, get_results])
@pytest.mark.parametrize(('run_id', 'code'), [
    ('x', 'INVALID_RUN_ID'),
    ('\ud800', 'INVALID_RUN_ID'),
    ('e-0001', 'RUN_NOT_FOUND'),
])
def test_results_require_valid_existing_run(home, func, run_id, code):
    with pytest.raises(ExprobotError) as exc:
        func(home, run_id)
    assert exc.value.code == code


@pytest.mark.parametrize('func', [read_metrics, tail_log, get_results])
def test_results_propagate_corrupt_run_record(home, workdir, func):
    make_run(home, 'e-0001', cwd=workdir)
    run_paths(home, 'e-0001').record.write_bytes(b'[]')
    with pytest.raises(ExprobotError) as exc:
        func(home, 'e-0001')
    assert exc.value.code == 'STORE_CORRUPT'


def test_read_metrics_while_running(home, workdir):
    make_run(home, 'e-0001', status='running', cwd=workdir, finished_at=None)
    (workdir / 'result.json').write_bytes(b'{"score": 1}')
    assert read_metrics(home, 'e-0001') == {'': {'score': 1}}
    assert read_record(home, 'e-0001')['status'] == 'running'


@pytest.mark.parametrize(('content', 'lines', 'expected'), [
    (None, 3, []),
    (b'', 3, []),
    (b'a\nb\n', 3, ['a', 'b']),
    (b'a\nb\nc\n', 2, ['b', 'c']),
    (b'a\nb\nc', 2, ['b', 'c']),
    (b'a\r\nb\r\n', 2, ['a', 'b']),
    (b'a\n\nb\n', 3, ['a', '', 'b']),
    (b'\n', 2, ['']),
    (b'a\rb\r', 2, ['a\rb\r']),
    (b'a\n\xff\n', 1, ['�']),
    (b'a\n', 0, []),
], ids=['missing', 'empty', 'short', 'long', 'unterminated', 'crlf',
        'blank-line', 'only-newline', 'bare-cr', 'invalid-utf8', 'zero'])
def test_tail_log_lines(home, workdir, content, lines, expected):
    make_run(home, 'e-0001', cwd=workdir, log_bytes=content)
    assert tail_log(home, 'e-0001', lines) == expected


def test_tail_log_directory(home, workdir):
    make_run(home, 'e-0001', cwd=workdir)
    run_paths(home, 'e-0001').log.mkdir()
    assert tail_log(home, 'e-0001') == []


def test_tail_log_rejects_external_symlink(home, workdir):
    make_run(home, 'e-0001', cwd=workdir)
    outside = workdir / 'outside.log'
    outside.write_bytes(b'outside\n')
    run_paths(home, 'e-0001').log.symlink_to(outside)
    with pytest.raises(ExprobotError) as exc:
        tail_log(home, 'e-0001')
    assert exc.value.code == 'STORE_CORRUPT'


@pytest.mark.parametrize('lines', [-1, 10001, True, 1.0])
def test_tail_log_invalid_lines(home, workdir, lines):
    make_run(home, 'e-0001', cwd=workdir)
    with pytest.raises(ExprobotError) as exc:
        tail_log(home, 'e-0001', lines)
    assert exc.value.code == 'INVALID_ARGUMENT'
    assert 'lines' in exc.value.message


@pytest.mark.parametrize('func', [tail_log, get_results])
@pytest.mark.parametrize(('run_id', 'code'), [
    ('x', 'INVALID_RUN_ID'),
    ('e-0001', 'RUN_NOT_FOUND'),
])
def test_run_validation_precedes_line_limit(home, func, run_id, code):
    with pytest.raises(ExprobotError) as exc:
        func(home, run_id, -1)
    assert exc.value.code == code


def test_tail_log_large_file(home, workdir):
    content = b'old\n' * (3 * 1024 * 1024 // 4) + b'new 1\nnew 2\nnew 3\n'
    make_run(home, 'e-0001', cwd=workdir, log_bytes=content)
    logfile = run_paths(home, 'e-0001').log
    original_open = Path.open
    with logfile.open('rb') as log, patch('pathlib.Path.open', autospec=True) as open_mock:
        log_mock = MagicMock(wraps=log)
        log_mock.__enter__.return_value = log_mock

        def open_file(path, *args, **kwargs):
            if path == logfile:
                return log_mock
            return original_open(path, *args, **kwargs)

        open_mock.side_effect = open_file
        assert tail_log(home, 'e-0001', 3) == ['new 1', 'new 2', 'new 3']

    reads = log_mock.read.call_args_list
    assert reads
    assert all(call.args and call.args[0] > 0 for call in reads)
    assert sum(call.args[0] for call in reads) < len(content)


def test_tail_log_utf8_crosses_block_boundary(home, workdir):
    last_line = '中' + 'x' * (8192 - 3)
    content = ('old\n' + last_line + '\n').encode('utf-8')
    make_run(home, 'e-0001', cwd=workdir, log_bytes=content)
    assert tail_log(home, 'e-0001', 1) == [last_line]


def test_tail_log_maximum_lines(home, workdir):
    make_run(home, 'e-0001', cwd=workdir, log_bytes=b'old\n' + b'x\n' * 10000)
    assert tail_log(home, 'e-0001', 10000) == ['x'] * 10000


def test_get_results_success(home, workdir):
    make_run(home, 'e-0001', cwd=workdir, log_bytes=b'first\nlast\n')
    (workdir / 'result.json').write_bytes(b'{"g": {"score": 2.5}}')
    assert get_results(home, 'e-0001', tail=1) == {
        'run': get_run(home, 'e-0001'),
        'metrics': {'g': {'score': 2.5}},
        'result_error': None,
        'log_tail': ['last'],
    }


@pytest.mark.parametrize('code', ['RESULT_MISSING', 'RESULT_INVALID', 'INVALID_RESULT_PATH'])
def test_get_results_reports_metrics_errors(home, workdir, code):
    make_run(home, 'e-0001', cwd=workdir, log_bytes=b'log\n')
    path = workdir / 'result.json'
    if code == 'RESULT_INVALID':
        path.write_bytes(b'{')
    if code == 'INVALID_RESULT_PATH':
        path.symlink_to(home / 'outside.json')
    result = get_results(home, 'e-0001')
    assert result['metrics'] is None
    assert result['result_error']['code'] == code
    assert result['result_error']['message']
    assert result['log_tail'] == ['log']


def test_get_results_checks_tail_before_metrics(home, workdir):
    make_run(home, 'e-0001', cwd=workdir)
    with patch('exprobot.results.read_metrics') as metrics:
        with pytest.raises(ExprobotError) as exc:
            get_results(home, 'e-0001', tail=-1)
    assert exc.value.code == 'INVALID_ARGUMENT'
    metrics.assert_not_called()


# ---- compare_runs ----

def _register(home, workdir, name):
    try:
        store.get_experiment(home, name)
    except ExprobotError:
        store.register_experiment(home, name, [sys.executable, '-c', 'pass'], str(workdir), 'r.json')


def _cmp_run(home, workdir, run_id, metrics=None, status='ok', raw=None):
    """Register the experiment, create the run and write its result file."""
    experiment, _ = parse_run_id(run_id)
    _register(home, workdir, experiment)
    make_run(home, run_id, status=status, cwd=workdir, result_file=f'{run_id}.json')
    if raw is not None:
        (workdir / f'{run_id}.json').write_bytes(raw)
    elif metrics is not None:
        (workdir / f'{run_id}.json').write_text(json.dumps(metrics), encoding='utf-8')


def _code(func, *args, **kwargs):
    with pytest.raises(ExprobotError) as exc:
        func(*args, **kwargs)
    return exc.value


def test_compare_default_baseline_skips_failed(home, workdir):
    _cmp_run(home, workdir, 'e-0001', {'a': 1})
    _cmp_run(home, workdir, 'e-0002', {'a': 2}, status='failed')
    _cmp_run(home, workdir, 'e-0003', {'a': 3})
    result = compare_runs(home, 'e-0003')
    assert result['old_run'] == 'e-0001'
    assert result['new_run'] == 'e-0003'
    assert result['experiment'] == 'e'


def test_compare_baseline_skips_timeout_and_cancelled(home, workdir):
    _cmp_run(home, workdir, 'e-0001', {'a': 1})
    _cmp_run(home, workdir, 'e-0002', {'a': 2}, status='timeout')
    _cmp_run(home, workdir, 'e-0003', {'a': 3}, status='cancelled')
    _cmp_run(home, workdir, 'e-0004', {'a': 4})
    assert compare_runs(home, 'e-0004')['old_run'] == 'e-0001'


def test_compare_baseline_skips_running_without_watcher(home, workdir):
    _cmp_run(home, workdir, 'e-0001', {'a': 1})
    _cmp_run(home, workdir, 'e-0002', {'a': 2}, status='running')
    _cmp_run(home, workdir, 'e-0003', {'a': 3})
    assert compare_runs(home, 'e-0003')['old_run'] == 'e-0001'


def test_compare_baseline_is_nearest_ok(home, workdir):
    _cmp_run(home, workdir, 'e-0001', {'a': 1})
    _cmp_run(home, workdir, 'e-0002', {'a': 2})
    _cmp_run(home, workdir, 'e-0003', {'a': 3})
    assert compare_runs(home, 'e-0003')['old_run'] == 'e-0002'


def test_compare_no_baseline_only_failed(home, workdir):
    _cmp_run(home, workdir, 'e-0001', {'a': 1}, status='failed')
    _cmp_run(home, workdir, 'e-0002', {'a': 2})
    err = _code(compare_runs, home, 'e-0002')
    assert err.code == 'NO_BASELINE'
    assert 'e-0002' in err.message


def test_compare_no_baseline_first_run(home, workdir):
    _cmp_run(home, workdir, 'e-0001', {'a': 1})
    assert _code(compare_runs, home, 'e-0001').code == 'NO_BASELINE'


def test_compare_later_ok_run_is_not_baseline(home, workdir):
    _cmp_run(home, workdir, 'e-0001', {'a': 1})
    _cmp_run(home, workdir, 'e-0002', {'a': 2})
    assert _code(compare_runs, home, 'e-0001').code == 'NO_BASELINE'


def test_compare_against_failed_run_and_later_sequence(home, workdir):
    _cmp_run(home, workdir, 'e-0001', {'a': 1})
    _cmp_run(home, workdir, 'e-0002', {'a': 5}, status='failed')
    result = compare_runs(home, 'e-0001', against='e-0002')
    assert result['new_run'] == 'e-0001'
    assert result['old_run'] == 'e-0002'
    assert result['rows'][0]['old'] == 5
    assert result['rows'][0]['new'] == 1
    assert result['rows'][0]['delta'] == -4


@pytest.mark.parametrize(('old', 'new', 'delta', 'percent'), [
    (10, 15, 5, 50.0),
    (10, 5, -5, -50.0),
    (0, 0, 0, 0.0),
    (0, 3, 3, None),
    (3, 4, 1, 33.3333),
    (-4, -2, 2, 50.0),
    (1.5, 3.0, 1.5, 100.0),
])
def test_compare_row_values(home, workdir, old, new, delta, percent):
    _cmp_run(home, workdir, 'e-0001', {'g': {'m': old}})
    _cmp_run(home, workdir, 'e-0002', {'g': {'m': new}})
    result = compare_runs(home, 'e-0002')
    assert result['rows'] == [{
        'group': 'g', 'metric': 'm', 'old': old, 'new': new,
        'delta': delta, 'percent': percent, 'note': '',
    }]
    row = result['rows'][0]
    assert type(row['delta']) is type(new - old)
    assert type(row['old']) is type(old)
    assert result['summary'] == {'both': 1, 'only_old': 0, 'only_new': 0}


def test_compare_percent_out_of_float_range_is_none(home, workdir):
    _cmp_run(home, workdir, 'e-0001', raw=b'{"big": 1, "inf": 1e308}')
    _cmp_run(home, workdir, 'e-0002', raw=b'{"big": 1' + b'0' * 400 + b', "inf": -1e308}')
    rows = {r['metric']: r for r in compare_runs(home, 'e-0002')['rows']}
    assert rows['big']['delta'] == 10 ** 400 - 1
    assert rows['big']['percent'] is None
    assert rows['inf']['percent'] is None


def test_compare_only_one_side(home, workdir):
    _cmp_run(home, workdir, 'e-0001', {'a': 1, 'both': 2})
    _cmp_run(home, workdir, 'e-0002', {'b': 7, 'both': 4})
    result = compare_runs(home, 'e-0002')
    assert result['rows'] == [
        {'group': '', 'metric': 'a', 'old': 1, 'new': None, 'delta': None,
         'percent': None, 'note': 'only_old'},
        {'group': '', 'metric': 'b', 'old': None, 'new': 7, 'delta': None,
         'percent': None, 'note': 'only_new'},
        {'group': '', 'metric': 'both', 'old': 2, 'new': 4, 'delta': 2,
         'percent': 100.0, 'note': ''},
    ]
    assert result['summary'] == {'both': 1, 'only_old': 1, 'only_new': 1}


def test_compare_whole_group_on_one_side(home, workdir):
    _cmp_run(home, workdir, 'e-0001', {'old_g': {'m': 1}})
    _cmp_run(home, workdir, 'e-0002', {'new_g': {'m': 2}})
    result = compare_runs(home, 'e-0002')
    assert [(r['group'], r['note']) for r in result['rows']] == [
        ('new_g', 'only_new'), ('old_g', 'only_old')]
    assert result['summary'] == {'both': 0, 'only_old': 1, 'only_new': 1}


def test_compare_row_order(home, workdir):
    old = {'z': {'b': 1, 'a': 1}, 'a': {'b': 1, 'a': 1}, 'top': 1}
    new = {'a': {'a': 2, 'b': 2}, 'z': {'a': 2, 'b': 2}, 'top': 2}
    _cmp_run(home, workdir, 'e-0001', old)
    _cmp_run(home, workdir, 'e-0002', new)
    result = compare_runs(home, 'e-0002')
    assert [(r['group'], r['metric']) for r in result['rows']] == [
        ('', 'top'), ('a', 'a'), ('a', 'b'), ('z', 'a'), ('z', 'b')]


def test_compare_both_empty(home, workdir):
    _cmp_run(home, workdir, 'e-0001', {})
    _cmp_run(home, workdir, 'e-0002', {})
    result = compare_runs(home, 'e-0002')
    assert result['rows'] == []
    assert result['summary'] == {'both': 0, 'only_old': 0, 'only_new': 0}


def test_compare_is_deterministic(home, workdir):
    _cmp_run(home, workdir, 'e-0001', {'z': {'b': 1, 'a': 2}, 'c': 3, 'a': {'x': 1.5}})
    _cmp_run(home, workdir, 'e-0002', {'a': {'x': 2.5, 'y': 1}, 'c': 4, 'z': {'a': 1}})
    assert compare_runs(home, 'e-0002') == compare_runs(home, 'e-0002')
    assert compare_runs(home, 'e-0002') == compare_runs(home, 'e-0002', against='e-0001')


def test_compare_invalid_run_id(home, workdir):
    assert _code(compare_runs, home, 'bad').code == 'INVALID_RUN_ID'


def test_compare_run_not_found(home, workdir):
    assert _code(compare_runs, home, 'e-0009').code == 'RUN_NOT_FOUND'


def test_compare_invalid_against(home, workdir):
    _cmp_run(home, workdir, 'e-0001', {'a': 1})
    assert _code(compare_runs, home, 'e-0001', against='bad').code == 'INVALID_RUN_ID'


def test_compare_against_not_found(home, workdir):
    _cmp_run(home, workdir, 'e-0001', {'a': 1})
    assert _code(compare_runs, home, 'e-0001', against='e-0099').code == 'RUN_NOT_FOUND'


def test_compare_experiment_mismatch(home, workdir):
    _cmp_run(home, workdir, 'e-0001', {'a': 1})
    _cmp_run(home, workdir, 'other-0001', {'a': 1})
    assert _code(compare_runs, home, 'e-0001', against='other-0001').code == 'EXPERIMENT_MISMATCH'


def test_compare_against_same_run(home, workdir):
    _cmp_run(home, workdir, 'e-0001', {'a': 1})
    assert _code(compare_runs, home, 'e-0001', against='e-0001').code == 'INVALID_ARGUMENT'


def test_compare_new_result_missing_names_new_run(home, workdir):
    _cmp_run(home, workdir, 'e-0001', {'a': 1})
    _cmp_run(home, workdir, 'e-0002')
    err = _code(compare_runs, home, 'e-0002')
    assert err.code == 'RESULT_MISSING'
    assert err.message.startswith('run e-0002: ')


def test_compare_old_result_invalid_names_old_run(home, workdir):
    _cmp_run(home, workdir, 'e-0001', raw=b'{')
    _cmp_run(home, workdir, 'e-0002', {'a': 1})
    err = _code(compare_runs, home, 'e-0002')
    assert err.code == 'RESULT_INVALID'
    assert err.message.startswith('run e-0001: ')


def test_compare_old_result_missing_with_against(home, workdir):
    _cmp_run(home, workdir, 'e-0001')
    _cmp_run(home, workdir, 'e-0002', {'a': 1})
    err = _code(compare_runs, home, 'e-0002', against='e-0001')
    assert err.code == 'RESULT_MISSING'
    assert err.message.startswith('run e-0001: ')


@pytest.mark.parametrize('side', ['new', 'old'])
def test_compare_result_path_escape(home, workdir, tmp_path, side):
    _cmp_run(home, workdir, 'e-0001', {'a': 1})
    _cmp_run(home, workdir, 'e-0002', {'a': 1})
    outside = tmp_path / 'outside.json'
    outside.write_text('{}', encoding='utf-8')
    run_id = 'e-0002' if side == 'new' else 'e-0001'
    target = workdir / f'{run_id}.json'
    target.unlink()
    target.symlink_to(outside)
    err = _code(compare_runs, home, 'e-0002')
    assert err.code == 'INVALID_RESULT_PATH'
    assert err.message.startswith(f'run {run_id}: ')


def test_compare_new_result_error_precedes_old(home, workdir):
    _cmp_run(home, workdir, 'e-0001', raw=b'{')
    _cmp_run(home, workdir, 'e-0002')
    err = _code(compare_runs, home, 'e-0002')
    assert err.code == 'RESULT_MISSING'
    assert err.message.startswith('run e-0002: ')


def test_compare_run_not_found_precedes_invalid_against(home, workdir):
    assert _code(compare_runs, home, 'e-0009', against='bad').code == 'RUN_NOT_FOUND'


def test_compare_invalid_against_precedes_other_errors(home, workdir):
    _cmp_run(home, workdir, 'e-0001')  # result file missing
    assert _code(compare_runs, home, 'e-0001', against='bad').code == 'INVALID_RUN_ID'


def test_compare_against_not_found_precedes_experiment_mismatch(home, workdir):
    _cmp_run(home, workdir, 'e-0001', {'a': 1})
    assert _code(compare_runs, home, 'e-0001', against='other-0099').code == 'RUN_NOT_FOUND'


def test_compare_mismatch_precedes_results(home, workdir):
    _cmp_run(home, workdir, 'e-0001')  # result file missing
    _cmp_run(home, workdir, 'other-0001', {'a': 1})
    assert _code(compare_runs, home, 'e-0001', against='other-0001').code == 'EXPERIMENT_MISMATCH'


def test_compare_baseline_precedes_result_errors(home, workdir):
    _cmp_run(home, workdir, 'e-0001')  # result file missing, no baseline
    assert _code(compare_runs, home, 'e-0001').code == 'NO_BASELINE'


# ---- 边界补充（第3项） ----

@pytest.mark.parametrize('raw', [b'\xef\xbb\xbf{"a": 1}', b'{"a": "\xff"}', b'\x80'],
                         ids=['bom', 'bad-utf8-in-string', 'bad-lead-byte'])
def test_read_metrics_bom_or_non_utf8_is_invalid(home, workdir, raw):
    make_run(home, 'e-0001', cwd=workdir)
    (workdir / 'result.json').write_bytes(raw)
    assert _code(read_metrics, home, 'e-0001').code == 'RESULT_INVALID'


def test_read_metrics_empty_object_and_empty_group(home, workdir):
    make_run(home, 'e-0001', cwd=workdir)
    (workdir / 'result.json').write_text('{}', encoding='utf-8')
    assert read_metrics(home, 'e-0001') == {}
    (workdir / 'result.json').write_text('{"g":{}}', encoding='utf-8')
    assert read_metrics(home, 'e-0001') == {'g': {}}


def test_read_metrics_result_file_in_subdirectory(home, workdir):
    make_run(home, 'e-0001', cwd=workdir, result_file='out/m.json')
    (workdir / 'out').mkdir()
    (workdir / 'out' / 'm.json').write_text('{"a": 1}', encoding='utf-8')
    assert read_metrics(home, 'e-0001') == {'': {'a': 1}}


def test_read_metrics_internal_symlink_ok(home, workdir):
    make_run(home, 'e-0001', cwd=workdir, result_file='link/m.json')
    (workdir / 'real').mkdir()
    (workdir / 'real' / 'm.json').write_text('{"a": 1}', encoding='utf-8')
    (workdir / 'link').symlink_to(workdir / 'real')
    assert read_metrics(home, 'e-0001') == {'': {'a': 1}}


def test_read_metrics_directory_symlink_escape(home, workdir, tmp_path):
    make_run(home, 'e-0001', cwd=workdir, result_file='ext/m.json')
    outside = tmp_path / 'outside_dir'
    outside.mkdir()
    (outside / 'm.json').write_text('{"secret": 1}', encoding='utf-8')
    (workdir / 'ext').symlink_to(outside)
    err = _code(read_metrics, home, 'e-0001')
    assert err.code == 'INVALID_RESULT_PATH'
    assert 'secret' not in err.message


def test_read_metrics_run_json_missing(home, workdir):
    make_run(home, 'e-0001', cwd=workdir)
    run_paths(home, 'e-0001').record.unlink()
    assert _code(read_metrics, home, 'e-0001').code == 'RUN_NOT_FOUND'


def test_read_metrics_run_json_bad_json(home, workdir):
    make_run(home, 'e-0001', cwd=workdir)
    run_paths(home, 'e-0001').record.write_bytes(b'{not json')
    assert _code(read_metrics, home, 'e-0001').code == 'STORE_CORRUPT'


def test_tail_log_only_blank_lines(home, workdir):
    make_run(home, 'e-0001', cwd=workdir, log_bytes=b'\n\n')
    assert tail_log(home, 'e-0001') == ['', '']


def test_tail_log_trailing_blank_line(home, workdir):
    make_run(home, 'e-0001', cwd=workdir, log_bytes=b'a\nb\n\n')
    assert tail_log(home, 'e-0001', 3) == ['a', 'b', '']


@pytest.mark.parametrize(('lines', 'expected'), [
    (3, ['a', 'b', 'c']), (4, ['a', 'b', 'c']), (2, ['b', 'c'])])
def test_tail_log_lines_vs_total(home, workdir, lines, expected):
    make_run(home, 'e-0001', cwd=workdir, log_bytes=b'a\nb\nc\n')
    assert tail_log(home, 'e-0001', lines) == expected


def test_tail_log_single_line_longer_than_block(home, workdir):
    line = 'y' * 20000
    make_run(home, 'e-0001', cwd=workdir, log_bytes=('old\n' + line + '\n').encode())
    assert tail_log(home, 'e-0001', 1) == [line]


def test_tail_log_lines_limits(home, workdir):
    make_run(home, 'e-0001', cwd=workdir, log_bytes=b'a\n')
    assert tail_log(home, 'e-0001', 10000) == ['a']
    assert _code(tail_log, home, 'e-0001', 10001).code == 'INVALID_ARGUMENT'


@pytest.mark.parametrize('lines', ['5', 3.0])
def test_tail_log_rejects_str_and_float_lines(home, workdir, lines):
    make_run(home, 'e-0001', cwd=workdir, log_bytes=b'a\n')
    assert _code(tail_log, home, 'e-0001', lines).code == 'INVALID_ARGUMENT'


def test_tail_log_missing_run_precedes_bad_lines(home):
    assert _code(tail_log, home, 'e-0001', '5').code == 'RUN_NOT_FOUND'


def test_tail_log_mixed_crlf_and_lf(home, workdir):
    make_run(home, 'e-0001', cwd=workdir, log_bytes=b'a\r\nb\nc\r\n\nd')
    assert tail_log(home, 'e-0001', 5) == ['a', 'b', 'c', '', 'd']


def test_get_results_tail_zero(home, workdir):
    make_run(home, 'e-0001', cwd=workdir, log_bytes=b'x\n')
    assert get_results(home, 'e-0001', tail=0)['log_tail'] == []


def test_get_results_invalid_json_error(home, workdir):
    make_run(home, 'e-0001', cwd=workdir)
    (workdir / 'result.json').write_bytes(b'{oops')
    r = get_results(home, 'e-0001')
    assert r['metrics'] is None
    assert r['result_error']['code'] == 'RESULT_INVALID'
    assert r['result_error']['message']


def test_get_results_symlink_escape(home, workdir, tmp_path):
    make_run(home, 'e-0001', cwd=workdir)
    outside = tmp_path / 'o.json'
    outside.write_text('{"a": 1}', encoding='utf-8')
    (workdir / 'result.json').symlink_to(outside)
    r = get_results(home, 'e-0001')
    assert r['metrics'] is None
    assert r['result_error']['code'] == 'INVALID_RESULT_PATH'


def test_get_results_run_view_has_log_file_and_duration(home, workdir):
    make_run(home, 'e-0001', cwd=workdir, started_at=1000.0, finished_at=1002.5)
    run = get_results(home, 'e-0001')['run']
    assert run['log_file'] == str(run_paths(home, 'e-0001').log)
    assert Path(run['log_file']).is_absolute()
    assert run['duration_seconds'] == 2.5


def test_compare_identical_flat_metrics_all_zero(home, workdir):
    m = {'a': 1, 'b': 2.5, 'z': 0}
    _cmp_run(home, workdir, 'e-0001', m)
    _cmp_run(home, workdir, 'e-0002', m)
    rows = compare_runs(home, 'e-0002')['rows']
    assert len(rows) == 3
    for r in rows:
        assert r['group'] == ''
        assert r['delta'] == 0
        assert r['percent'] == 0.0


def test_compare_negative_old_uses_abs(home, workdir):
    _cmp_run(home, workdir, 'e-0001', {'m': -10})
    _cmp_run(home, workdir, 'e-0002', {'m': -5})
    row = compare_runs(home, 'e-0002')['rows'][0]
    assert row['delta'] == 5
    assert row['percent'] == 50.0


def test_compare_float_delta_matches_python(home, workdir):
    _cmp_run(home, workdir, 'e-0001', {'m': 0.1})
    _cmp_run(home, workdir, 'e-0002', {'m': 0.2})
    row = compare_runs(home, 'e-0002')['rows'][0]
    assert row['delta'] == 0.2 - 0.1
    assert row['percent'] == round((0.2 - 0.1) / abs(0.1) * 100, 4)


def test_compare_non_contiguous_sequences(home, workdir):
    _cmp_run(home, workdir, 'e-0001', {'a': 1})
    _cmp_run(home, workdir, 'e-0005', {'a': 2}, status='failed')
    _cmp_run(home, workdir, 'e-0010', {'a': 3})
    assert compare_runs(home, 'e-0010')['old_run'] == 'e-0001'


def test_compare_experiment_name_with_dash_digit(home, workdir):
    _cmp_run(home, workdir, 'a-1-0001', {'a': 1})
    _cmp_run(home, workdir, 'a-1-0002', {'a': 2})
    r = compare_runs(home, 'a-1-0002')
    assert r['experiment'] == 'a-1'
    assert r['new_run'] == 'a-1-0002'
    assert r['old_run'] == 'a-1-0001'


def test_compare_against_failed_missing_result_names_old(home, workdir):
    _cmp_run(home, workdir, 'e-0001', status='failed')
    _cmp_run(home, workdir, 'e-0002', {'a': 1})
    err = _code(compare_runs, home, 'e-0002', against='e-0001')
    assert err.code == 'RESULT_MISSING'
    assert 'e-0001' in err.message


def test_compare_rows_have_exact_keys(home, workdir):
    _cmp_run(home, workdir, 'e-0001', {'a': 1, 'b': 1})
    _cmp_run(home, workdir, 'e-0002', {'a': 2, 'c': 1})
    rows = compare_runs(home, 'e-0002')['rows']
    assert len(rows) == 3
    for r in rows:
        assert set(r) == {'group', 'metric', 'old', 'new', 'delta', 'percent', 'note'}


# ---- 结果文件快照 ----

def _snapshot(home, run_id, content):
    (run_paths(home, run_id).dir / 'result.json').write_bytes(content)


def test_compare_uses_per_run_snapshots(home, workdir):
    _register(home, workdir, 'e')
    for run_id, value in (('e-0001', 0.5), ('e-0002', 0.25)):
        make_run(home, run_id, cwd=workdir)
        _snapshot(home, run_id, json.dumps({'loss': value}).encode())
    # 当前文件已是最后一次运行的内容，不影响对比
    (workdir / 'result.json').write_bytes(b'{"loss": 0.25}')
    result = compare_runs(home, 'e-0002')
    row = result['rows'][0]
    assert (row['old'], row['new'], row['delta']) == (0.5, 0.25, -0.25)
    assert result['old_run'] == 'e-0001' and result['new_run'] == 'e-0002'
    assert isinstance(result['old_run'], str) and isinstance(result['new_run'], str)


def test_snapshot_takes_precedence_over_current_file(home, workdir):
    make_run(home, 'e-0001', cwd=workdir)
    _snapshot(home, 'e-0001', b'{"loss": 1}')
    (workdir / 'result.json').write_bytes(b'{"loss": 2}')
    assert get_results(home, 'e-0001')['metrics'] == {'': {'loss': 1}}
    (workdir / 'result.json').write_bytes(b'not json')
    res = get_results(home, 'e-0001')
    assert res['metrics'] == {'': {'loss': 1}} and res['result_error'] is None


def test_without_snapshot_falls_back_to_current_file(home, workdir):
    make_run(home, 'e-0001', cwd=workdir)
    (workdir / 'result.json').write_bytes(b'{"loss": 2}')
    assert get_results(home, 'e-0001')['metrics'] == {'': {'loss': 2}}
    (workdir / 'result.json').write_bytes(b'{"loss": 3}')
    assert get_results(home, 'e-0001')['metrics'] == {'': {'loss': 3}}


def test_invalid_snapshot_reports_result_invalid(home, workdir):
    make_run(home, 'e-0001', cwd=workdir)
    (workdir / 'result.json').write_bytes(b'{"loss": 2}')
    _snapshot(home, 'e-0001', b'oops')
    res = get_results(home, 'e-0001')
    assert res['metrics'] is None
    assert res['result_error']['code'] == 'RESULT_INVALID'
