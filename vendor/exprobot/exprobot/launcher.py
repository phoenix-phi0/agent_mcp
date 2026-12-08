from __future__ import annotations

import fcntl
import os
import pathlib
import shutil
import subprocess
import sys
import time

from exprobot import runstate, store, validate
from exprobot.errors import ExprobotError

BOOT = ("import sys; sys.path.insert(0, sys.argv[1]); "
        "from exprobot.watcher import main; sys.exit(main(sys.argv[2:]))")


def _launch(home: pathlib.Path, name: str, exp: dict) -> str:
    """在 .start.lock 内建运行并拉起 watcher，返回 run_id。"""
    ids = runstate.list_run_ids(home, name)
    for existing in ids:
        if runstate.resolve_run(home, existing).get('status') == 'running':
            raise ExprobotError(
                'EXPERIMENT_BUSY', f'Experiment {name} already has a running run: {existing}')
    cwd = exp['cwd']
    if not isinstance(cwd, str) or not os.path.isdir(cwd):
        raise ExprobotError('INVALID_CWD', f'Working directory no longer exists: {cwd}')
    seq = 1
    if ids:
        seq = validate.parse_run_id(ids[-1])[1] + 1
    run_id = validate.format_run_id(name, seq)
    paths = runstate.run_paths(home, run_id)
    paths.dir.mkdir(parents=True)
    fd = None
    try:
        paths.log.write_bytes(b'')
        fd = os.open(str(paths.alive_lock), os.O_RDWR | os.O_CREAT, 0o644)
        fcntl.flock(fd, fcntl.LOCK_EX)
        store.write_json_atomic(paths.record, {
            'run_id': run_id, 'experiment': name, 'status': 'running',
            'command': exp['command'], 'cwd': exp['cwd'], 'result_file': exp['result_file'],
            'timeout_seconds': exp['timeout_seconds'], 'started_at': time.time(),
            'finished_at': None, 'pid': None, 'pgid': None, 'watcher_pid': None,
            'exit_code': None, 'error': None,
        })
    except BaseException:
        # 没有 run.json 的半成品目录会让之后每次 start 的 resolve_run 失败，必须清掉
        if fd is not None:
            os.close(fd)
        shutil.rmtree(str(paths.dir), ignore_errors=True)
        raise
    try:
        package_parent = str(pathlib.Path(__file__).resolve().parent.parent)
        try:
            proc = subprocess.Popen(
                [sys.executable, '-c', BOOT, package_parent, str(home), run_id, str(fd)],
                pass_fds=[fd], start_new_session=True, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                cwd=str(paths.dir), close_fds=True)
        except OSError as exc:
            def fail(rec: dict) -> None:
                rec['status'] = 'failed'
                rec['error'] = f'start_failed: {exc}'
                rec['finished_at'] = time.time()
            runstate.update_record(home, run_id, fail)
            raise ExprobotError('START_FAILED', f'Cannot start watcher for {run_id}: {exc}') from exc
    finally:
        os.close(fd)

    def set_watcher(rec: dict) -> None:
        rec['watcher_pid'] = proc.pid
    runstate.update_record(home, run_id, set_watcher)
    return run_id


def start_run(home: pathlib.Path, name: str) -> dict:
    exp = store.get_experiment(home, name)
    with store.file_lock(store.experiment_dir(home, name) / '.start.lock'):
        run_id = _launch(home, name, exp)
    deadline = time.monotonic() + 5.0
    while True:
        record = runstate.read_record(home, run_id)
        if record.get('pid') is not None or record.get('status') != 'running':
            break
        if time.monotonic() >= deadline:
            break
        time.sleep(0.01)
    return runstate.get_run(home, run_id)


def cancel_run(home: pathlib.Path, run_id: str) -> dict:
    record = runstate.resolve_run(home, run_id)
    if record.get('status') != 'running':
        raise ExprobotError('RUN_NOT_RUNNING', f'Run is not running: {run_id}')

    def mutate(rec: dict) -> None:
        if rec.get('status') != 'running':
            raise ExprobotError('RUN_NOT_RUNNING', f'Run is not running: {run_id}')
        rec['status'] = 'cancelled'
        rec['finished_at'] = time.time()

    rec = runstate.update_record(home, run_id, mutate)
    runstate.kill_group(rec.get('pgid'))
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        if runstate.read_record(home, run_id).get('exit_code') is not None:
            break
        time.sleep(0.01)
    return runstate.get_run(home, run_id)
