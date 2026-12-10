"""运行后监控命令：status 与 watch（纯只读）。"""

from __future__ import annotations

import argparse
import math
import pathlib
import re
import time
from collections.abc import Callable

from exprun import cost, ledger, state
from exprun.errors import ExprunError
from exprun.platforms import get_platform
from exprun.result import make_result

_JOB_RE = re.compile(r"[a-z0-9][a-z0-9_-]{2,63}")


def _validate_job_name(job: str) -> None:
    if not isinstance(job, str):
        raise ExprunError("INPUT_INVALID", {"field": "job"})
    try:
        job.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ExprunError("INPUT_INVALID", {"field": "job"}) from exc
    if _JOB_RE.fullmatch(job) is None:
        raise ExprunError("INPUT_INVALID", {"field": "job"})


def _status_action(job_state: str, fetched: bool) -> str:
    if job_state == "CONFIRMED":
        return "submit"
    if job_state in ("SUBMITTING", "SUBMIT_FAILED"):
        return "retry"
    if job_state == "RUNNING":
        return "watch"
    if job_state == "DONE":
        return "stop" if fetched else "fetch"
    if job_state == "FAILED":
        return "stop"
    if job_state in ("NEW", "STOPPED"):
        return "none"
    return "ask_human"


def status_job(state_dir: pathlib.Path, job: str) -> dict:
    """持 job 锁查询任务状态；RUNNING 时轮询一次平台并在终态时落盘。"""
    _validate_job_name(job)
    state_path = pathlib.Path(state_dir)
    with state.job_lock(state_path, job):
        record = state.load_job(state_path, job)
        job_state = str(record.get("state", ""))
        phase: str | None = None
        instance_alive: bool | None = None

        cost_snapshot: dict | None = None
        if job_state == "RUNNING":
            platform_name = str(record.get("platform") or "")
            remote_id = str(record.get("remote_id") or "")
            plat = get_platform(platform_name, state_path)
            poll_res = plat.poll(remote_id)
            phase = poll_res.get("phase")
            instance_alive = poll_res.get("instance_alive")
            elapsed = cost.elapsed_seconds(record, poll_res)
            if phase in ("DONE", "FAILED"):
                # 终态：本次实际花费（时长 × 单价，不超过本次预留）记进账本，重试时按它算剩余。
                _finish_attempt_cost(state_path, job, record, elapsed)
                updated = dict(record)
                updated["state"] = phase
                state.save_job(state_path, job, updated)
                job_state = phase
            else:
                # 运行中的费用硬闸：估算花费达到本次允许额度时报 COST_LIMIT_EXCEEDED（action=stop），
                # 由流程调 exprun_stop；status 本身不停机。
                cost_snapshot = cost.check_running(dict(record, job=job), elapsed)

        fetched = bool(record.get("fetched", False))
        detail = {
            "job": job,
            "state": job_state,
            "phase": phase,
            "instance_alive": instance_alive,
            "attempt": record.get("attempt", 0),
            "remote_id": record.get("remote_id"),
            "fetched": fetched,
            "self_stop": record.get("self_stop"),
        }
        if cost_snapshot is not None:
            detail["cost"] = cost_snapshot
        return make_result("OK", detail=detail, action=_status_action(job_state, fetched))


def _finish_attempt_cost(
    state_path: pathlib.Path,
    job: str,
    record: dict,
    elapsed: float | None,
) -> None:
    """把本次尝试的实际花费落进账本（旧记录没有费用信息或没有活动条目时跳过）。"""
    # 传实测值；finish_attempt 按预留封顶记 actual_cny，另记 measured_cny / overrun。
    actual = cost.measured_cny(record, elapsed)
    if actual is None:
        return
    entry = ledger.active_entry(state_path, job)
    if entry is None:
        return
    attempt = record.get("attempt")
    if isinstance(attempt, bool) or not isinstance(attempt, int):
        return
    ledger.finish_attempt(state_path, entry["entry_id"], attempt, actual, elapsed)


