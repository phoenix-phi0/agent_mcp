from __future__ import annotations

import os
import signal
import sys
import threading
import time

import pytest

from exprobot import launcher, runstate, store, watcher
from exprobot.errors import ExprobotError
from tests.conftest import py


def test_cancelled_before_spawn(tmp_path):
    home = tmp_path / 'home'
    home.mkdir()
    workdir = tmp_path / 'work'
    workdir.mkdir()
    command = [sys.executable, '-c', 'open("marker","w").write("x")']
    exp = store.register_experiment(home, 'e', command, str(workdir), 'r.json')
    run_id = 'e-0001'
    paths = runstate.run_paths(home, run_id)
    paths.dir.mkdir(parents=True)
    paths.log.write_bytes(b'')
    now = time.time()
    store.write_json_atomic(paths.record, {
        'run_id': run_id, 'experiment': 'e', 'status': 'cancelled',
        'command': exp['command'], 'cwd': exp['cwd'], 'result_file': exp['result_file'],
        'timeout_seconds': exp['timeout_seconds'], 'started_at': now, 'finished_at': now,
        'pid': None, 'pgid': None, 'watcher_pid': None, 'exit_code': None, 'error': None,
    })
    fd = os.open(str(tmp_path / 'alive'), os.O_RDWR | os.O_CREAT)
    try:
        assert watcher.main([str(home), run_id, str(fd)]) == 0
    finally:
        os.close(fd)
    assert not (workdir / 'marker').exists()
    record = runstate.read_record(home, run_id)
    assert record['status'] == 'cancelled'
    assert record['pid'] is None


@pytest.fixture
def cleanup(home):
    names = []
    yield names
    for name in names:
        try:
            ids = runstate.list_run_ids(home, name)
        except ExprobotError:
            continue
        for run_id in ids:
            try:
                rec = runstate.read_record(home, run_id)
            except ExprobotError:
                continue
            runstate.kill_group(rec.get('pgid'))
            runstate.kill_group(rec.get('watcher_pid'))


def _register(home, workdir, cleanup, name, command, timeout=None):
    cleanup.append(name)
    return store.register_experiment(home, name, command, str(workdir), 'r.json', timeout)


def test_start_run_ok(home, workdir, cleanup):
    _register(home, workdir, cleanup, 'e', py('-c', 'print(1)'))
    view = launcher.start_run(home, 'e')
    assert view['run_id'] == 'e-0001'
    assert view['status'] in ('running', 'ok')
    assert view['watcher_pid'] is not None
    final = runstate.wait_run(home, 'e-0001', 10)
    assert final['status'] == 'ok'
    assert final['exit_code'] == 0
    assert '1' in open(final['log_file'], encoding='utf-8').read()


def test_start_run_unknown_and_invalid_name(home):
    with pytest.raises(ExprobotError) as info:
        launcher.start_run(home, 'nope')
    assert info.value.code == 'EXPERIMENT_NOT_FOUND'
    with pytest.raises(ExprobotError) as info:
        launcher.start_run(home, 'Bad Name')
    assert info.value.code == 'INVALID_NAME'


def test_start_run_cwd_removed(home, workdir, cleanup):
    _register(home, workdir, cleanup, 'e', py('-c', 'print(1)'))
    workdir.rmdir()
    with pytest.raises(ExprobotError) as info:
        launcher.start_run(home, 'e')
    assert info.value.code == 'INVALID_CWD'
    assert runstate.list_run_ids(home, 'e') == []


def test_start_run_spawn_failed(home, workdir, cleanup):
    _register(home, workdir, cleanup, 'e', ['/nonexistent/cmd-xyz'])
    view = launcher.start_run(home, 'e')
    final = runstate.wait_run(home, view['run_id'], 10)
    assert final['status'] == 'failed'
    assert final['error'].startswith('spawn_failed')


def test_busy_cancel_and_restart(home, workdir, cleanup):
    _register(home, workdir, cleanup, 'e', py('-c', 'import time; time.sleep(60)'))
    first = launcher.start_run(home, 'e')
    assert first['run_id'] == 'e-0001'
    assert first['status'] == 'running'
    with pytest.raises(ExprobotError) as info:
        launcher.start_run(home, 'e')
    assert info.value.code == 'EXPERIMENT_BUSY'
    assert 'e-0001' in info.value.message
    view = launcher.cancel_run(home, 'e-0001')
    assert view['status'] == 'cancelled'
    assert view['finished_at'] is not None
    with pytest.raises(ExprobotError) as info:
        launcher.cancel_run(home, 'e-0001')
    assert info.value.code == 'RUN_NOT_RUNNING'
    second = launcher.start_run(home, 'e')
    assert second['run_id'] == 'e-0002'
    launcher.cancel_run(home, 'e-0002')


