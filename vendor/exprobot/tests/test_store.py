from __future__ import annotations

import json
import os
import sys
import threading
import time

import pytest

from exprobot.errors import ExprobotError
from exprobot.store import (
    experiment_dir,
    file_lock,
    get_experiment,
    list_experiments,
    read_json,
    register_experiment,
    run_dir,
    write_json_atomic,
)


def test_experiment_dir(tmp_path):
    assert experiment_dir(tmp_path, 'abc') == tmp_path / 'experiments' / 'abc'
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize('name', ['../x', 'A', '', 'a/b', '\ud800'])
def test_experiment_dir_invalid(tmp_path, name):
    with pytest.raises(ExprobotError) as exc:
        experiment_dir(tmp_path, name)
    assert exc.value.code == 'INVALID_NAME'


@pytest.mark.parametrize(('run_id', 'name'), [('abc-0001', 'abc'), ('a-1-0002', 'a-1')])
def test_run_dir(tmp_path, run_id, name):
    assert run_dir(tmp_path, run_id) == tmp_path / 'experiments' / name / 'runs' / run_id
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize('run_id', ['../x', 'abc', '\ud800'])
def test_run_dir_invalid(tmp_path, run_id):
    with pytest.raises(ExprobotError) as exc:
        run_dir(tmp_path, run_id)
    assert exc.value.code == 'INVALID_RUN_ID'


def test_write_json_atomic(tmp_path):
    path = tmp_path / 'new' / 'data.json'
    obj = {'中文': [1, '值'], 'a': 2}
    write_json_atomic(path, obj)
    assert path.read_bytes() == (json.dumps(obj, sort_keys=True, indent=2, ensure_ascii=False) + '\n').encode('utf-8')
    assert read_json(path) == obj
    write_json_atomic(path, {'new': 3})
    assert read_json(path) == {'new': 3}
    assert list(path.parent.iterdir()) == [path]


def test_write_json_failure_preserves_old_file(tmp_path):
    path = tmp_path / 'data.json'
    path.write_text('old', encoding='utf-8')
    with pytest.raises(TypeError):
        write_json_atomic(path, object())
    assert path.read_text(encoding='utf-8') == 'old'
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize('obj', [
    '\ud800', {'k\udfff': ['\ud800x', 'é☃']}, {'\udc00': 1},
])
def test_write_json_lone_surrogate_roundtrip(tmp_path, obj):
    path = tmp_path / 'data.json'
    write_json_atomic(path, obj)
    raw = path.read_bytes()
    assert raw.decode('utf-8')  # valid UTF-8
    assert json.loads(raw.decode('utf-8')) == obj
    assert read_json(path) == obj
    assert list(tmp_path.iterdir()) == [path]


def test_write_json_surrogate_escape_keeps_format(tmp_path):
    path = tmp_path / 'data.json'
    obj = {'b': '\ud800', 'a': '值', 'c': ['é', '\udfff']}
    write_json_atomic(path, obj)
    # a lone surrogate switches the whole document to ensure_ascii=True
    expected = (json.dumps(obj, sort_keys=True, indent=2, ensure_ascii=True) + '\n').encode('utf-8')
    assert path.read_bytes() == expected
    assert b'\\u503c' in expected and b'\\ud800' in expected
    assert expected.endswith(b'}\n')
    assert json.loads(path.read_text(encoding='utf-8')) == obj
    assert list(tmp_path.iterdir()) == [path]


def test_write_json_without_surrogate_keeps_raw_utf8(tmp_path):
    path = tmp_path / 'data.json'
    obj = {'b': '值é☃', 'a': 1}
    write_json_atomic(path, obj)
    assert path.read_bytes() == (json.dumps(obj, sort_keys=True, indent=2, ensure_ascii=False) + '\n').encode('utf-8')


def test_write_json_parent_is_file_raises_oserror_unchanged(tmp_path):
    (tmp_path / 'f').write_text('x', encoding='utf-8')
    with pytest.raises(OSError):
        write_json_atomic(tmp_path / 'f' / 'data.json', {'a': 1})
    assert list(tmp_path.iterdir()) == [tmp_path / 'f']


def test_write_json_replace_failure_cleans_up(tmp_path, monkeypatch):
    path = tmp_path / 'data.json'
    path.write_text('old', encoding='utf-8')
    def fail(*args):
        raise OSError('replace failed')
    monkeypatch.setattr('exprobot.store.os.replace', fail)
    with pytest.raises(OSError, match='replace failed'):
        write_json_atomic(path, {'a': 1})
    assert path.read_text(encoding='utf-8') == 'old'
    assert list(tmp_path.iterdir()) == [path]


def test_read_json_missing(tmp_path):
    with pytest.raises(FileNotFoundError):
        read_json(tmp_path / 'missing')


@pytest.mark.parametrize('content', [b'{bad', b'', b'\xff'])
def test_read_json_corrupt(tmp_path, content):
    path = tmp_path / 'bad.json'
    path.write_bytes(content)
    with pytest.raises(ExprobotError) as exc:
        read_json(path)
    assert exc.value.code == 'STORE_CORRUPT'
    assert str(path) in exc.value.message


@pytest.mark.parametrize('content', [
    b'NaN', b'Infinity', b'-Infinity', b'{"a": NaN}', b'[1, {"b": [Infinity]}]',
    b'{"a": {"b": -Infinity}}',
])
def test_read_json_rejects_non_finite(tmp_path, content):
    path = tmp_path / 'bad.json'
    path.write_bytes(content)
    with pytest.raises(ExprobotError) as exc:
        read_json(path)
    assert exc.value.code == 'STORE_CORRUPT'


