from __future__ import annotations

import json
import math
import os
from pathlib import Path

from exprobot.errors import ExprobotError
from exprobot.runstate import get_run, list_run_ids, read_record, run_paths
from exprobot.validate import parse_run_id, resolve_within, validate_int_range


_LOG_BLOCK_SIZE = 8192


def _reject_constant(name: str) -> None:
    raise ValueError(f'Non-finite JSON constant: {name}')


def _parse_int(text: str) -> int:
    try:
        return int(text)
    except ValueError:
        # Handle valid JSON integers beyond Python's decimal conversion limit.
        digits = text.removeprefix('-')
        value = 0
        for start in range(0, len(digits), 9):
            part = digits[start:start + 9]
            value = value * (10 ** len(part)) + int(part)
        return -value if text.startswith('-') else value


def _metric_value(name: str, value: object) -> int | float:
    if not name:
        raise ExprobotError('RESULT_INVALID', 'Metric name is empty')
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ExprobotError('RESULT_INVALID', f'Metric {name!r} must be a number')
    if isinstance(value, float) and not math.isfinite(value):
        raise ExprobotError('RESULT_INVALID', f'Metric {name!r} must be finite')
    return value


def read_metrics(home: Path, run_id: str) -> dict[str, dict[str, int | float]]:
    record = read_record(home, run_id)
    snapshot = run_paths(home, run_id).dir / 'result.json'
    if os.path.isfile(snapshot):
        path = snapshot
    else:
        path = resolve_within(record.get('cwd'), record.get('result_file'))
    missing = f'Result file is missing or is not a regular file: {path}'
    if not os.path.isfile(path):
        raise ExprobotError('RESULT_MISSING', missing)

    try:
        data = json.loads(
            path.read_bytes().decode('utf-8'),
            parse_constant=_reject_constant,
            parse_int=_parse_int,
        )
    except (FileNotFoundError, IsADirectoryError, NotADirectoryError) as exc:
        raise ExprobotError('RESULT_MISSING', missing) from exc
    except (ValueError, RecursionError, OSError) as exc:
        raise ExprobotError('RESULT_INVALID', f'Cannot read result file {path}: {exc}') from exc

    if not isinstance(data, dict):
        raise ExprobotError('RESULT_INVALID', 'Result JSON must be an object')

    metrics: dict[str, dict[str, int | float]] = {}
    for name, value in data.items():
        if not name:
            raise ExprobotError('RESULT_INVALID', 'Top-level result key is empty')
        if isinstance(value, dict):
            metrics[name] = {key: _metric_value(key, item) for key, item in value.items()}
        else:
            metrics.setdefault('', {})[name] = _metric_value(name, value)
    return metrics


def tail_log(home: Path, run_id: str, lines: int = 20) -> list[str]:
    read_record(home, run_id)
    lines = validate_int_range(lines, 'lines', 0, 10000)
    if lines == 0:
        return []

    log_path = run_paths(home, run_id).log
    path = resolve_within(home, str(log_path.absolute()), code='STORE_CORRUPT')
    if not os.path.isfile(path):
        return []

    blocks = []
    newline_count = 0
    try:
        with path.open('rb') as log:
            position = log.seek(0, os.SEEK_END)
            while position > 0 and newline_count <= lines:
                size = min(position, _LOG_BLOCK_SIZE)
                position -= size
                log.seek(position)
                block = log.read(size)
                blocks.append(block)
                newline_count += block.count(b'\n')
    except (FileNotFoundError, IsADirectoryError, NotADirectoryError):
        return []
    except OSError as exc:
        raise ExprobotError('STORE_CORRUPT', f'Cannot read log file {path}: {exc}') from exc

    data = b''.join(reversed(blocks)).decode('utf-8', errors='replace')
    parts = data.split('\n')
    last = parts.pop()
    # Only CR immediately preceding a newline is part of the line ending.
    result = [line.removesuffix('\r') for line in parts]
    if last:
        result.append(last)
    return result[-lines:]