def test_cancel_run_errors(home):
    with pytest.raises(ExprobotError) as info:
        launcher.cancel_run(home, 'bad id')
    assert info.value.code == 'INVALID_RUN_ID'
    with pytest.raises(ExprobotError) as info:
        launcher.cancel_run(home, 'e-0001')
    assert info.value.code == 'RUN_NOT_FOUND'


# ---- 补充用例 ----

def _gone(pid, limit=5.0):
    deadline = time.time() + limit
    while time.time() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        try:
            with open('/proc/%d/stat' % pid) as f:
                if f.read().rsplit(')', 1)[1].split()[0] == 'Z':
                    return True
        except OSError:
            return True
        time.sleep(0.05)
    return False


def _wait_file(path, limit=5.0):
    deadline = time.time() + limit
    while time.time() < deadline:
        if path.exists() and path.read_text().strip():
            return int(path.read_text().strip())
        time.sleep(0.05)
    raise AssertionError('pid file not written')


def _wait_pgid(home, run_id, limit=5.0):
    deadline = time.time() + limit
    while time.time() < deadline:
        pgid = runstate.read_record(home, run_id)['pgid']
        if pgid is not None:
            return pgid
        time.sleep(0.05)
    raise AssertionError('pgid not set')


def test_stderr_goes_to_same_log(home, workdir, cleanup):
    code = 'import sys; print("out-line"); sys.stderr.write("err-line\\n")'
    _register(home, workdir, cleanup, 'e', py('-c', code))
    view = launcher.start_run(home, 'e')
    final = runstate.wait_run(home, view['run_id'], 10)
    text = open(final['log_file'], encoding='utf-8').read()
    assert final['status'] == 'ok' and final['exit_code'] == 0
    assert 'out-line' in text and 'err-line' in text


def test_nonzero_exit_failed(home, workdir, cleanup):
    _register(home, workdir, cleanup, 'e', py('-c', 'import sys; sys.exit(3)'))
    view = launcher.start_run(home, 'e')
    final = runstate.wait_run(home, view['run_id'], 10)
    assert final['status'] == 'failed'
    assert final['exit_code'] == 3


def test_timeout_kills_grandchild(home, workdir, cleanup):
    pidfile = workdir / 'child.pid'
    code = ('import subprocess, sys, time\n'
            'p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])\n'
            'open(%r, "w").write(str(p.pid))\n'
            'time.sleep(60)\n' % str(pidfile))
    _register(home, workdir, cleanup, 'e', py('-c', code), timeout=1)
    view = launcher.start_run(home, 'e')
    final = runstate.wait_run(home, view['run_id'], 10)
    assert final['status'] == 'timeout'
    assert _gone(_wait_file(pidfile))


def test_cancel_kills_process_group(home, workdir, cleanup):
    _register(home, workdir, cleanup, 'e', py('-c', 'import time; time.sleep(60)'))
    view = launcher.start_run(home, 'e')
    pgid = _wait_pgid(home, view['run_id'])
    out = launcher.cancel_run(home, view['run_id'])
    assert out['status'] == 'cancelled'
    assert _gone(pgid)


def test_restart_after_terminal_increments(home, workdir, cleanup):
    _register(home, workdir, cleanup, 'e', py('-c', 'print(1)'))
    first = launcher.start_run(home, 'e')
    runstate.wait_run(home, first['run_id'], 10)
    second = launcher.start_run(home, 'e')
    assert second['run_id'] == 'e-0002'
    runstate.wait_run(home, 'e-0002', 10)


def test_watcher_lost_and_restart(home, workdir, cleanup):
    pidfile = workdir / 'cmd.pid'
    code = 'import os, time; open(%r, "w").write(str(os.getpid())); time.sleep(60)' % str(pidfile)
    _register(home, workdir, cleanup, 'e', py('-c', code))
    view = launcher.start_run(home, 'e')
    run_id = view['run_id']
    cmd_pid = _wait_file(pidfile)
    wpid = runstate.read_record(home, run_id)['watcher_pid']
    os.kill(wpid, signal.SIGKILL)
    assert _gone(wpid)
    got = runstate.get_run(home, run_id)
    assert got['status'] == 'failed'
    assert got['error'] == 'watcher_lost'
    assert _gone(cmd_pid)
    again = launcher.start_run(home, 'e')
    assert again['run_id'] == 'e-0002'
    launcher.cancel_run(home, 'e-0002')


def test_watcher_in_new_session(home, workdir, cleanup):
    _register(home, workdir, cleanup, 'e', py('-c', 'import time; time.sleep(60)'))
    view = launcher.start_run(home, 'e')
    wpid = runstate.read_record(home, view['run_id'])['watcher_pid']
    assert os.getsid(wpid) != os.getsid(0)
    launcher.cancel_run(home, view['run_id'])


