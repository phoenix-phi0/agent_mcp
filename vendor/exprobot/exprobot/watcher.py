from __future__ import annotations

import os
import pathlib
import subprocess
import tempfile
import time

from exprobot import runstate, validate
from exprobot.errors import ExprobotError

SNAPSHOT_NAME = 'result.json'


def snapshot_result(home: pathlib.Path, run_id: str) -> None:
    """尽力把结果文件原样拷到 runs/<run_id>/result.json；任何失败都静默跳过。"""
    tmp_name = None
    try:
        record = runstate.read_record(home, run_id)
        source = validate.resolve_within(record.get('cwd'), record.get('result_file'))
        if not os.path.isfile(source):
            return
        data = source.read_bytes()
        directory = runstate.run_paths(home, run_id).dir
        target = directory / SNAPSHOT_NAME
        fd, tmp_name = tempfile.mkstemp(prefix='.result.', suffix='.tmp', dir=str(directory))
        with os.fdopen(fd, 'wb') as handle:
            handle.write(data)
        os.replace(tmp_name, target)
        tmp_name = None
    except (OSError, ExprobotError, TypeError):
        pass
    finally:
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def main(argv: list[str]) -> int:
    home = pathlib.Path(argv[0])
    run_id = argv[1]
    # alive_fd 由 start_run 通过 pass_fds 交来，持有到进程退出，不关闭也不传给实验命令
    int(argv[2])
    log_path = runstate.run_paths(home, run_id).log
    spawned: list[subprocess.Popen] = []

    def spawn(record: dict) -> None:
        if record.get('status') != 'running':
            return
        with open(log_path, 'ab') as log:
            try:
                proc = subprocess.Popen(
                    record['command'], cwd=record['cwd'], stdin=subprocess.DEVNULL,
                    stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
                    shell=False)
            except OSError as exc:
                record['status'] = 'failed'
                record['error'] = f'spawn_failed: {exc}'
                record['finished_at'] = time.time()
                return
        record['pid'] = proc.pid
        record['pgid'] = proc.pid
        spawned.append(proc)

    record = runstate.update_record(home, run_id, spawn)
    if not spawned:
        return 0
    proc = spawned[0]
    pgid = record['pgid']

    timed_out = False
    try:
        proc.wait(timeout=record.get('timeout_seconds'))
    except subprocess.TimeoutExpired:
        timed_out = True

    def mark_timeout(rec: dict) -> None:
        if rec.get('status') == 'running':
            rec['status'] = 'timeout'
            rec['finished_at'] = time.time()

    if timed_out:
        # 先杀进程组并尽力快照，再写 timeout 终态，保证非 running 时快照已落盘
        runstate.kill_group(pgid)
        proc.wait()
        snapshot_result(home, run_id)
        runstate.update_record(home, run_id, mark_timeout)
    returncode = proc.returncode

    def mark_done(rec: dict) -> None:
        if rec.get('status') == 'running':
            rec['status'] = 'ok' if returncode == 0 else 'failed'
            rec['finished_at'] = time.time()

    if not timed_out:
        snapshot_result(home, run_id)
        runstate.update_record(home, run_id, mark_done)

    def fill(rec: dict) -> None:
        if rec.get('exit_code') is None:
            rec['exit_code'] = returncode
        if rec.get('finished_at') is None:
            rec['finished_at'] = time.time()

    runstate.update_record(home, run_id, fill)
    runstate.kill_group(pgid)
    return 0