@pytest.mark.parametrize('content', [b'1e999', b'-1e999', b'1E+400', b'{"a": [1e999, 2.5e-3]}'])
def test_read_json_valid_exponent_numbers_follow_json_decoder(tmp_path, content):
    path = tmp_path / 'exp.json'
    path.write_bytes(content)
    assert read_json(path) == json.loads(content.decode('utf-8'))


@pytest.mark.parametrize('content', [b'5', b'{"a": [1.5, "x", null, true]}', '{"值": "é"}'.encode('utf-8')])
def test_read_json_valid(tmp_path, content):
    path = tmp_path / 'ok.json'
    path.write_bytes(content)
    assert read_json(path) == json.loads(content.decode('utf-8'))


@pytest.mark.parametrize('content', [b'\xef\xbb\xbf{"a": 1}', b'\xff\xfe', b'"\xed\xa0\x80"'])
def test_read_json_bom_or_bad_bytes_is_corrupt(tmp_path, content):
    path = tmp_path / 'x.json'
    path.write_bytes(content)
    with pytest.raises(ExprobotError) as exc:
        read_json(path)
    assert exc.value.code == 'STORE_CORRUPT'


def test_file_lock_threads(tmp_path):
    path = tmp_path / 'nested' / 'lock'
    counter = 0
    failures = []
    def worker():
        nonlocal counter
        for _ in range(5):
            with file_lock(path):
                counter += 1
                if counter != 1:
                    failures.append(counter)
                time.sleep(0.01)
                counter -= 1
    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)
        assert not thread.is_alive()
    assert failures == []
    assert counter == 0
    assert path.is_file()


def test_file_lock_released_on_exception(tmp_path):
    path = tmp_path / 'lock'
    with pytest.raises(ValueError):
        with file_lock(path):
            raise ValueError('test')
    with file_lock(path):
        assert path.exists()


CMD = [sys.executable, '-c', 'pass']


@pytest.fixture
def workdir(tmp_path):
    path = tmp_path / 'work'
    path.mkdir()
    return path


@pytest.fixture
def reg_home(tmp_path):
    return tmp_path / 'reg_home'


def _reg(home, workdir, name='exp', **kw):
    args = dict(command=CMD, cwd=str(workdir), result_file='r.json')
    args.update(kw)
    return register_experiment(home, name, **args)


def test_register_ok(reg_home, workdir):
    home = reg_home
    link = workdir.parent / 'link'
    os.symlink(workdir, link)
    result = register_experiment(home, 'exp', CMD, str(link), 'a/./r.json')
    path = home / 'experiments' / 'exp' / 'experiment.json'
    with path.open(encoding='utf-8') as f:
        assert json.load(f) == result
    assert set(result) == {'name', 'command', 'cwd', 'result_file', 'timeout_seconds'}
    assert result['name'] == 'exp'
    assert result['command'] == CMD
    assert result['cwd'] == os.path.realpath(workdir)
    assert result['result_file'] == 'a/r.json'
    assert result['timeout_seconds'] is None
    assert (home / 'experiments' / 'exp' / 'runs').is_dir()
    assert list(path.parent.glob('.tmp-*')) == []
    other = _reg(home, workdir, 'other', timeout_seconds=5)
    assert other['timeout_seconds'] == 5.0
    assert isinstance(other['timeout_seconds'], float)
    assert read_json(home / 'experiments' / 'other' / 'experiment.json') == other


def test_register_duplicate_keeps_file(reg_home, workdir):
    home = reg_home
    _reg(home, workdir)
    path = home / 'experiments' / 'exp' / 'experiment.json'
    before = path.read_bytes()
    with pytest.raises(ExprobotError) as exc:
        _reg(home, workdir, command=[sys.executable, '-c', 'print(1)'], result_file='other.json')
    assert exc.value.code == 'EXPERIMENT_EXISTS'
    assert path.read_bytes() == before


@pytest.mark.parametrize(('kw', 'code'), [
    ({'name': '../x'}, 'INVALID_NAME'),
    ({'name': 'A'}, 'INVALID_NAME'),
    ({'command': 'ls'}, 'INVALID_COMMAND'),
    ({'command': []}, 'INVALID_COMMAND'),
    ({'cwd': 'MISSING'}, 'INVALID_CWD'),
    ({'result_file': '/abs'}, 'INVALID_RESULT_PATH'),
    ({'result_file': '../x'}, 'INVALID_RESULT_PATH'),
    ({'timeout_seconds': 0}, 'INVALID_TIMEOUT'),
    ({'timeout_seconds': True}, 'INVALID_TIMEOUT'),
    ({'name': '../x', 'command': []}, 'INVALID_NAME'),
    ({'command': [], 'cwd': 'MISSING'}, 'INVALID_COMMAND'),
    ({'cwd': 'MISSING', 'result_file': '/abs'}, 'INVALID_CWD'),
    ({'result_file': '/abs', 'timeout_seconds': 0}, 'INVALID_RESULT_PATH'),
])
def test_register_errors(reg_home, workdir, kw, code):
    home = reg_home
    kw = dict(kw)
    name = kw.pop('name', 'exp')
    if kw.get('cwd') == 'MISSING':
        kw['cwd'] = str(workdir / 'missing')
    with pytest.raises(ExprobotError) as exc:
        _reg(home, workdir, name, **kw)
    assert exc.value.code == code
    experiments = home / 'experiments'
    assert not experiments.exists() or list(experiments.iterdir()) == []


def test_get_experiment(reg_home, workdir):
    created = _reg(reg_home, workdir)
    assert get_experiment(reg_home, 'exp') == created


