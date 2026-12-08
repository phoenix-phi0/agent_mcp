from __future__ import annotations

import fcntl
import os
import subprocess
import sys
import threading
import time

import pytest

from exprobot import runstate, store
from exprobot.errors import ExprobotError
from exprobot.runstate import (get_run, is_watcher_alive, kill_group, list_run_ids, read_record,
                               resolve_run, run_paths, update_record, wait_run)


def assert_code(code, func, *args):
    with pytest.raises(ExprobotError) as exc:
        func(*args)
    assert exc.value.code == code


def test_run_paths(tmp_path):
    home = tmp_path / 'home'
    d = home / 'experiments' / 'a' / 'runs' / 'a-0001'
    paths = run_paths(home, 'a-0001')
    assert tuple(paths) == (d, d / 'run.json', d / 'output.log', d / 'alive.lock', d / 'run.lock')
    assert not home.exists()


@pytest.mark.parametrize('run_id', ['x', 'A-0001', 123, '\ud800'])
def test_run_paths_invalid(tmp_path, run_id):
    assert_code('INVALID_RUN_ID', run_paths, tmp_path, run_id)


def test_run_paths_outside_symlink(tmp_path):
    home = tmp_path / 'home'
    (home / 'experiments').mkdir(parents=True)
    (home / 'experiments' / 'a').symlink_to(tmp_path / 'outside')
    assert_code('STORE_CORRUPT', run_paths, home, 'a-0001')


def test_list_run_ids(tmp_path):
    home = tmp_path / 'home'
    exp = home / 'experiments' / 'a'
    store.write_json_atomic(exp / 'experiment.json', {'name': 'a'})
    assert list_run_ids(home, 'a') == []
    runs = exp / 'runs'
    for name in ['a-0002', 'a-0010', 'a-0001', 'b-0001', 'a-x', 'a-00001']:
        (runs / name).mkdir(parents=True)
    (runs / 'a-0003').write_text('', encoding='utf-8')
    assert list_run_ids(home, 'a') == ['a-00001', 'a-0001', 'a-0002', 'a-0010']


@pytest.mark.parametrize('name', ['A', '\ud800'])
def test_list_invalid_name(tmp_path, name):
    assert_code('INVALID_NAME', list_run_ids, tmp_path, name)


def test_list_missing_experiment(tmp_path):
    assert_code('EXPERIMENT_NOT_FOUND', list_run_ids, tmp_path, 'a')


def test_read_record(tmp_path):
    record = {'run_id': 'a-0001', 'nested': [1, '\ud800']}
    store.write_json_atomic(run_paths(tmp_path, 'a-0001').record, record)
    assert read_record(tmp_path, 'a-0001') == record


def test_read_missing(tmp_path):
    assert_code('RUN_NOT_FOUND', read_record, tmp_path, 'a-0001')


@pytest.mark.parametrize('content', ['garbage', '[]'])
def test_read_corrupt(tmp_path, content):
    path = run_paths(tmp_path, 'a-0001').record
    path.parent.mkdir(parents=True)
    path.write_text(content, encoding='utf-8')
    assert_code('STORE_CORRUPT', read_record, tmp_path, 'a-0001')


@pytest.mark.parametrize('run_id', ['x', 123, '\ud800'])
def test_read_invalid_id(tmp_path, run_id):
    assert_code('INVALID_RUN_ID', read_record, tmp_path, run_id)


def make_run(home, run_id='a-0001', record=None):
    paths = run_paths(home, run_id)
    paths.dir.mkdir(parents=True)
    store.write_json_atomic(paths.record, record if record is not None else {'run_id': run_id, 'status': 'running'})
    return paths


def test_update_record(tmp_path):
    paths = make_run(tmp_path)

    def mutate(rec):
        rec['status'] = 'ok'
        rec['n'] = 1

    result = update_record(tmp_path, 'a-0001', mutate)
    assert result == {'run_id': 'a-0001', 'status': 'ok', 'n': 1}
    assert store.read_json(paths.record) == result


def test_update_record_mutate_error(tmp_path):
    paths = make_run(tmp_path)
    before = paths.record.read_bytes()

    def bad(rec):
        rec['status'] = 'failed'
        raise ValueError('boom')

    with pytest.raises(ValueError, match='boom'):
        update_record(tmp_path, 'a-0001', bad)
    assert paths.record.read_bytes() == before
    # 锁已释放
    assert update_record(tmp_path, 'a-0001', lambda r: r.update(x=1))['x'] == 1


