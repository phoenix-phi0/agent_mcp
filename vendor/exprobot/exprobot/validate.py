from __future__ import annotations

import math
import os
import pathlib
import posixpath
import re

from exprobot.errors import ExprobotError


def validate_name(name: object) -> str:
    if not isinstance(name, str) or re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,39}', name) is None:
        raise ExprobotError('INVALID_NAME', 'Invalid experiment name')
    return name


def parse_run_id(run_id: object) -> tuple[str, int]:
    if not isinstance(run_id, str):
        raise ExprobotError('INVALID_RUN_ID', 'Invalid run ID')
    match = re.fullmatch(r'([a-z0-9][a-z0-9_-]{0,39})-([0-9]{4,})', run_id)
    if match is None:
        raise ExprobotError('INVALID_RUN_ID', 'Invalid run ID')
    digits = match.group(2)
    seq = 0
    for start in range(0, len(digits), 9):
        part = digits[start:start + 9]
        seq = seq * (10 ** len(part)) + int(part)
    return match.group(1), seq


def format_run_id(name: str, seq: int) -> str:
    validate_name(name)
    if not isinstance(seq, int) or seq < 1:
        raise ExprobotError('INVALID_ARGUMENT', 'Invalid sequence number')
    seq = int(seq)
    parts = []
    while seq >= 1_000_000_000:
        seq, remainder = divmod(seq, 1_000_000_000)
        parts.append(f'{remainder:09d}')
    digits = str(seq) + ''.join(reversed(parts))
    return f'{name}-{digits.zfill(4)}'


def validate_command(command: object) -> list[str]:
    if not isinstance(command, list) or not command:
        raise ExprobotError('INVALID_COMMAND', 'Invalid command')
    for item in command:
        if not isinstance(item, str) or '\x00' in item:
            raise ExprobotError('INVALID_COMMAND', 'Invalid command')
    if not command[0]:
        raise ExprobotError('INVALID_COMMAND', 'Invalid command')
    return list(command)


def validate_timeout(timeout: object) -> float | None:
    if timeout is None:
        return None
    if (isinstance(timeout, bool) or not isinstance(timeout, (int, float))
            or not 0 < timeout <= 31536000 or not math.isfinite(timeout)):
        raise ExprobotError('INVALID_TIMEOUT', 'Invalid timeout')
    return float(timeout)


def validate_cwd(cwd: object) -> str:
    if not isinstance(cwd, (str, os.PathLike)):
        raise ExprobotError('INVALID_CWD', 'Invalid working directory')
    try:
        path = os.fspath(cwd)
        if isinstance(path, bytes):
            path = os.fsdecode(path)
        if not isinstance(path, str) or not path or '\x00' in path:
            raise ExprobotError('INVALID_CWD', 'Invalid working directory')
        os.fsencode(path)
        path = os.path.realpath(path)
        if not os.path.isdir(path):
            raise ExprobotError('INVALID_CWD', 'Invalid working directory')
        return path
    except (TypeError, ValueError, OSError, UnicodeError):
        raise ExprobotError('INVALID_CWD', 'Invalid working directory') from None


def validate_result_file(result_file: object) -> str:
    if (not isinstance(result_file, str) or not result_file or '\x00' in result_file
            or result_file.startswith('/')):
        raise ExprobotError('INVALID_RESULT_PATH', 'Invalid result file path')
    path = posixpath.normpath(result_file)
    if path == '.' or path.startswith('..') or '..' in path.split('/'):
        raise ExprobotError('INVALID_RESULT_PATH', 'Invalid result file path')
    return path


def resolve_within(
    base: str | pathlib.Path, rel: str, code: str = 'INVALID_RESULT_PATH',
) -> pathlib.Path:
    if not isinstance(rel, str) or '\x00' in rel:
        raise ExprobotError(code, 'Invalid relative path')
    try:
        path = os.path.join(base, rel)
        os.fsencode(path)
        real = os.path.realpath(path)
        base_real = os.path.realpath(base)
        common = os.path.commonpath([base_real, real])
    except (TypeError, ValueError, OSError):
        raise ExprobotError(code, 'Invalid relative path') from None
    if common != base_real:
        raise ExprobotError(code, 'Path is outside the base directory')
    return pathlib.Path(real)


def validate_int_range(value: object, field: str, minimum: int, maximum: int) -> int:
    if (isinstance(value, bool) or not isinstance(value, int)
            or not minimum <= value <= maximum):
        raise ExprobotError('INVALID_ARGUMENT', f'{field} must be an integer in range')
    return value


def validate_number_range(value: object, field: str, minimum: float, maximum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ExprobotError('INVALID_ARGUMENT', f'{field} must be a finite number in range')
    try:
        if not math.isfinite(value) or not minimum <= value <= maximum:
            raise ExprobotError('INVALID_ARGUMENT', f'{field} must be a finite number in range')
        return float(value)
    except OverflowError:
        raise ExprobotError('INVALID_ARGUMENT', f'{field} must be a finite number in range') from None