def test_get_experiment_errors(reg_home):
    home = reg_home
    with pytest.raises(ExprobotError) as exc:
        get_experiment(home, 'nope')
    assert exc.value.code == 'EXPERIMENT_NOT_FOUND'
    (home / 'experiments' / 'emptydir').mkdir(parents=True)
    with pytest.raises(ExprobotError) as exc:
        get_experiment(home, 'emptydir')
    assert exc.value.code == 'EXPERIMENT_NOT_FOUND'
    with pytest.raises(ExprobotError) as exc:
        get_experiment(home, '../x')
    assert exc.value.code == 'INVALID_NAME'
    for content in ('{bad', '[1]'):
        d = home / 'experiments' / 'broken'
        d.mkdir(parents=True, exist_ok=True)
        (d / 'experiment.json').write_text(content, encoding='utf-8')
        with pytest.raises(ExprobotError) as exc:
            get_experiment(home, 'broken')
        assert exc.value.code == 'STORE_CORRUPT'


def test_list_empty(reg_home, tmp_path):
    assert list_experiments(tmp_path / 'nonexistent') == []
    assert list_experiments(reg_home) == []
    (reg_home / 'experiments').mkdir(parents=True)
    assert list_experiments(reg_home) == []


def test_list_sorted_and_ignores_junk(reg_home, workdir):
    home = reg_home
    for name in ('b', 'a', 'c'):
        _reg(home, workdir, name)
    root = home / 'experiments'
    (root / 'Bad').mkdir()
    (root / 'Bad' / 'experiment.json').write_text('{}', encoding='utf-8')
    (root / 'nofile').mkdir()
    (root / 'plain').write_text('x', encoding='utf-8')
    result = list_experiments(home)
    assert [r['name'] for r in result] == ['a', 'b', 'c']
    assert result == [get_experiment(home, n) for n in 'abc']


def test_list_corrupt(reg_home, workdir):
    _reg(reg_home, workdir, 'a')
    _reg(reg_home, workdir, 'b')
    (reg_home / 'experiments' / 'b' / 'experiment.json').write_text('{bad', encoding='utf-8')
    with pytest.raises(ExprobotError) as exc:
        list_experiments(reg_home)
    assert exc.value.code == 'STORE_CORRUPT'


def _run_threads(funcs):
    barrier = threading.Barrier(len(funcs))
    outcomes = [None] * len(funcs)

    def runner(i, func):
        barrier.wait(timeout=5)
        try:
            outcomes[i] = ('ok', func())
        except ExprobotError as exc:
            outcomes[i] = ('err', exc.code)

    threads = [threading.Thread(target=runner, args=(i, f)) for i, f in enumerate(funcs)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
        assert not t.is_alive()
    return outcomes


def test_register_concurrent_same_name(reg_home, workdir):
    outcomes = _run_threads([lambda i=i: _reg(reg_home, workdir, 'same', result_file=f'r{i}.json') for i in range(8)])
    assert all(o is not None for o in outcomes)
    assert sum(1 for kind, _ in outcomes if kind == 'ok') == 1
    assert all(v == 'EXPERIMENT_EXISTS' for kind, v in outcomes if kind == 'err')
    winner = next(v for kind, v in outcomes if kind == 'ok')
    assert get_experiment(reg_home, 'same') == winner


def test_register_concurrent_different_names(reg_home, workdir):
    outcomes = _run_threads([lambda i=i: _reg(reg_home, workdir, f'e{i}') for i in range(8)])
    assert all(kind == 'ok' for kind, _ in outcomes)
    assert [r['name'] for r in list_experiments(reg_home)] == [f'e{i}' for i in range(8)]


def test_paths_inside_home(reg_home):
    base = reg_home.resolve()
    for path in (experiment_dir(reg_home, 'abc'), run_dir(reg_home, 'a-1-0002')):
        path.resolve().relative_to(base)
    with pytest.raises(ExprobotError) as exc:
        experiment_dir(reg_home, '../x')
    assert exc.value.code == 'INVALID_NAME'


# ---- 合并自原 test_store_edge.py 仍适用的边界用例 ----
def _code(func, *args, **kw):
    with pytest.raises(ExprobotError) as exc:
        func(*args, **kw)
    return exc.value.code


def test_name_40_chars_ok(reg_home, workdir):
    assert _reg(reg_home, workdir, 'a' * 40)['name'] == 'a' * 40
    assert get_experiment(reg_home, 'a' * 40)['name'] == 'a' * 40


BAD_NAMES = ['a' * 41, '-a', '_a', 'abc\n', None, 123]


@pytest.mark.parametrize('name', BAD_NAMES)
def test_register_rejects_bad_name(reg_home, workdir, name):
    assert _code(_reg, reg_home, workdir, name) == 'INVALID_NAME'


@pytest.mark.parametrize('name', BAD_NAMES)
def test_get_experiment_bad_name_before_not_found(reg_home, name):
    assert _code(get_experiment, reg_home, name) == 'INVALID_NAME'


@pytest.mark.parametrize('run_id', ['a-123', 'a-0001\n', 'A-0001', None])
def test_run_dir_invalid_run_id_edge(tmp_path, run_id):
    assert _code(run_dir, tmp_path, run_id) == 'INVALID_RUN_ID'
    assert list(tmp_path.iterdir()) == []


def test_run_dir_five_digits(tmp_path):
    assert run_dir(tmp_path, 'a-12345') == tmp_path / 'experiments' / 'a' / 'runs' / 'a-12345'
    assert list(tmp_path.iterdir()) == []


def test_write_json_unescaped_non_ascii(tmp_path):
    path = tmp_path / 'x.json'
    write_json_atomic(path, {'键': '值é☃'})
    text = path.read_bytes().decode('utf-8')
    assert '键' in text and '值é☃' in text
    assert '\\u' not in text
    assert text.endswith('\n')


def test_write_json_sorted_nested_keys(tmp_path):
    path = tmp_path / 'x.json'
    write_json_atomic(path, {'b': {'z': 1, 'a': 2}, 'a': {'y': 1, 'c': 2}})
    text = path.read_text(encoding='utf-8')
    assert text == json.dumps({'a': {'c': 2, 'y': 1}, 'b': {'a': 2, 'z': 1}}, indent=2) + '\n'


def test_write_json_repeated_leaves_only_target(tmp_path):
    path = tmp_path / 'x.json'
    for i in range(20):
        write_json_atomic(path, {'i': i})
    assert list(tmp_path.iterdir()) == [path]
    assert read_json(path) == {'i': 19}


def test_write_json_target_is_directory(tmp_path):
    target = tmp_path / 'dir'
    target.mkdir()
    with pytest.raises(OSError):
        write_json_atomic(target, {'a': 1})
    assert list(tmp_path.iterdir()) == [target]
    assert list(target.iterdir()) == []


def test_file_lock_creates_nested_dirs(tmp_path):
    path = tmp_path / 'a' / 'b' / 'c' / 'lock'
    with file_lock(path):
        assert path.is_file()


def test_file_lock_different_paths_independent(tmp_path):
    got_a = threading.Event()
    release_a = threading.Event()
    got_b = threading.Event()

    def holder():
        with file_lock(tmp_path / 'a'):
            got_a.set()
            release_a.wait(timeout=5)

    def other():
        with file_lock(tmp_path / 'b'):
            got_b.set()

    ta = threading.Thread(target=holder)
    ta.start()
    try:
        assert got_a.wait(timeout=2)
        tb = threading.Thread(target=other)
        tb.start()
        assert got_b.wait(timeout=2)
        tb.join(timeout=2)
        assert not tb.is_alive()
    finally:
        release_a.set()
        ta.join(timeout=5)
    assert not ta.is_alive()


def test_file_lock_eight_threads_no_overlap(tmp_path):
    path = tmp_path / 'lock'
    state = {'inside': 0, 'total': 0}
    failures = []

    def worker():
        for _ in range(50):
            with file_lock(path):
                state['inside'] += 1
                if state['inside'] != 1:
                    failures.append(state['inside'])
                state['total'] += 1
                state['inside'] -= 1

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)
        assert not t.is_alive()
    assert failures == []
    assert state['total'] == 400


