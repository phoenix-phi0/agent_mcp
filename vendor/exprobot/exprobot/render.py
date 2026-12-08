from __future__ import annotations

import datetime
from decimal import Decimal
import json
import shlex


def render_json(obj: object) -> str:
    return json.dumps(obj, sort_keys=True, indent=2, ensure_ascii=False)


def format_number(value: int | float | None) -> str:
    if value is None:
        return '-'
    if isinstance(value, int):
        try:
            return str(value)
        except ValueError:
            # Result files can contain integers beyond Python's decimal digit limit.
            return format(Decimal(value), 'f')
    return '%.6g' % value


def render_registered(experiment: dict) -> str:
    timeout = experiment['timeout_seconds']
    return '\n'.join([
        f"experiment: {experiment['name']}",
        f"command: {shlex.join(experiment['command'])}",
        f"cwd: {experiment['cwd']}",
        f"result_file: {experiment['result_file']}",
        "timeout: " + ('-' if timeout is None else '%gs' % timeout),
    ])


def _iso(epoch: float) -> str:
    return datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc).strftime(
        '%Y-%m-%dT%H:%M:%SZ'
    )


def _table(headers: list[str], rows: list[list[str]]) -> list[str]:
    widths = [max(len(row[i]) for row in [headers, *rows]) for i in range(len(headers))]
    return ['  '.join(value.ljust(widths[i]) for i, value in enumerate(row)).rstrip()
            for row in [headers, *rows]]


def render_run(view: dict) -> str:
    finished_at = view['finished_at']
    duration = view['duration_seconds']
    lines = [
        f"run: {view['run_id']}",
        f"experiment: {view['experiment']}",
        f"status: {view['status']}",
        f"exit_code: {format_number(view['exit_code'])}",
        f"pid: {format_number(view['pid'])}",
        f"started_at: {_iso(view['started_at'])}",
        'finished_at: ' + ('-' if finished_at is None else _iso(finished_at)),
        'duration: ' + ('-' if duration is None else '%.3fs' % duration),
        f"log: {view['log_file']}",
    ]
    error = view.get('error')
    if error:
        lines.append(f'error: {error}')
    return '\n'.join(lines)


def render_results(res: dict) -> str:
    lines = [render_run(res['run']), '']
    metrics = res['metrics']
    if metrics is None:
        error = res['result_error']
        lines.append(f"metrics: unavailable ({error['code']}: {error['message']})")
    else:
        rows = [
            [group or '-', metric, format_number(value)]
            for group, values in sorted(metrics.items())
            for metric, value in sorted(values.items())
        ]
        lines.append('metrics:')
        lines.extend(_table(['group', 'metric', 'value'], rows))

    log_tail = res['log_tail']
    lines.extend(['', f'log tail ({len(log_tail)} lines):'])
    lines.extend(log_tail or ['(empty)'])
    return '\n'.join(lines)


def render_compare(cmp: dict) -> str:
    lines = [f"experiment: {cmp['experiment']}", f"old: {cmp['old_run']}",
             f"new: {cmp['new_run']}", '']
    rows = []
    for row in sorted(cmp['rows'], key=lambda row: (row['group'], row['metric'])):
        old, new = row['old'], row['new']
        delta = row['delta']
        delta_text = '-'
        if isinstance(delta, (int, float)):
            delta_text = format_number(delta) if delta != 0 else '0'
            if delta > 0:
                delta_text = '+' + delta_text

        percent = row['percent']
        note = row.get('note')
        if note is None:
            if old is None:
                note = 'only_new'
            elif new is None:
                note = 'only_old'
            else:
                note = ''

        rows.append([
            row['group'] or '-', row['metric'], format_number(old), format_number(new),
            delta_text, '-' if percent is None else '%+.2f%%' % percent, note,
        ])

    lines.extend(_table(['group', 'metric', 'old', 'new', 'delta', 'change', 'note'], rows))
    if not rows:
        lines.append('(no metrics)')
    summary = cmp['summary']
    lines.extend([
        '',
        f"summary: both={summary['both']} only_old={summary['only_old']} "
        f"only_new={summary['only_new']}",
    ])
    return '\n'.join(lines)


def render_overview(items: list[dict]) -> str:
    if not items:
        return 'no experiments'

    blocks = []
    for item in items:
        experiment = item['experiment']
        timeout = experiment['timeout_seconds']
        runs = item['runs']
        lines = [
            f"experiment: {experiment['name']}",
            f"  command: {shlex.join(experiment['command'])}",
            f"  cwd: {experiment['cwd']}",
            f"  result_file: {experiment['result_file']}",
            '  timeout: ' + ('-' if timeout is None else '%gs' % timeout),
            '  runs:' if runs else '  runs: (none)',
        ]
        for run in runs:
            duration = run['duration_seconds']
            duration_text = '-' if duration is None else '%.3fs' % duration
            lines.append(
                f"    {run['run_id']}  {run['status']}  exit={format_number(run['exit_code'])}"
                f"  started={_iso(run['started_at'])}  duration={duration_text}"
            )
        blocks.append('\n'.join(lines))
    return '\n\n'.join(blocks)
