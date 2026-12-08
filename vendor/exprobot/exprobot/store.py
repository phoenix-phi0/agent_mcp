from __future__ import annotations

import contextlib
import fcntl
import json
import os
import pathlib
import stat
import tempfile
from typing import ContextManager, Iterator

from exprobot.errors import ExprobotError
from exprobot.validate import (
    parse_run_id,
    validate_command,
    validate_cwd,
    validate_name,
    validate_result_file,
    validate_timeout,
)


def _corrupt(message: str) -> ExprobotError:
    return ExprobotError('STORE_CORRUPT', message)


def _check_inside(base: str, path: pathlib.Path) -> None:
    """Raise STORE_CORRUPT if path (symlinks resolved, dangling ones too) leaves base."""
    try:
        real = os.path.realpath(path)
        inside = os.path.commonpath([base, real]) == base
    except (TypeError, ValueError, OSError):
        inside = False
    if not inside:
        raise _corrupt(f'Path resolves outside the data directory: {path}')


def _check_layout(home: pathlib.Path, name: str, *extra: pathlib.Path) -> None:
    """Check every store path of one experiment segment by segment.

    Each of experiments, the experiment directory, .registry.lock, runs and
    experiment.json (plus any extra path) must resolve inside realpath(home) on its
    own, so a layout that leaves home half-way and comes back is still rejected.
    Only existing parts matter; missing paths are fine and nothing is created.
    """
    base = os.path.realpath(home)
    root = home / 'experiments'
    directory = root / name
    for path in (root, directory, home / '.registry.lock', directory / 'runs',
                 directory / 'experiment.json', *extra):
        _check_inside(base, path)


def experiment_dir(home: pathlib.Path, name: str) -> pathlib.Path:
    name = validate_name(name)
    _check_layout(home, name)
    return home / 'experiments' / name


def run_dir(home: pathlib.Path, run_id: str) -> pathlib.Path:
    name, _ = parse_run_id(run_id)
    result = home / 'experiments' / name / 'runs' / run_id
    _check_layout(home, name, result)
    return result


def write_json_atomic(path: pathlib.Path, obj: object) -> None:
    text = json.dumps(obj, sort_keys=True, indent=2, ensure_ascii=False) + '\n'
    try:
        data = text.encode('utf-8')
    except UnicodeEncodeError:
        # Lone surrogates cannot be UTF-8 encoded: re-serialize the whole document
        # with ASCII escapes, which is always valid JSON.
        data = (json.dumps(obj, sort_keys=True, indent=2, ensure_ascii=True) + '\n').encode('ascii')
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(dir=path.parent, prefix='.tmp-')
    try:
        try:
            file = os.fdopen(fd, 'wb')
        except BaseException:
            os.close(fd)
            raise
        with file:
            file.write(data)
        os.replace(temp_name, path)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


def _reject_constant(name: str) -> object:
    raise ValueError(f'Non-finite JSON constant: {name}')


def read_json(path: pathlib.Path) -> object:
    try:
        with path.open('r', encoding='utf-8') as file:
            return json.load(file, parse_constant=_reject_constant)
    except (ValueError, RecursionError) as exc:  # includes JSONDecodeError, UnicodeDecodeError
        raise ExprobotError('STORE_CORRUPT', f'Invalid JSON in {path}') from exc


