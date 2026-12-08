from __future__ import annotations

import argparse
import sys

from exprobot import __version__
from exprobot import render
from exprobot.api import ExpRobot
from exprobot.errors import ExprobotError


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="exprobot")
    parser.add_argument("--version", action="version",
                        version=f"exprobot {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="<command>")
    sub.required = True

    def add(name: str, help_text: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--json", action="store_true", dest="json",
                       help="输出 JSON")
        return p

    p = add("register", "登记实验：register NAME [选项] -- CMD [ARG ...]")
    p.add_argument("name")
    p.add_argument("--cwd", default=".")
    p.add_argument("--result", default="result.json")
    p.add_argument("--timeout", type=float, default=None)

    p = add("start", "启动实验")
    p.add_argument("name")

    p = add("status", "查看运行状态")
    p.add_argument("run_id")

    p = add("wait", "等待运行结束（最多 --timeout 秒）")
    p.add_argument("run_id")
    p.add_argument("--timeout", type=float, default=30)

    p = add("cancel", "取消运行")
    p.add_argument("run_id")

    p = add("results", "查看运行结果")
    p.add_argument("run_id")
    p.add_argument("--tail", type=int, default=20)

    p = add("compare", "对比两次运行")
    p.add_argument("run_id")
    p.add_argument("--against", default=None)

    p = add("list", "实验总览")
    p.add_argument("--recent", type=int, default=5)

    return parser


def _dispatch(args: argparse.Namespace, command: list[str]):
    """调用 ExpRobot，返回 (数据, 文本渲染函数)。"""
    robot = ExpRobot()
    cmd = args.command
    if cmd == "register":
        data = robot.register(args.name, command, cwd=args.cwd,
                              result_file=args.result,
                              timeout_seconds=args.timeout)
        return data, render.render_registered
    if cmd == "start":
        return robot.start(args.name), render.render_run
    if cmd == "status":
        return robot.status(args.run_id), render.render_run
    if cmd == "wait":
        return robot.wait(args.run_id, timeout=args.timeout), render.render_run
    if cmd == "cancel":
        return robot.cancel(args.run_id), render.render_run
    if cmd == "results":
        return robot.results(args.run_id, tail=args.tail), render.render_results
    if cmd == "compare":
        return (robot.compare(args.run_id, against=args.against),
                render.render_compare)
    return robot.list(recent=args.recent), render.render_overview


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    argv = list(argv)
    if "--" in argv:
        idx = argv.index("--")
        before, after = argv[:idx], argv[idx + 1:]
        has_sep = True
    else:
        before, after, has_sep = argv, [], False

    parser = build_parser()
    try:
        args = parser.parse_args(before)
        if args.command == "register":
            if not after:
                parser.error("register 需要在 '--' 之后给出命令")
        elif has_sep and after:
            parser.error("'--' 之后的参数只能用于 register")
    except SystemExit as exc:
        code = exc.code
        if code is None:
            return 0
        return code if isinstance(code, int) else 2

    try:
        data, renderer = _dispatch(args, after)
    except ExprobotError as exc:
        if args.json:
            sys.stdout.write(render.render_json(
                {"error": {"code": exc.code, "message": exc.message}}) + "\n")
        else:
            sys.stderr.write(f"error: {exc.code}: {exc.message}\n")
        return 1

    text = render.render_json(data) if args.json else renderer(data)
    sys.stdout.write(text + "\n")
    return 0
