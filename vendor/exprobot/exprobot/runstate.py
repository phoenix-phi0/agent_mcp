from __future__ import annotations

import errno
import fcntl
import os
import pathlib
import signal
import time
from typing import Callable, NamedTuple

from exprobot import store, validate
from exprobot.errors import ExprobotError


class RunPaths(NamedTuple):
    dir: pathlib.Path
    record: pathlib.Path
    log: pathlib.Path
    alive_lock: pathlib.Path
    lock: pathlib.Path


def run_paths(home: pathlib.Path, run_id: str) -> RunPaths:
    directory = store.run_dir(home, run_id)
    return RunPaths(directory, directory / 'run.json', directory / 'output.log',
                    directory / 'alive.lock', directory / 'run.lock')


def list_run_ids(home: pathlib.Path, experiment: str) -> list[str]:
    directory = store.experiment_dir(home, experiment)
    store.get_experiment(home, experiment)
    runs = directory / 'runs'
    try:
        entries = list(runs.iterdir())
    except FileNotFoundError:
        return []
    result = []
    for entry in entries:
        if not entry.is_dir():
            continue
        try:
            name, sequence = validate.parse_run_id(entry.name)
        except ExprobotError as exc:
            if exc.code != 'INVALID_RUN_ID':
                raise
            continue
        if name == experiment:
            result.append((sequence, entry.name))
    result.sort()
    return [name for _, name in result]


def read_record(home: pathlib.Path, run_id: str) -> dict:
    path = run_paths(home, run_id).record
    try:
        record = store.read_json(path)
    except FileNotFoundError as exc:
        raise ExprobotError('RUN_NOT_FOUND', f'Run not found: {run_id}') from exc
    if not isinstance(record, dict):
        raise ExprobotError('STORE_CORRUPT', f'Run record is not an object: {path}')
    return record


def update_record(home: pathlib.Path, run_id: str, mutate: Callable[[dict], None]) -> dict:
    paths = run_paths(home, run_id)
    # 先检查再加锁：file_lock 会创建父目录和 run.lock，不能给不存在的运行留下空目录
    if not paths.record.exists():
        raise ExprobotError('RUN_NOT_FOUND', f'Run not found: {run_id}')
    with store.file_lock(paths.lock):
        record = read_record(home, run_id)  # 不加锁；file_lock 不可重入
        mutate(record)
        store.write_json_atomic(paths.record, record)
        return record


def is_watcher_alive(home: pathlib.Path, run_id: str) -> bool:
    paths = run_paths(home, run_id)
    try:
        fd = os.open(paths.alive_lock, os.O_RDONLY)
    except FileNotFoundError:
        return False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        except OSError as exc:
            if exc.errno in (errno.EWOULDBLOCK, errno.EAGAIN):
                return True
            raise
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


def kill_group(pgid: int | None) -> None:
    if not isinstance(pgid, int) or isinstance(pgid, bool) or pgid <= 1:
        return
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def resolve_run(home: pathlib.Path, run_id: str) -> dict:
    record = read_record(home, run_id)
    if record.get('status') != 'running' or is_watcher_alive(home, run_id):
        return record
    changed = False

    def mutate(rec: dict) -> None:
        nonlocal changed
        if rec.get('status') != 'running':
            return
        if is_watcher_alive(home, run_id):
            return
        rec['status'] = 'failed'
        rec['error'] = 'watcher_lost'
        rec['finished_at'] = time.time()
        changed = True

    updated = update_record(home, run_id, mutate)
    if changed:
        kill_group(updated.get('pgid'))
    return updated


def _number_or_none(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


def get_run(home: pathlib.Path, run_id: str) -> dict:
    record = resolve_run(home, run_id)
    view = dict(record)
    started = _number_or_none(record.get('started_at'))
    duration = None
    if started is not None:
        if record.get('status') == 'running':
            duration = round(time.time() - started, 3)
        else:
            finished = _number_or_none(record.get('finished_at'))
            if finished is not None:
                duration = round(finished - started, 3)
    view['duration_seconds'] = duration
    view['log_file'] = os.path.abspath(str(run_paths(home, run_id).log))
    return view


def wait_run(home: pathlib.Path, run_id: str, timeout: float) -> dict:
    timeout = validate.validate_number_range(timeout, 'timeout', 0, 86400)
    read_record(home, run_id)
    deadline = time.monotonic() + timeout
    while True:
        view = get_run(home, run_id)
        if view.get('status') != 'running':
            return view
        now = time.monotonic()
        if now >= deadline:
            return view
        time.sleep(min(0.05, deadline - now))


def list_runs(home: pathlib.Path, experiment: str, limit: int | None = None) -> list[dict]:
    # Validate both arguments before list_run_ids checks the store layout.
    experiment = validate.validate_name(experiment)
    if limit is not None:
        limit = validate.validate_int_range(limit, 'limit', 0, 10000)
    ids = list_run_ids(home, experiment)
    ids.reverse()
    return [get_run(home, run_id) for run_id in ids[:limit]]


def list_overview(home: pathlib.Path, recent: int = 5) -> list[dict]:
    recent = validate.validate_int_range(recent, 'recent', 0, 1000)
    experiments = sorted(store.list_experiments(home), key=lambda exp: exp['name'])
    return [{'experiment': exp, 'runs': list_runs(home, exp['name'], recent)}
            for exp in experiments]