def get_results(home: Path, run_id: str, tail: int = 20) -> dict:
    run = get_run(home, run_id)
    log_tail = tail_log(home, run_id, tail)
    result_error = None
    try:
        metrics = read_metrics(home, run_id)
    except ExprobotError as exc:
        if exc.code not in ('INVALID_RESULT_PATH', 'RESULT_MISSING', 'RESULT_INVALID'):
            raise
        metrics = None
        result_error = {'code': exc.code, 'message': exc.message}
    return {'run': run, 'metrics': metrics, 'result_error': result_error, 'log_tail': log_tail}


_RESULT_ERROR_CODES = ('INVALID_RESULT_PATH', 'RESULT_MISSING', 'RESULT_INVALID')


def _read_run_metrics(home: Path, run_id: str) -> dict[str, dict[str, int | float]]:
    try:
        return read_metrics(home, run_id)
    except ExprobotError as exc:
        if exc.code not in _RESULT_ERROR_CODES:
            raise
        raise ExprobotError(exc.code, f'run {run_id}: {exc.message}') from exc


def _find_baseline(home: Path, experiment: str, sequence: int, run_id: str) -> str:
    for candidate in reversed(list_run_ids(home, experiment)):
        if parse_run_id(candidate)[1] >= sequence:
            continue
        if get_run(home, candidate).get('status') == 'ok':
            return candidate
    raise ExprobotError('NO_BASELINE', f'No earlier successful run to compare with run {run_id}')


def _compare_row(group: str, metric: str, old: dict, new: dict) -> dict:
    row = {'group': group, 'metric': metric, 'old': None, 'new': None,
           'delta': None, 'percent': None, 'note': ''}
    in_old = metric in old
    in_new = metric in new
    if in_old:
        row['old'] = old[metric]
    if in_new:
        row['new'] = new[metric]
    if in_old and in_new:
        delta = new[metric] - old[metric]
        row['delta'] = delta
        if old[metric] != 0:
            try:
                percent = round(delta / abs(old[metric]) * 100, 4)
            except OverflowError:
                percent = None
            # Beyond float range the percentage is not representable (and inf is not JSON).
            if percent is not None and math.isfinite(percent):
                row['percent'] = percent
        elif new[metric] == 0:
            row['percent'] = 0.0
    else:
        row['note'] = 'only_old' if in_old else 'only_new'
    return row


def compare_runs(home: Path, run_id: str, against: str | None = None) -> dict:
    experiment, sequence = parse_run_id(run_id)
    read_record(home, run_id)
    if against is not None:
        against_experiment, _ = parse_run_id(against)
        read_record(home, against)
        if against_experiment != experiment:
            raise ExprobotError(
                'EXPERIMENT_MISMATCH',
                f'Run {against} belongs to experiment {against_experiment!r}, '
                f'not {experiment!r}')
        if against == run_id:
            raise ExprobotError('INVALID_ARGUMENT', f'against must differ from run_id: {run_id}')
        old_run = against
    else:
        old_run = _find_baseline(home, experiment, sequence, run_id)

    new_metrics = _read_run_metrics(home, run_id)
    old_metrics = _read_run_metrics(home, old_run)

    keys = {(g, m) for g, values in new_metrics.items() for m in values}
    keys |= {(g, m) for g, values in old_metrics.items() for m in values}
    rows = [_compare_row(g, m, old_metrics.get(g, {}), new_metrics.get(g, {}))
            for g, m in sorted(keys)]
    summary = {
        'both': sum(1 for r in rows if not r['note']),
        'only_old': sum(1 for r in rows if r['note'] == 'only_old'),
        'only_new': sum(1 for r in rows if r['note'] == 'only_new'),
    }
    return {'experiment': experiment, 'new_run': run_id, 'old_run': old_run,
            'rows': rows, 'summary': summary}