def test_register_command_preserved(reg_home, workdir):
    cmd = [sys.executable, '-c', 'print(1)', 'a b', '中文 参数']
    _reg(reg_home, workdir, command=cmd)
    assert get_experiment(reg_home, 'exp')['command'] == cmd


def test_register_duplicate_with_invalid_args_reports_validation_first(reg_home, workdir):
    _reg(reg_home, workdir)
    assert _code(_reg, reg_home, workdir, command=[]) == 'INVALID_COMMAND'
    assert _code(_reg, reg_home, workdir) == 'EXPERIMENT_EXISTS'


@pytest.mark.parametrize('kw', [{'command': []}, {'result_file': '/abs'}, {'timeout_seconds': -1}])
def test_register_failure_leaves_no_experiment_dir(reg_home, workdir, kw):
    with pytest.raises(ExprobotError):
        _reg(reg_home, workdir, 'zed', **kw)
    assert not (reg_home / 'experiments' / 'zed').exists()


def test_list_30_names_sorted_and_stable(reg_home, workdir):
    names = ['a-1', 'a_1', 'a1', 'b'] + [f'n{i}' for i in range(26)]
    for n in reversed(names):
        _reg(reg_home, workdir, n)
    first = list_experiments(reg_home)
    seq = [r['name'] for r in first]
    assert seq == sorted(names)
    assert list_experiments(reg_home) == first


def test_list_bad_json_valid_name_dir_is_corrupt(reg_home, workdir):
    _reg(reg_home, workdir, 'a')
    d = reg_home / 'experiments' / 'valid-name'
    d.mkdir()
    (d / 'experiment.json').write_text('{bad', encoding='utf-8')
    assert _code(list_experiments, reg_home) == 'STORE_CORRUPT'


# ---- 返工新增：合法字段写入、读取错误、列表顺序、home 越界 ----
@pytest.mark.parametrize('field', ['command', 'result_file'])
def test_register_lone_surrogate_field_roundtrip(reg_home, workdir, field):
    if field == 'command':
        kw = {'command': [sys.executable, '-c', 'pass', '\ud800']}
    else:
        kw = {'result_file': '\ud800'}
    result = _reg(reg_home, workdir, **kw)
    path = reg_home / 'experiments' / 'exp' / 'experiment.json'
    assert path.read_bytes().decode('utf-8')
    with path.open(encoding='utf-8') as f:
        decoded = json.load(f)
    assert decoded == result
    assert get_experiment(reg_home, 'exp') == result
    assert set(result) == {'name', 'command', 'cwd', 'result_file', 'timeout_seconds'}
    assert result[field] == kw[field]
    assert list(path.parent.glob('.tmp-*')) == []


def test_register_surrogate_only_command_and_result_file(reg_home, workdir):
    result = _reg(reg_home, workdir, command=['\ud800'], result_file='\ud800')
    assert get_experiment(reg_home, 'exp') == result
    assert result['command'] == ['\ud800'] and result['result_file'] == '\ud800'


def test_get_experiment_record_is_directory_is_corrupt(reg_home):
    (reg_home / 'experiments' / 'exp' / 'experiment.json').mkdir(parents=True)
    assert _code(get_experiment, reg_home, 'exp') == 'STORE_CORRUPT'


def test_get_experiment_missing_dir_or_file_still_not_found(reg_home):
    assert _code(get_experiment, reg_home, 'exp') == 'EXPERIMENT_NOT_FOUND'
    (reg_home / 'experiments' / 'exp').mkdir(parents=True)
    assert _code(get_experiment, reg_home, 'exp') == 'EXPERIMENT_NOT_FOUND'