def test_logs_isolated_between_runs(home, workdir, cleanup):
    _register(home, workdir, cleanup, 'e', py('-c', 'print("AAA-first")'))
    a = launcher.start_run(home, 'e')
    fa = runstate.wait_run(home, a['run_id'], 10)
    exp = store.get_experiment(home, 'e')
    exp['command'] = py('-c', 'print("BBB-second")')
    store.write_json_atomic(store.experiment_dir(home, 'e') / 'experiment.json', exp)
    b = launcher.start_run(home, 'e')
    fb = runstate.wait_run(home, b['run_id'], 10)
    ta = open(fa['log_file'], encoding='utf-8').read()
    tb = open(fb['log_file'], encoding='utf-8').read()
    assert fa['log_file'] != fb['log_file']
    assert 'AAA-first' in ta and 'BBB-second' not in ta
    assert 'BBB-second' in tb and 'AAA-first' not in tb


def test_concurrent_start_only_one_wins(home, workdir, cleanup):
    _register(home, workdir, cleanup, 'e', py('-c', 'import time; time.sleep(60)'))
    results = []

    def go():
        try:
            results.append(('ok', launcher.start_run(home, 'e')))
        except ExprobotError as e:
            results.append(('err', e.code))

    threads = [threading.Thread(target=go) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(15)
    assert sorted(r[0] for r in results) == ['err', 'ok']
    assert [r[1] for r in results if r[0] == 'err'] == ['EXPERIMENT_BUSY']
    launcher.cancel_run(home, 'e-0001')


def test_alive_lock_released_after_finish(home, workdir, cleanup):
    _register(home, workdir, cleanup, 'e', py('-c', 'print(1)'))
    view = launcher.start_run(home, 'e')
    runstate.wait_run(home, view['run_id'], 10)
    wpid = runstate.read_record(home, view['run_id'])['watcher_pid']
    assert _gone(wpid)
    assert runstate.is_watcher_alive(home, view['run_id']) is False


# ---- 结果文件快照 ----

def _register_rf(home, workdir, cleanup, name, command, timeout=None):
    cleanup.append(name)
    return store.register_experiment(home, name, command, str(workdir), 'result.json', timeout)


def _snap(home, run_id):
    return runstate.run_paths(home, run_id).dir / 'result.json'


def test_snapshot_written_before_terminal_state(home, workdir, cleanup):
    code = "open('result.json','wb').write(b'[1, 2]')"
    _register_rf(home, workdir, cleanup, 'e', py('-c', code))
    view = launcher.start_run(home, 'e')
    final = runstate.wait_run(home, view['run_id'], 10)
    assert final['status'] == 'ok'
    assert _snap(home, view['run_id']).read_bytes() == b'[1, 2]'
    assert _snap(home, view['run_id']).read_bytes() == (workdir / 'result.json').read_bytes()


def test_snapshot_taken_on_failed_exit_and_not_validated(home, workdir, cleanup):
    code = "open('result.json','wb').write(b'not json'); raise SystemExit(2)"
    _register_rf(home, workdir, cleanup, 'e', py('-c', code))
    view = launcher.start_run(home, 'e')
    final = runstate.wait_run(home, view['run_id'], 10)
    assert final['status'] == 'failed'
    assert _snap(home, view['run_id']).read_bytes() == b'not json'


def test_no_snapshot_when_result_file_absent(home, workdir, cleanup):
    _register_rf(home, workdir, cleanup, 'e', py('-c', 'print(1)'))
    view = launcher.start_run(home, 'e')
    final = runstate.wait_run(home, view['run_id'], 10)
    assert final['status'] == 'ok'
    assert not _snap(home, view['run_id']).exists()


def test_no_snapshot_when_result_file_is_directory(home, workdir, cleanup):
    _register_rf(home, workdir, cleanup, 'e', py('-c', "import os; os.mkdir('result.json')"))
    view = launcher.start_run(home, 'e')
    final = runstate.wait_run(home, view['run_id'], 10)
    assert final['status'] == 'ok'
    assert not _snap(home, view['run_id']).exists()


def test_no_snapshot_when_result_file_escapes_cwd(home, workdir, tmp_path, cleanup):
    outside = tmp_path / 'outside.json'
    outside.write_bytes(b'[0]')
    code = "import os; os.symlink(%r, 'result.json')" % str(outside)
    _register_rf(home, workdir, cleanup, 'e', py('-c', code))
    view = launcher.start_run(home, 'e')
    final = runstate.wait_run(home, view['run_id'], 10)
    assert final['status'] == 'ok'
    assert not _snap(home, view['run_id']).exists()


def test_snapshot_taken_on_timeout(home, workdir, cleanup):
    code = "import time; open('result.json','wb').write(b'[7]'); time.sleep(60)"
    _register_rf(home, workdir, cleanup, 'e', py('-c', code), timeout=1)
    view = launcher.start_run(home, 'e')
    final = runstate.wait_run(home, view['run_id'], 10)
    assert final['status'] == 'timeout'
    assert _snap(home, view['run_id']).read_bytes() == b'[7]'
