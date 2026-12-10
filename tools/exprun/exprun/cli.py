"""exprun CLI 入口、子命令分发、参数校验与超长 JSON 裁剪。"""

from __future__ import annotations

import argparse
import copy
import importlib
import json
import pathlib
import re
import sys
import tempfile
from typing import Any

from exprun import config
from exprun.errors import ExprunError
from exprun.result import make_result

COMMAND_MODULES: list[str] = [
    "exprun.manifest",
    "exprun.preflight",
    "exprun.prereg",
    "exprun.ledger",
    "exprun.spend",
    "exprun.monitor",
    "exprun.fetch",
    "exprun.stop",
]

_JOB_RE = re.compile(r"[a-z0-9][a-z0-9_-]{2,63}")
_MAX_LINE_CHARS = 8000


class _ArgParseError(Exception):
    """内部异常：将 argparse 报错转为 USAGE 结果行。"""


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        raise _ArgParseError(message)


def _build_parser() -> _ArgumentParser:
    parser = _ArgumentParser(prog="exprun.py")
    parser.add_argument(
        "--state-dir",
        default=None,
        help="状态目录路径（默认使用配置常量）",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    for mod_name in COMMAND_MODULES:
        mod = importlib.import_module(mod_name)
        mod.add_parser(subparsers)
    return parser


def _check_encodable(value: Any, field: str) -> None:
    if isinstance(value, str):
        try:
            value.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ExprunError("INPUT_INVALID", {"field": field}) from exc
    elif isinstance(value, (list, tuple)):
        for item in value:
            _check_encodable(item, field)
    elif isinstance(value, dict):
        for k, v in value.items():
            _check_encodable(k, field)
            _check_encodable(v, field)


def _validate_args_encodable(args: argparse.Namespace) -> None:
    for field, value in vars(args).items():
        if field == "handler":
            continue
        _check_encodable(value, field)


def _resolve_state_dir(raw: str | pathlib.Path | None) -> pathlib.Path:
    path = config.DEFAULT_STATE_DIR if raw is None else pathlib.Path(raw)
    if path.exists():
        if not path.is_dir():
            raise ExprunError(
                "STATE_DIR_INVALID",
                {"state_dir": str(path), "reason": "not_a_directory"},
            )
    else:
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ExprunError(
                "STATE_DIR_INVALID",
                {"state_dir": str(path), "reason": "cannot_create"},
            ) from exc

    try:
        with tempfile.NamedTemporaryFile(dir=path, prefix=".probe_", delete=True):
            pass
    except OSError as exc:
        raise ExprunError(
            "STATE_DIR_INVALID",
            {"state_dir": str(path), "reason": "not_writable"},
        ) from exc

    return path.resolve()


def _validate_job_arg(args: argparse.Namespace) -> None:
    job = getattr(args, "job", None)
    if job is not None:
        if not isinstance(job, str) or _JOB_RE.fullmatch(job) is None:
            raise ExprunError("INPUT_INVALID", {"field": "job"})


def _collect_candidate_lists(detail: dict[str, Any]) -> list[tuple[tuple[str, ...], list[Any]]]:
    candidates: list[tuple[tuple[str, ...], list[Any]]] = []
    for k, v in detail.items():
        if isinstance(v, list):
            candidates.append(((k,), v))
        elif isinstance(v, dict):
            for k2, v2 in v.items():
                if isinstance(v2, list):
                    candidates.append(((k, k2), v2))
    return candidates


def _truncate_result(
    result: dict[str, Any], *, command: str | None = None
) -> tuple[dict[str, Any], str]:
    line = json.dumps(result, ensure_ascii=True)
    if len(line) <= _MAX_LINE_CHARS:
        return result, line

    out = copy.deepcopy(result)
    detail = out.get("detail")
    if not isinstance(detail, dict):
        detail = {}
        out["detail"] = detail
    detail["truncated"] = True

    candidates = _collect_candidate_lists(detail)
    while True:
        line = json.dumps(out, ensure_ascii=True)
        if len(line) <= _MAX_LINE_CHARS:
            return out, line
        non_empty = [(path, lst) for path, lst in candidates if len(lst) > 0]
        if not non_empty:
            out["detail"] = {"truncated": True}
            line = json.dumps(out, ensure_ascii=True)
            return out, line
        path, longest = min(non_empty, key=lambda item: (-len(item[1]), item[0]))
        if command == "ledger" and path == ("entries",):
            # ledger 保留最近条目，超长时从最旧端（头部）移除
            longest.pop(0)
        else:
            longest.pop()


# tools/cmd.py 按命令表渲染（_prepare）时：没传的可选参数填 ''，bool 参数填 true / false；
# exprun 的 argparse 写法是「可选参数不出现」「--allow-holdout 是开关」。进程入口 exprun.py 先用下面的函数还原再解析，
# 否则 manifest build 带 `--allow-holdout false`、preflight 同时带 `--lock X --env-spec ''`、
# ledger 带 `--job ''` 都会解析失败。进程内的 run() 不做这层还原。
_CMD_TABLE_BOOL_FLAGS = frozenset({"--allow-holdout"})


def from_cmd_table_argv(argv: list[str]) -> list[str]:
    """把 tools/cmd.py 渲染出的参数还原成 exprun 的命令行写法。

    - ``--allow-holdout true`` → ``--allow-holdout``；``--allow-holdout false`` → 去掉；
    - ``--某选项 ''``（cmd.py 对没传的可选参数的填充）→ 去掉这一对；
    - 其余原样保留。
    """
    out: list[str] = []
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok.startswith("--") and i + 1 < len(argv):
            value = argv[i + 1]
            if tok in _CMD_TABLE_BOOL_FLAGS and value in ("true", "false"):
                if value == "true":
                    out.append(tok)
                i += 2
                continue
            if value == "":
                i += 2
                continue
        out.append(tok)
        i += 1
    return out


def run(argv: list[str]) -> tuple[int, dict]:
    """进程内执行一条子命令，返回 (退出码, 结果 dict) 并打印单行 JSON 到 stdout。"""
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        if exc.code in (0, None):
            return 0, {}
        result = make_result("USAGE", {"message": "argument parse error"})
        final_result, line = _truncate_result(result)
        sys.stdout.write(line + "\n")
        sys.stdout.flush()
        return 1, final_result
    except _ArgParseError as exc:
        result = make_result("USAGE", {"message": str(exc)})
        final_result, line = _truncate_result(result)
        sys.stdout.write(line + "\n")
        sys.stdout.flush()
        return 1, final_result

    handler = getattr(args, "handler", None)
    if handler is None:
        result = make_result("USAGE", {"message": "missing command handler"})
        final_result, line = _truncate_result(result, command=getattr(args, "command", None))
        sys.stdout.write(line + "\n")
        sys.stdout.flush()
        return 1, final_result

    try:
        _validate_args_encodable(args)
        args.state_dir = _resolve_state_dir(args.state_dir)
        _validate_job_arg(args)
        result = handler(args)
    except ExprunError as exc:
        result = make_result(
            exc.code,
            detail=exc.detail,
            retryable=exc.retryable,
            action=exc.action,
        )
    except Exception as exc:
        result = make_result("INTERNAL", detail={"type": type(exc).__name__})

    final_result, line = _truncate_result(result, command=getattr(args, "command", None))
    sys.stdout.write(line + "\n")
    sys.stdout.flush()
    exit_code = 0 if final_result["ok"] else 1
    return exit_code, final_result


def main(argv: list[str] | None = None) -> int:
    """命令行主入口，返回退出码。"""
    return run(sys.argv[1:] if argv is None else argv)[0]