def test_update_record_concurrent(tmp_path):
    paths = make_run(tmp_path)
    errors = []

    def worker(key):
        try:
            for _ in range(20):
                update_record(tmp_path, 'a-0001', lambda r: r.__setitem__(key, r.get(key, 0) + 1))
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(k,)) for k in ('p', 'q')]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)
    assert not errors
    rec = store.read_json(paths.record)
    assert rec['p'] == 20 and rec['q'] == 20


def test_update_record_not_found_creates_nothing(tmp_path):
    home = tmp_path / 'home'
    assert_code('RUN_NOT_FOUND', update_record, home, 'a-0001', lambda r: None)
    assert not home.exists()
    # 运行目录存在但没有 run.json：不创建 run.lock
    paths = run_paths(home, 'a-0001')
    paths.dir.mkdir(parents=True)
    assert_code('RUN_NOT_FOUND', update_record, home, 'a-0001', lambda r: None)
    assert list(paths.dir.iterdir()) == []


@pytest.mark.parametrize('run_id', ['x', 123, '\ud800'])
def test_update_record_invalid_id(tmp_path, run_id):
    assert_code('INVALID_RUN_ID', update_record, tmp_path, run_id, lambda r: None)


@pytest.mark.parametrize('content', ['garbage', '[]'])
def test_update_record_corrupt(tmp_path, content):
    paths = run_paths(tmp_path, 'a-0001')
    paths.dir.mkdir(parents=True)
    paths.record.write_text(content, encoding='utf-8')
    called = []
    assert_code('STORE_CORRUPT', update_record, tmp_path, 'a-0001', called.append)
    assert called == []
    assert paths.record.read_text(encoding='utf-8') == content


