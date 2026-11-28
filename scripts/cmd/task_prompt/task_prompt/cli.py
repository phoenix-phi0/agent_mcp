from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, Optional, Sequence, Tuple

from task_prompt import config, models, pipeline
from task_prompt.models import ToolError


class _Parser(argparse.ArgumentParser):
    """不写 stderr、不退出进程：错误一律抛 ToolError('ARGS_INVALID')。"""

    def error(self, message: str):  # type: ignore[override]
        raise ToolError("ARGS_INVALID", "参数不合法：" + message)

    def exit(self, status: int = 0, message: Optional[str] = None):  # type: ignore[override]
        raise ToolError("ARGS_INVALID", "参数不合法")


def _build_parser() -> argparse.ArgumentParser:
    p = _Parser(prog="task_prompt", add_help=False, allow_abbrev=False)
    p.add_argument("--root", default=None)
    p.add_argument("--files", default=None)
    p.add_argument("--change-text", dest="change_text", default=None)
    p.add_argument("--change-path", dest="change_path", default=None)
    p.add_argument("--mode", default="first")
    p.add_argument("--max-asserts", dest="max_asserts",
                   default=str(config.DEFAULT_MAX_ASSERTS))
    p.add_argument("--max-chars", dest="max_chars",
                   default=str(config.DEFAULT_MAX_CHARS))
    p.add_argument("--lessons", default="off")
    p.add_argument("--lessons-dir", dest="lessons_dir", default=None)
    return p


def _parse_int(name: str, value: str, minimum: int) -> int:
    if re.fullmatch(r"[0-9]+", value) is None:
        raise ToolError("ARGS_INVALID", name + " 必须是整数")
    n = int(value)
    if n < minimum:
        raise ToolError("ARGS_INVALID", name + " 不能小于 " + str(minimum))
    return n


def error_result(code: str, message: str) -> Dict[str, Any]:
    return {
        "ok": False,
        "ready": False,
        "prompt": "",
        "facts_count": 0,
        "missing": [],
        "lint": [],
        "drift": [],
        "cut": {},
        "error": {"code": code, "message": message},
    }


def _serialize(result: Dict[str, Any]) -> str:
    return models.json_safe_line(json.dumps(result, ensure_ascii=False))


def dump_result(result: Dict[str, Any]) -> Tuple[str, int]:
    line = _serialize(result)
    if len(line) + 1 > config.MAX_LAST_LINE_CHARS:
        result = error_result(
            "OUTPUT_TOO_LARGE",
            "输出行长度 %d（含换行）超过上限 %d"
            % (len(line) + 1, config.MAX_LAST_LINE_CHARS),
        )
        line = _serialize(result)
    return line, (0 if result.get("ok") is True else 1)


def _load_files(raw: str) -> list:
    try:
        files = json.loads(raw)
    except (ValueError, RecursionError):
        raise ToolError("ARGS_INVALID", "--files 不是合法的 JSON")
    if not isinstance(files, list):
        raise ToolError("ARGS_INVALID", "--files 必须是 JSON 列表")
    for item in files:
        if not isinstance(item, str):
            raise ToolError("ARGS_INVALID", "--files 的每一项必须是字符串")
    return files


def _read_change_path(path: str) -> str:
    try:
        with open(path, "rb") as fh:
            data = fh.read()
        return data.decode("utf-8")
    except (OSError, ValueError):
        raise ToolError("CHANGE_PATH_UNREADABLE", "--change-path 读不出或不是 UTF-8")


def _run(argv: Sequence[str]) -> Dict[str, Any]:
    ns = _build_parser().parse_args(list(argv))
    # ① 参数格式
    if ns.root is None:
        raise ToolError("ARGS_INVALID", "缺少 --root")
    if ns.files is None:
        raise ToolError("ARGS_INVALID", "缺少 --files")
    if ns.change_text is not None and ns.change_path is not None:
        raise ToolError("ARGS_INVALID", "--change-text 与 --change-path 只能给一个")
    if ns.change_text is None and ns.change_path is None:
        raise ToolError("ARGS_INVALID", "需要 --change-text 或 --change-path")
    max_asserts = _parse_int("--max-asserts", ns.max_asserts, 0)
    max_chars = _parse_int("--max-chars", ns.max_chars, 1)
    if ns.mode not in config.SUPPORTED_MODES:
        raise ToolError("ARGS_INVALID", "--mode 只能是 " + "/".join(config.SUPPORTED_MODES))
    if ns.lessons not in ("off", "active", "all"):
        raise ToolError("ARGS_INVALID", "--lessons 只能是 off/active/all")
    # ② rework
    if ns.mode == "rework":
        raise ToolError("NOT_IMPLEMENTED", "rework 模式未实现，请改用 first")
    # ③ root
    if ns.root == "" or not Path(ns.root).is_dir():
        raise ToolError("ROOT_INVALID", "--root 不是目录")
    # ④ 需求
    if ns.change_path is not None:
        change_text = _read_change_path(ns.change_path)
    else:
        change_text = ns.change_text
    # ⑤ files 形态
    files = _load_files(ns.files)
    # ⑥ 流程
    return pipeline.run(Path(ns.root), files, change_text, max_asserts, max_chars,
                        lessons=ns.lessons, lessons_dir=ns.lessons_dir)


def main(argv: Optional[Sequence[str]] = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    try:
        result = _run(argv)
    except ToolError as e:
        result = error_result(e.code, e.message)
    except Exception as e:  # noqa: BLE001
        result = error_result("INTERNAL_ERROR", type(e).__name__)
    try:
        line, code = dump_result(result)
    except Exception as e:  # noqa: BLE001
        line, code = dump_result(error_result("INTERNAL_ERROR", type(e).__name__))
    sys.stdout.buffer.write(line.encode("utf-8") + b"\n")
    sys.stdout.buffer.flush()
    return code