@pytest.mark.parametrize('text', [
    '{"name": "exp", "x": NaN}', '{"name": "exp", "x": {"y": [Infinity]}}', '{"name": "exp", "x": -Infinity}',
])
def test_get_experiment_non_finite_is_corrupt(reg_home, text):
    d = reg_home / 'experiments' / 'exp'
    d.mkdir(parents=True)
    (d / 'experiment.json').write_text(text, encoding='utf-8')
    assert _code(get_experiment, reg_home, 'exp') == 'STORE_CORRUPT'


def test_get_experiment_invalid_utf8_is_corrupt(reg_home):
    d = reg_home / 'experiments' / 'exp'
    d.mkdir(parents=True)
    (d / 'experiment.json').write_bytes(b'\xff')
    assert _code(get_experiment, reg_home, 'exp') == 'STORE_CORRUPT'


def test_list_swapped_records_are_corrupt(reg_home, workdir):
    _reg(reg_home, workdir, 'a')
    _reg(reg_home, workdir, 'b', result_file='other.json')
    a = reg_home / 'experiments' / 'a' / 'experiment.json'
    b = reg_home / 'experiments' / 'b' / 'experiment.json'
    ta, tb = a.read_bytes(), b.read_bytes()
    a.write_bytes(tb)
    b.write_bytes(ta)
    assert _code(list_experiments, reg_home) == 'STORE_CORRUPT'


def test_list_record_name_mismatch_single_is_corrupt(reg_home, workdir):
    _reg(reg_home, workdir, 'a')
    path = reg_home / 'experiments' / 'a' / 'experiment.json'
    data = read_json(path)
    data['name'] = 'zzz'
    write_json_atomic(path, data)
    assert _code(list_experiments, reg_home) == 'STORE_CORRUPT'


@pytest.fixture
def outside(tmp_path):
    path = tmp_path / 'outside'
    path.mkdir()
    return path


def _entries(path):
    return sorted(str(p.relative_to(path)) for p in path.rglob('*'))


def test_dirs_normal_layout_inside_home(reg_home, workdir):
    _reg(reg_home, workdir)
    base = os.path.realpath(reg_home)
    for p in (experiment_dir(reg_home, 'exp'), run_dir(reg_home, 'exp-0001')):
        assert os.path.commonpath([base, os.path.realpath(p)]) == base
    assert not run_dir(reg_home, 'exp-0001').exists()


def test_experiments_symlink_outside(reg_home, workdir, outside):
    reg_home.mkdir()
    os.symlink(outside, reg_home / 'experiments')
    assert _code(experiment_dir, reg_home, 'exp') == 'STORE_CORRUPT'
    assert _code(run_dir, reg_home, 'exp-0001') == 'STORE_CORRUPT'
    assert _code(_reg, reg_home, workdir) == 'STORE_CORRUPT'
    assert _code(get_experiment, reg_home, 'exp') == 'STORE_CORRUPT'
    assert _code(list_experiments, reg_home) == 'STORE_CORRUPT'
    assert _entries(outside) == []


def test_experiment_dir_symlink_outside(reg_home, workdir, outside):
    (reg_home / 'experiments').mkdir(parents=True)
    os.symlink(outside, reg_home / 'experiments' / 'exp')
    planted = {'name': 'exp', 'planted': 1}
    (outside / 'experiment.json').write_text(json.dumps(planted), encoding='utf-8')
    before = _entries(outside)
    assert _code(experiment_dir, reg_home, 'exp') == 'STORE_CORRUPT'
    assert _code(run_dir, reg_home, 'exp-0001') == 'STORE_CORRUPT'
    assert _code(get_experiment, reg_home, 'exp') == 'STORE_CORRUPT'
    assert _code(_reg, reg_home, workdir) == 'STORE_CORRUPT'
    assert _code(list_experiments, reg_home) == 'STORE_CORRUPT'
    assert _entries(outside) == before
    assert read_json(outside / 'experiment.json') == planted


def test_registry_lock_symlink_outside(reg_home, workdir, outside):
    reg_home.mkdir()
    target = outside / 'lockfile'
    os.symlink(target, reg_home / '.registry.lock')
    assert _code(_reg, reg_home, workdir) == 'STORE_CORRUPT'
    assert not target.exists()
    assert _entries(outside) == []
    assert not (reg_home / 'experiments' / 'exp' / 'experiment.json').exists()


def test_runs_symlink_outside(reg_home, workdir, outside):
    d = reg_home / 'experiments' / 'exp'
    d.mkdir(parents=True)
    os.symlink(outside, d / 'runs')
    assert _code(_reg, reg_home, workdir) == 'STORE_CORRUPT'
    assert _code(run_dir, reg_home, 'exp-0001') == 'STORE_CORRUPT'
    assert _entries(outside) == []
    assert not (d / 'experiment.json').exists()


def test_experiment_json_symlink_outside_file(reg_home, workdir, outside):
    d = reg_home / 'experiments' / 'exp'
    d.mkdir(parents=True)
    target = outside / 'secret.json'
    secret = {'name': 'exp', 'secret': 1}
    target.write_text(json.dumps(secret), encoding='utf-8')
    os.symlink(target, d / 'experiment.json')
    assert _code(get_experiment, reg_home, 'exp') == 'STORE_CORRUPT'
    assert _code(list_experiments, reg_home) == 'STORE_CORRUPT'
    assert _code(_reg, reg_home, workdir) == 'STORE_CORRUPT'
    assert read_json(target) == secret