def test_watcher_alive(tmp_path):
    paths = make_run(tmp_path)
    assert is_watcher_alive(tmp_path, 'a-0001') is False
    assert not paths.alive_lock.exists()
    paths.alive_lock.write_text('', encoding='utf-8')
    assert is_watcher_alive(tmp_path, 'a-0001') is False
    fd = os.open(paths.alive_lock, os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        assert is_watcher_alive(tmp_path, 'a-0001') is True
        assert is_watcher_alive(tmp_path, 'a-0001') is True
        fcntl.flock(fd, fcntl.LOCK_UN)
        assert is_watcher_alive(tmp_path, 'a-0001') is False
    finally:
        os.close(fd)


@pytest.mark.parametrize('run_id', ['x', 123])
def test_watcher_alive_invalid_id(tmp_path, run_id):
    assert_code('INVALID_RUN_ID', is_watcher_alive, tmp_path, run_id)


@pytest.mark.parametrize('pgid', [None, 0, 1, -5, 'x', 1.5, True])
def test_kill_group_noop(pgid):
    kill_group(pgid)


def test_kill_group_kills_process():
    p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'], start_new_session=True)
    try:
        kill_group(p.pid)
        assert p.wait(timeout=5) == -9
        kill_group(p.pid)  # 已结束：不抛异常
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()


def run_record(run_id='a-0001', **kw):
    rec = {'run_id': run_id, 'experiment': 'a', 'status': 'running', 'command': ['x'], 'cwd': '/tmp',
           'result_file': 'r.json', 'timeout_seconds': None, 'started_at': 100.0, 'finished_at': None,
           'pid': 123, 'pgid': 123, 'watcher_pid': 1, 'exit_code': None, 'error': None}
    rec.update(kw)
    return rec


@pytest.fixture
def kills(monkeypatch):
    calls = []
    monkeypatch.setattr(runstate, 'kill_group', lambda pgid: calls.append(pgid))
    return calls


class HoldAlive:
    def __init__(self, paths):
        self.fd = os.open(paths.alive_lock, os.O_CREAT | os.O_RDWR)
        fcntl.flock(self.fd, fcntl.LOCK_EX)

    def release(self):
        if self.fd is not None:
            fcntl.flock(self.fd, fcntl.LOCK_UN)
            os.close(self.fd)
            self.fd = None


@pytest.fixture
def hold():
    holders = []

    def make(paths):
        h = HoldAlive(paths)
        holders.append(h)
        return h

    yield make
    for h in holders:
        h.release()


@pytest.mark.parametrize('exit_code', [None, 7])
@pytest.mark.parametrize('create_lock', [False, True])
def test_get_run_watcher_lost(tmp_path, kills, exit_code, create_lock):
    paths = make_run(tmp_path, record=run_record(exit_code=exit_code, pgid=4321))
    if create_lock:
        paths.alive_lock.write_text('', encoding='utf-8')
    before = time.time()
    view = get_run(tmp_path, 'a-0001')
    assert view['status'] == 'failed'
    assert view['error'] == 'watcher_lost'
    assert view['finished_at'] is not None and view['finished_at'] >= before
    assert view['exit_code'] == exit_code
    disk = read_record(tmp_path, 'a-0001')
    assert disk['status'] == 'failed' and disk['error'] == 'watcher_lost'
    assert disk['exit_code'] == exit_code
    assert disk['finished_at'] == view['finished_at']
    assert kills == [4321]
    assert resolve_run(tmp_path, 'a-0001') == disk
    assert kills == [4321]


def test_get_run_alive_lock_held_then_released(tmp_path, kills, hold):
    paths = make_run(tmp_path, record=run_record())
    h = hold(paths)
    before = paths.record.read_bytes()
    assert get_run(tmp_path, 'a-0001')['status'] == 'running'
    assert paths.record.read_bytes() == before
    assert kills == []
    h.release()
    assert get_run(tmp_path, 'a-0001')['status'] == 'failed'
    assert read_record(tmp_path, 'a-0001')['status'] == 'failed'
    assert kills == [123]


@pytest.mark.parametrize('status', ['ok', 'failed', 'timeout', 'cancelled'])
@pytest.mark.parametrize('lock', [False, True])
def test_resolve_run_terminal_untouched(tmp_path, kills, status, lock):
    paths = make_run(tmp_path, record=run_record(status=status, finished_at=105.0, exit_code=0))
    if lock:
        paths.alive_lock.write_text('', encoding='utf-8')
    before = paths.record.read_bytes()
    result = resolve_run(tmp_path, 'a-0001')
    assert paths.record.read_bytes() == before
    assert result == read_record(tmp_path, 'a-0001')
    assert result['status'] == status and result['error'] is None
    assert kills == []


def test_resolve_run_missing_pgid(tmp_path, kills):
    rec = run_record()
    del rec['pgid']
    make_run(tmp_path, record=rec)
    assert resolve_run(tmp_path, 'a-0001')['status'] == 'failed'
    assert kills == [None]


def test_resolve_run_mutate_rechecks(tmp_path, monkeypatch, kills):
    # 外层看到 running 且无 watcher，但进 mutate 时记录已被改成终态：不改、不 kill
    make_run(tmp_path, record=run_record())
    real_update = runstate.update_record

    def racing_update(home, run_id, mutate):
        real_update(home, run_id, lambda r: r.update(status='ok', finished_at=101.0))
        return real_update(home, run_id, mutate)

    monkeypatch.setattr(runstate, 'update_record', racing_update)
    result = resolve_run(tmp_path, 'a-0001')
    assert result['status'] == 'ok' and result['error'] is None and result['finished_at'] == 101.0
    assert kills == []


def test_resolve_run_real_kill(tmp_path):
    p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'], start_new_session=True)
    try:
        make_run(tmp_path, record=run_record(pid=p.pid, pgid=p.pid))
        assert resolve_run(tmp_path, 'a-0001')['status'] == 'failed'
        assert p.wait(timeout=5) == -9
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()


def test_get_run_duration_and_log(tmp_path, monkeypatch, kills, hold):
    paths = make_run(tmp_path, record=run_record(status='ok', started_at=100.0, finished_at=102.3456))
    view = get_run(tmp_path, 'a-0001')
    assert view['duration_seconds'] == 2.346
    assert view['log_file'] == str(paths.log.resolve())
    assert os.path.isabs(view['log_file']) and view['log_file'].endswith('output.log')
    assert view['status'] == 'ok' and view['run_id'] == 'a-0001'

    make_run(tmp_path, 'a-0002', run_record('a-0002', status='cancelled', finished_at=None))
    assert get_run(tmp_path, 'a-0002')['duration_seconds'] is None

    make_run(tmp_path, 'a-0003', run_record('a-0003', started_at=None, status='ok', finished_at=5.0))
    assert get_run(tmp_path, 'a-0003')['duration_seconds'] is None

    hold(make_run(tmp_path, 'a-0004', run_record('a-0004')))
    monkeypatch.setattr(time, 'time', lambda: 130.0001)
    assert get_run(tmp_path, 'a-0004')['duration_seconds'] == 30.0


def test_get_run_relative_home(tmp_path, monkeypatch):
    import pathlib
    monkeypatch.chdir(tmp_path)
    make_run(pathlib.Path('rel_home'), record=run_record(status='ok', finished_at=101.0))
    view = get_run(pathlib.Path('rel_home'), 'a-0001')
    assert os.path.isabs(view['log_file'])
    assert view['log_file'] == str(tmp_path / 'rel_home' / 'experiments' / 'a' / 'runs' / 'a-0001' / 'output.log')


def test_wait_run_terminal_immediate(tmp_path):
    make_run(tmp_path, record=run_record(status='ok', finished_at=101.0))
    t0 = time.monotonic()
    assert wait_run(tmp_path, 'a-0001', 5)['status'] == 'ok'
    assert time.monotonic() - t0 < 0.2


def test_wait_run_timeout_running(tmp_path, hold):
    hold(make_run(tmp_path, record=run_record()))
    t0 = time.monotonic()
    view = wait_run(tmp_path, 'a-0001', 0.3)
    elapsed = time.monotonic() - t0
    assert view['status'] == 'running'
    assert 0.25 <= elapsed <= 1.0


def test_wait_run_zero_checks_once(tmp_path, hold, monkeypatch):
    hold(make_run(tmp_path, record=run_record()))
    calls = []
    real = runstate.get_run
    monkeypatch.setattr(runstate, 'get_run', lambda *a: calls.append(1) or real(*a))
    t0 = time.monotonic()
    assert wait_run(tmp_path, 'a-0001', 0)['status'] == 'running'
    assert time.monotonic() - t0 < 0.2
    assert len(calls) == 1


def test_wait_run_released_during_wait(tmp_path, kills, hold):
    h = hold(make_run(tmp_path, record=run_record()))
    timer = threading.Timer(0.2, h.release)
    timer.start()
    try:
        t0 = time.monotonic()
        view = wait_run(tmp_path, 'a-0001', 5)
        assert time.monotonic() - t0 < 2
        assert view['status'] == 'failed' and view['error'] == 'watcher_lost'
    finally:
        timer.join()


def test_run_errors(tmp_path):
    assert_code('RUN_NOT_FOUND', resolve_run, tmp_path, 'a-0001')
    assert_code('RUN_NOT_FOUND', get_run, tmp_path, 'a-0001')
    assert_code('RUN_NOT_FOUND', wait_run, tmp_path, 'a-0001', 0)
    assert_code('INVALID_RUN_ID', resolve_run, tmp_path, 'bad')
    assert_code('INVALID_RUN_ID', get_run, tmp_path, 'bad')
    assert_code('INVALID_RUN_ID', wait_run, tmp_path, 'bad', 0)
    path = run_paths(tmp_path, 'a-0002')
    path.dir.mkdir(parents=True)
    path.record.write_text('garbage', encoding='utf-8')
    assert_code('STORE_CORRUPT', get_run, tmp_path, 'a-0002')


@pytest.mark.parametrize('timeout', [-1, 86401, float('nan'), float('inf'), True, '1', None])
def test_wait_run_invalid_timeout(tmp_path, timeout):
    # 先校验 timeout，再检查运行是否存在：运行不存在也报 INVALID_ARGUMENT
    assert_code('INVALID_ARGUMENT', wait_run, tmp_path, 'a-0001', timeout)
    make_run(tmp_path, record=run_record(status='ok', finished_at=101.0))
    assert_code('INVALID_ARGUMENT', wait_run, tmp_path, 'a-0001', timeout)


def make_finished_runs(home, experiment, *sequences):
    for sequence in sequences:
        run_id = f'{experiment}-{sequence:04d}'
        record = run_record(run_id, experiment=experiment, status='ok',
                            finished_at=101.25, exit_code=0)
        make_run(home, run_id, record)


def test_list_runs_order_limit_and_views(home, workdir):
    store.register_experiment(home, 'a', ['x'], str(workdir), 'r.json')
    make_finished_runs(home, 'a', 2, 3, 1)

    views = runstate.list_runs(home, 'a')
    assert [view['run_id'] for view in views] == ['a-0003', 'a-0002', 'a-0001']
    for view in views:
        assert view['duration_seconds'] == 1.25
        assert view['log_file'] == str(run_paths(home, view['run_id']).log)
    assert runstate.list_runs(home, 'a', 2) == views[:2]
    assert runstate.list_runs(home, 'a', 0) == []
    assert runstate.list_runs(home, 'a', 10000) == views


def test_list_runs_applies_limit_before_reading_records(home, workdir):
    store.register_experiment(home, 'a', ['x'], str(workdir), 'r.json')
    make_finished_runs(home, 'a', 2)
    missing_record = run_paths(home, 'a-0001')
    missing_record.dir.mkdir()

    assert runstate.list_runs(home, 'a', 0) == []
    assert [view['run_id'] for view in runstate.list_runs(home, 'a', 1)] == ['a-0002']
    assert_code('RUN_NOT_FOUND', runstate.list_runs, home, 'a')


def test_list_runs_no_runs(home, workdir):
    store.register_experiment(home, 'a', ['x'], str(workdir), 'r.json')
    assert runstate.list_runs(home, 'a') == []


@pytest.mark.parametrize('name', ['Bad Name', '\ud800'])
def test_list_runs_invalid_name(home, name):
    assert_code('INVALID_NAME', runstate.list_runs, home, name)
    assert_code('INVALID_NAME', runstate.list_runs, home, name, -1)


def test_list_runs_missing_experiment(home):
    assert_code('EXPERIMENT_NOT_FOUND', runstate.list_runs, home, 'a')
    assert_code('EXPERIMENT_NOT_FOUND', runstate.list_runs, home, 'a', 0)


@pytest.mark.parametrize('limit', [-1, 10001, True, '3', 1.5])
def test_list_runs_invalid_limit(home, workdir, limit):
    assert_code('INVALID_ARGUMENT', runstate.list_runs, home, 'a', limit)
    store.register_experiment(home, 'a', ['x'], str(workdir), 'r.json')
    assert_code('INVALID_ARGUMENT', runstate.list_runs, home, 'a', limit)


def test_list_overview_order_registrations_and_recent(home, workdir):
    for name in ('zeta', 'alpha'):
        store.register_experiment(home, name, ['x'], str(workdir), 'r.json')
        make_finished_runs(home, name, 3, 1, 2, 4, 6, 5)

    names = ('alpha', 'zeta')
    registrations = [store.get_experiment(home, name) for name in names]
    for args, sequences in [((), [6, 5, 4, 3, 2]), ((1,), [6]),
                            ((0,), []), ((1000,), [6, 5, 4, 3, 2, 1])]:
        overview = runstate.list_overview(home, *args)
        assert overview == [
            {'experiment': registration,
             'runs': [get_run(home, f'{name}-{seq:04d}') for seq in sequences]}
            for name, registration in zip(names, registrations)
        ]


def test_list_overview_no_experiments(home):
    assert runstate.list_overview(home) == []
    assert runstate.list_overview(home / 'missing') == []


@pytest.mark.parametrize('recent', [-1, 1001, True, '3', 1.5, None])
def test_list_overview_invalid_recent(home, recent):
    assert_code('INVALID_ARGUMENT', runstate.list_overview, home, recent)


def test_run_lists_propagate_store_corruption(home):
    record = store.experiment_dir(home, 'a') / 'experiment.json'
    record.parent.mkdir(parents=True)
    record.write_text('garbage', encoding='utf-8')
    assert_code('STORE_CORRUPT', runstate.list_runs, home, 'a')
    assert_code('STORE_CORRUPT', runstate.list_overview, home)
    assert_code('INVALID_ARGUMENT', runstate.list_overview, home, -1)


def test_run_lists_are_deterministic(home, workdir):
    for name in ('zeta', 'alpha'):
        store.register_experiment(home, name, ['x'], str(workdir), 'r.json')
        make_finished_runs(home, name, 2, 1)

    assert runstate.list_runs(home, 'alpha') == runstate.list_runs(home, 'alpha')
    assert runstate.list_overview(home) == runstate.list_overview(home)