@contextlib.contextmanager
def _locked(path: pathlib.Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    # O_NONBLOCK keeps a FIFO from blocking the open; only regular files may be locks.
    fd = os.open(path, os.O_RDONLY | os.O_CREAT | os.O_NONBLOCK | os.O_CLOEXEC, 0o666)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise _corrupt(f'Lock path is not a regular file: {path}')
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def file_lock(path: pathlib.Path) -> ContextManager[None]:
    """Lock a file exclusively; acquiring the same lock again is not reentrant."""
    return _locked(path)


def register_experiment(
    home: pathlib.Path,
    name: str,
    command: list[str],
    cwd: str,
    result_file: str,
    timeout_seconds: float | None = None,
) -> dict:
    name = validate_name(name)
    command = validate_command(command)
    cwd = validate_cwd(cwd)
    result_file = validate_result_file(result_file)
    timeout_seconds = validate_timeout(timeout_seconds)
    record = {
        'name': name,
        'command': command,
        'cwd': cwd,
        'result_file': result_file,
        'timeout_seconds': timeout_seconds,
    }
    # Return what a standard JSON decoder reads back from disk: an adjacent high/low
    # surrogate pair written as \u escapes decodes to a single character.
    record = json.loads(json.dumps(record, ensure_ascii=True))
    _check_layout(home, name)
    directory = home / 'experiments' / name
    path = directory / 'experiment.json'
    try:
        with file_lock(home / '.registry.lock'):
            _check_layout(home, name)
            if os.path.lexists(directory) and not directory.is_dir():
                raise _corrupt(f'Experiment path is not a directory: {directory}')
            # Tell "missing" from "present" from "cannot tell": os.path.exists would
            # report an inspection failure (e.g. EACCES) as missing and overwrite the record.
            try:
                os.stat(path)
            except (FileNotFoundError, NotADirectoryError):
                pass  # absent (or dangling inside home): free to register
            except OSError as exc:
                raise _corrupt(f'Cannot inspect {path}: {exc}') from exc
            else:
                raise ExprobotError('EXPERIMENT_EXISTS', f'Experiment already registered: {name}')
            (directory / 'runs').mkdir(parents=True, exist_ok=True)
            _check_layout(home, name)
            write_json_atomic(path, record)
    except OSError as exc:
        raise _corrupt(f'Cannot register experiment {name}: {exc}') from exc
    return record


def _is_dir(path: pathlib.Path) -> bool:
    """True for a directory; False if absent or not a directory; access errors are STORE_CORRUPT."""
    try:
        return stat.S_ISDIR(os.stat(path).st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError as exc:
        raise _corrupt(f'Cannot inspect {path}: {exc}') from exc


def _read_record(home: pathlib.Path, name: str) -> dict | None:
    """Return the record of a validated name, or None if it is absent.

    The layout must already be checked. A missing or non-directory experiment path and
    a missing (or internally dangling) experiment.json count as absent; an
    experiment.json that is not a regular file is STORE_CORRUPT and is never opened.
    """
    directory = home / 'experiments' / name
    path = directory / 'experiment.json'
    try:
        if not _is_dir(directory):
            return None
        mode = os.stat(path).st_mode
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as exc:
        raise _corrupt(f'Cannot inspect {path}: {exc}') from exc
    if not stat.S_ISREG(mode):
        raise _corrupt(f'Experiment record is not a regular file: {path}')
    try:
        data = read_json(path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as exc:
        raise _corrupt(f'Cannot read {path}: {exc}') from exc
    if not isinstance(data, dict):
        raise _corrupt(f'Experiment record is not an object: {path}')
    return data


def get_experiment(home: pathlib.Path, name: str) -> dict:
    name = validate_name(name)
    _check_layout(home, name)
    record = _read_record(home, name)
    if record is None:
        raise ExprobotError('EXPERIMENT_NOT_FOUND', f'Experiment not found: {name}')
    return record


def list_experiments(home: pathlib.Path) -> list[dict]:
    root = home / 'experiments'
    base = os.path.realpath(home)
    _check_inside(base, root)
    _check_inside(base, home / '.registry.lock')
    if not _is_dir(root):
        return []
    try:
        entry_names = sorted(entry.name for entry in root.iterdir())
    except OSError as exc:
        raise _corrupt(f'Cannot list {root}: {exc}') from exc
    result = []
    for entry_name in entry_names:
        try:
            validate_name(entry_name)
        except ExprobotError:
            continue
        _check_layout(home, entry_name)
        record = _read_record(home, entry_name)
        if record is None:
            continue
        if record.get('name') != entry_name:
            raise _corrupt(
                f'Experiment record name {record.get("name")!r} does not match directory {entry_name!r}'
            )
        result.append(record)
    return result