def test_experiment_json_dangling_symlink_outside(reg_home, workdir, outside):
    d = reg_home / 'experiments' / 'exp'
    d.mkdir(parents=True)
    target = outside / 'new.json'
    os.symlink(target, d / 'experiment.json')
    assert _code(_reg, reg_home, workdir) == 'STORE_CORRUPT'
    assert _code(get_experiment, reg_home, 'exp') == 'STORE_CORRUPT'
    assert not target.exists()
    assert _entries(outside) == []


def test_symlink_inside_home_is_allowed(reg_home, workdir):
    (reg_home / 'real').mkdir(parents=True)
    os.symlink(reg_home / 'real', reg_home / 'experiments')
    result = _reg(reg_home, workdir)
    assert get_experiment(reg_home, 'exp') == result
    assert list_experiments(reg_home) == [result]


# ---- 返工新增：逐段越界检查、非常规文件登记、编码、注解 ----
def test_register_result_file_normalized_roundtrip(reg_home, workdir):
    assert _reg(reg_home, workdir, result_file='a/../b')['result_file'] == 'b'
    assert get_experiment(reg_home, 'exp')['result_file'] == 'b'
    assert read_json(reg_home / 'experiments' / 'exp' / 'experiment.json')['result_file'] == 'b'


def test_file_lock_public_annotation():
    import typing
    hints = typing.get_type_hints(file_lock)
    assert hints['return'] == typing.ContextManager[None]
    assert set(hints) == {'path', 'return'}


def _snapshot(path):
    """Every entry under path (links not followed) with type and, for files, content."""
    result = {}
    for root, dirs, files in os.walk(path, followlinks=False):
        for entry in dirs + files:
            full = os.path.join(root, entry)
            if os.path.islink(full):
                result[full] = ('link', os.readlink(full))
            elif os.path.isfile(full):
                with open(full, 'rb') as f:
                    result[full] = ('file', f.read())
            else:
                result[full] = ('dir', None)
    return result


SCENARIOS = ['experiments', 'expdir', 'lock', 'runs', 'record']
INTERFACES = ['experiment_dir', 'run_dir', 'register', 'get', 'list']


def _calls(home, workdir):
    return {
        'experiment_dir': lambda: experiment_dir(home, 'exp'),
        'run_dir': lambda: run_dir(home, 'exp-0001'),
        'register': lambda: register_experiment(home, 'exp', CMD, str(workdir), 'r.json'),
        'get': lambda: get_experiment(home, 'exp'),
        'list': lambda: list_experiments(home),
    }


def _build_escape(tmp_path, scenario, dangling):
    """Layout where one store path is a symlink to a target outside home."""
    home = tmp_path / 'home'
    outside = tmp_path / 'outside'
    home.mkdir()
    outside.mkdir()
    exp = home / 'experiments' / 'exp'
    target = outside / 'target'
    if scenario == 'experiments':
        if not dangling:
            (target / 'exp' / 'runs').mkdir(parents=True)
            (target / 'exp' / 'experiment.json').write_text('{"name": "exp"}', encoding='utf-8')
        os.symlink(target, home / 'experiments')
        return home, outside
    (home / 'experiments').mkdir()
    if scenario == 'expdir':
        if not dangling:
            (target / 'runs').mkdir(parents=True)
            (target / 'experiment.json').write_text('{"name": "exp"}', encoding='utf-8')
        os.symlink(target, exp)
        return home, outside
    exp.mkdir()
    if scenario == 'lock':
        if not dangling:
            target.write_text('keep', encoding='utf-8')
        os.symlink(target, home / '.registry.lock')
    elif scenario == 'runs':
        if not dangling:
            target.mkdir()
        os.symlink(target, exp / 'runs')
    else:
        if not dangling:
            target.write_text('{"name": "exp", "planted": 1}', encoding='utf-8')
        os.symlink(target, exp / 'experiment.json')
    return home, outside


@pytest.mark.parametrize('dangling', [False, True], ids=['live', 'dangling'])
@pytest.mark.parametrize('interface', INTERFACES)
@pytest.mark.parametrize('scenario', SCENARIOS)
def test_escaping_layout_is_store_corrupt(tmp_path, workdir, scenario, interface, dangling):
    home, outside = _build_escape(tmp_path, scenario, dangling)
    before_out, before_home = _snapshot(outside), _snapshot(home)
    assert _code(_calls(home, workdir)[interface]) == 'STORE_CORRUPT'
    assert _snapshot(outside) == before_out
    assert _snapshot(home) == before_home
    if dangling:
        assert not (outside / 'target').exists()


@pytest.mark.parametrize('interface', INTERFACES)
def test_leave_and_return_layout_is_store_corrupt(tmp_path, workdir, interface):
    home = tmp_path / 'home'
    outside = tmp_path / 'outside'
    real = home / 'real' / 'exp'
    (real / 'runs').mkdir(parents=True)
    (real / 'experiment.json').write_text('{"name": "exp"}', encoding='utf-8')
    outside.mkdir()
    os.symlink(real, outside / 'exp')       # outside/exp points back into home
    os.symlink(outside, home / 'experiments')
    before_out, before_home = _snapshot(outside), _snapshot(home)
    assert _code(_calls(home, workdir)[interface]) == 'STORE_CORRUPT'
    assert _snapshot(outside) == before_out
    assert _snapshot(home) == before_home


def test_list_escaping_entry_fails_whole_call(reg_home, workdir, outside):
    for name in ('a', 'z'):
        _reg(reg_home, workdir, name)
    mid = reg_home / 'experiments' / 'm'
    os.symlink(outside, mid)
    assert _code(list_experiments, reg_home) == 'STORE_CORRUPT'
    assert _entries(outside) == []
    # an invalid-name entry pointing outside is not a store path and is ignored
    mid.unlink()
    os.symlink(outside, reg_home / 'experiments' / 'Bad')
    assert [r['name'] for r in list_experiments(reg_home)] == ['a', 'z']