def watch_job(
    state_dir: pathlib.Path,
    job: str,
    max_seconds: float = 150.0,
    interval: float = 10.0,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> dict:
    """纯只读等待任务到达终态或超时；不加锁、不写 state-dir。"""
    _validate_job_name(job)
    state_path = pathlib.Path(state_dir)
    record = state.load_job(state_path, job)
    job_state = str(record.get("state", ""))

    if job_state != "RUNNING":
        return make_result(
            "OK",
            detail={
                "job": job,
                "state": job_state,
                "phase": None,
                "instance_alive": None,
                "waited_seconds": 0,
                "timed_out": False,
            },
            action="status",
        )

    platform_name = str(record.get("platform") or "")
    remote_id = str(record.get("remote_id") or "")
    plat = get_platform(platform_name, state_path)

    start = clock()
    deadline = start + float(max_seconds)
    waited: float = 0.0

    poll_res = plat.poll(remote_id)
    phase = poll_res.get("phase")
    instance_alive = poll_res.get("instance_alive")

    while True:
        if phase in ("DONE", "FAILED") or instance_alive is False:
            return make_result(
                "OK",
                detail={
                    "job": job,
                    "state": job_state,
                    "phase": phase,
                    "instance_alive": instance_alive,
                    "waited_seconds": waited,
                    "timed_out": False,
                },
                action="status",
            )

        # 运行中的费用硬闸（只读判断，不写 state-dir、不停机）。
        cost.check_running(dict(record, job=job), cost.elapsed_seconds(record, poll_res))

        remaining = deadline - clock()
        if remaining <= 0:
            return make_result(
                "OK",
                detail={
                    "job": job,
                    "state": job_state,
                    "phase": phase,
                    "instance_alive": instance_alive,
                    "waited_seconds": waited,
                    "timed_out": True,
                },
                action="watch",
            )

        wait_for = min(float(interval), remaining)
        sleep(wait_for)
        waited = min(float(max_seconds), waited + wait_for)

        poll_res = plat.poll(remote_id)
        phase = poll_res.get("phase")
        instance_alive = poll_res.get("instance_alive")


def status_handler(args: argparse.Namespace) -> dict:
    """status 子命令处理器。"""
    return status_job(args.state_dir, args.job)


def watch_handler(args: argparse.Namespace) -> dict:
    """watch 子命令处理器。"""
    max_seconds = float(args.max_seconds)
    interval = float(args.interval)
    if not math.isfinite(max_seconds) or max_seconds < 1 or max_seconds > 150:
        raise ExprunError("USAGE", detail={"field": "max_seconds", "value": args.max_seconds})
    if not math.isfinite(interval) or interval < 1 or interval > 60:
        raise ExprunError("USAGE", detail={"field": "interval", "value": args.interval})
    return watch_job(
        args.state_dir,
        args.job,
        max_seconds=max_seconds,
        interval=interval,
    )


def add_parser(subparsers: argparse._SubParsersAction) -> None:
    """向 cli 注册 status 与 watch 子命令。"""
    p_status = subparsers.add_parser("status", help="查询任务状态并在 RUNNING 时轮询一次平台")
    p_status.add_argument("--job", required=True, help="任务 ID")
    p_status.set_defaults(handler=status_handler)

    p_watch = subparsers.add_parser("watch", help="纯只读地等待任务到达终态或超时")
    p_watch.add_argument("--job", required=True, help="任务 ID")
    p_watch.add_argument(
        "--max-seconds",
        type=float,
        default=150.0,
        help="最大等待秒数（1..150，默认 150）",
    )
    p_watch.add_argument(
        "--interval",
        type=float,
        default=10.0,
        help="轮询间隔秒数（1..60，默认 10）",
    )
    p_watch.set_defaults(handler=watch_handler)