def test_run_dir_final_directory_link_outside(reg_home, workdir, outside):
    _reg(reg_home, workdir)
    os.symlink(outside, reg_home / 'experiments' / 'exp' / 'runs' / 'exp-0001')
    assert _code(run_dir, reg_home, 'exp-0001') == 'STORE_CORRUPT'
    assert experiment_dir(reg_home, 'exp') == reg_home / 'experiments' / 'exp'
    assert run_dir(reg_home, 'exp-0002') == reg_home / 'experiments' / 'exp' / 'runs' / 'exp-0002'
    assert _entries(outside) == []


@pytest.mark.parametrize('scenario', SCENARIOS)
def test_format_errors_come_before_layout_check(tmp_path, workdir, scenario):
    home, outside = _build_escape(tmp_path, scenario, False)
    before = _snapshot(outside)
    assert _code(experiment_dir, home, '../x') == 'INVALID_NAME'
    assert _code(run_dir, home, 'abc') == 'INVALID_RUN_ID'
    assert _code(get_experiment, home, 'A') == 'INVALID_NAME'
    assert _code(register_experiment, home, 'A', CMD, str(workdir), 'r.json') == 'INVALID_NAME'
    assert _code(register_experiment, home, 'exp', [], str(workdir), 'r.json') == 'INVALID_COMMAND'
    assert _code(register_experiment, home, 'exp', CMD, str(workdir / 'nope'), 'r.json') == 'INVALID_CWD'
    assert _code(register_experiment, home, 'exp', CMD, str(workdir), '/abs') == 'INVALID_RESULT_PATH'
    assert _code(register_experiment, home, 'exp', CMD, str(workdir), 'r.json', 0) == 'INVALID_TIMEOUT'
    assert _snapshot(outside) == before


def test_internal_links_are_allowed(tmp_path, workdir):
    home = tmp_path / 'home'
    (home / 'store' / 'ExpReal' / 'RunsReal').mkdir(parents=True)
    (home / 'store' / 'LockReal').write_text('', encoding='utf-8')
    os.symlink(home / 'store', home / 'experiments')
    os.symlink(home / 'store' / 'ExpReal', home / 'store' / 'exp')
    os.symlink(home / 'store' / 'ExpReal' / 'RunsReal', home / 'store' / 'ExpReal' / 'runs')
    os.symlink(home / 'store' / 'LockReal', home / '.registry.lock')
    assert experiment_dir(home, 'exp') == home / 'experiments' / 'exp'
    assert run_dir(home, 'exp-0001') == home / 'experiments' / 'exp' / 'runs' / 'exp-0001'
    result = register_experiment(home, 'exp', CMD, str(workdir), 'r.json')
    assert get_experiment(home, 'exp') == result
    assert [r['name'] for r in list_experiments(home)] == ['exp']


def test_internal_dangling_record_link_counts_as_missing(tmp_path):
    home = tmp_path / 'home'
    d = home / 'experiments' / 'exp'
    d.mkdir(parents=True)
    os.symlink(home / 'later.json', d / 'experiment.json')
    assert _code(get_experiment, home, 'exp') == 'EXPERIMENT_NOT_FOUND'
    assert list_experiments(home) == []
    assert experiment_dir(home, 'exp') == d
    (home / 'later.json').write_text('{"name": "exp", "k": 1}', encoding='utf-8')
    assert get_experiment(home, 'exp') == {'name': 'exp', 'k': 1}
    assert list_experiments(home) == [{'name': 'exp', 'k': 1}]


def test_path_functions_do_not_create_directories(tmp_path):
    home = tmp_path / 'home'
    experiment_dir(home, 'exp')
    run_dir(home, 'exp-0001')
    assert not home.exists()


# ---- 非常规文件型登记 ----
def _bounded(func, fifo=None, timeout=3.0):
    """Run func in a thread; fail (and release a blocked FIFO open) if it hangs."""
    box = {}

    def target():
        try:
            box['value'] = func()
        except BaseException as exc:  # noqa: BLE001
            box['exc'] = exc

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        if fifo is not None:
            try:
                os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
            except OSError:
                pass
            thread.join(1)
        pytest.fail('call blocked (probably opened a FIFO)')
    return box


def _bounded_code(func, fifo=None):
    box = _bounded(func, fifo)
    assert 'exc' in box, f'expected ExprobotError, got {box.get("value")!r}'
    assert isinstance(box['exc'], ExprobotError), repr(box['exc'])
    return box['exc'].code


def test_experiment_path_is_regular_file(reg_home, workdir):
    (reg_home / 'experiments').mkdir(parents=True)
    path = reg_home / 'experiments' / 'exp'
    path.write_text('plain', encoding='utf-8')
    assert _bounded_code(lambda: _reg(reg_home, workdir)) == 'STORE_CORRUPT'
    assert _code(get_experiment, reg_home, 'exp') == 'EXPERIMENT_NOT_FOUND'
    assert list_experiments(reg_home) == []
    assert path.read_text(encoding='utf-8') == 'plain'


@pytest.mark.parametrize('kind', ['dir', 'fifo'])
def test_record_is_not_a_regular_file_get_and_list(reg_home, kind):
    d = reg_home / 'experiments' / 'exp'
    d.mkdir(parents=True)
    record = d / 'experiment.json'
    if kind == 'dir':
        record.mkdir()
    else:
        os.mkfifo(record)
    fifo = record if kind == 'fifo' else None
    assert _bounded_code(lambda: get_experiment(reg_home, 'exp'), fifo) == 'STORE_CORRUPT'
    assert _bounded_code(lambda: list_experiments(reg_home), fifo) == 'STORE_CORRUPT'


def test_experiment_path_is_fifo(reg_home):
    (reg_home / 'experiments').mkdir(parents=True)
    fifo = reg_home / 'experiments' / 'exp'
    os.mkfifo(fifo)
    assert _bounded_code(lambda: get_experiment(reg_home, 'exp'), fifo) == 'EXPERIMENT_NOT_FOUND'
    assert _bounded(lambda: list_experiments(reg_home), fifo).get('value') == []


def test_register_home_is_regular_file_is_store_corrupt(tmp_path, workdir):
    home = tmp_path / 'home_file'
    home.write_text('x', encoding='utf-8')
    assert _code(_reg, home, workdir) == 'STORE_CORRUPT'
    assert home.read_text(encoding='utf-8') == 'x'


def test_record_name_mismatch_list_corrupt_get_returns_dict(reg_home):
    d = reg_home / 'experiments' / 'a'
    d.mkdir(parents=True)
    (d / 'experiment.json').write_text('{"name": "b"}', encoding='utf-8')
    assert _code(list_experiments, reg_home) == 'STORE_CORRUPT'
    assert get_experiment(reg_home, 'a') == {'name': 'b'}


@pytest.mark.parametrize('text', ['[1]', '"s"', '5', 'null'])
def test_non_dict_record_is_corrupt(reg_home, text):
    d = reg_home / 'experiments' / 'a'
    d.mkdir(parents=True)
    (d / 'experiment.json').write_text(text, encoding='utf-8')
    assert _code(list_experiments, reg_home) == 'STORE_CORRUPT'
    assert _code(get_experiment, reg_home, 'a') == 'STORE_CORRUPT'


# ---- 返工：FIFO 锁文件、代理字符对、权限错误、指数数字 ----
def test_registry_lock_fifo_is_store_corrupt_without_blocking(reg_home, workdir):
    reg_home.mkdir()
    fifo = reg_home / '.registry.lock'
    os.mkfifo(fifo)
    assert _bounded_code(lambda: _reg(reg_home, workdir), fifo) == 'STORE_CORRUPT'
    assert not (reg_home / 'experiments').exists()
    assert fifo.is_fifo()


def test_file_lock_fifo_is_store_corrupt_without_blocking(tmp_path):
    fifo = tmp_path / 'x.lock'
    os.mkfifo(fifo)

    def attempt():
        with file_lock(fifo):
            pass

    assert _bounded_code(attempt, fifo) == 'STORE_CORRUPT'


def test_registry_lock_symlink_inside_home_blocks_second_holder(reg_home):
    reg_home.mkdir()
    (reg_home / 'real.lock').write_text('', encoding='utf-8')
    link = reg_home / '.registry.lock'
    os.symlink(reg_home / 'real.lock', link)
    entered = threading.Event()
    with file_lock(link):
        def other():
            with file_lock(link):
                entered.set()

        thread = threading.Thread(target=other, daemon=True)
        thread.start()
        assert not entered.wait(0.3)
    assert entered.wait(3)
    thread.join(3)


PAIR = chr(0xD83D) + chr(0xDE00)


@pytest.mark.parametrize('field', ['command', 'result_file'])
def test_register_surrogate_pair_return_disk_get_agree(reg_home, workdir, field):
    if field == 'command':
        kw = dict(command=[sys.executable, '-c', 'pass', PAIR])
    else:
        kw = dict(result_file=PAIR)
    result = _reg(reg_home, workdir, **kw)
    path = reg_home / 'experiments' / 'exp' / 'experiment.json'
    with path.open(encoding='utf-8') as f:
        decoded = json.load(f)
    assert result == decoded == get_experiment(reg_home, 'exp')
    value = result[field][-1] if field == 'command' else result[field]
    assert value == '\U0001F600'
    assert set(result) == {'name', 'command', 'cwd', 'result_file', 'timeout_seconds'}
    assert list(path.parent.glob('.tmp-*')) == []


def _deny_stat(monkeypatch, target):
    real = os.stat
    target = os.fspath(target)

    def fake(path, *args, **kwargs):
        # like a real EACCES: the directory itself and everything below it is unreachable
        text = os.fspath(path)
        if text == target or text.startswith(target + os.sep):
            raise PermissionError(13, 'Permission denied', target)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, 'stat', fake)


def test_register_stat_access_error_is_store_corrupt_and_keeps_record(reg_home, workdir, monkeypatch):
    _reg(reg_home, workdir)
    directory = reg_home / 'experiments' / 'exp'
    path = directory / 'experiment.json'
    original = path.read_bytes()
    directory.joinpath('runs').rmdir()
    with monkeypatch.context() as m:
        _deny_stat(m, path)
        with pytest.raises(ExprobotError) as exc:
            _reg(reg_home, workdir, command=[sys.executable, '-c', 'print(1)'])
        assert exc.value.code == 'STORE_CORRUPT'
    # nothing created or written, and the old record is byte-for-byte intact
    assert not (directory / 'runs').exists()
    assert path.read_bytes() == original
    assert list(directory.glob('.tmp-*')) == []
    # after the injection is undone the normal duplicate check applies again
    assert _code(_reg, reg_home, workdir) == 'EXPERIMENT_EXISTS'
    assert path.read_bytes() == original


@pytest.mark.parametrize('which', ['root', 'directory', 'record'])
def test_stat_access_error_is_store_corrupt_get_and_list(reg_home, workdir, monkeypatch, which):
    _reg(reg_home, workdir)
    target = reg_home / 'experiments'
    if which != 'root':
        target = target / 'exp'
    if which == 'record':
        target = target / 'experiment.json'
    _deny_stat(monkeypatch, target)
    assert _code(get_experiment, reg_home, 'exp') == 'STORE_CORRUPT'
    assert _code(list_experiments, reg_home) == 'STORE_CORRUPT'
