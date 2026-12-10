"""幂等停机命令 stop：覆盖全部 8 种状态、账本落定/释放、孤立预留清理与提交阶段认领 remote_id。"""

from __future__ import annotations

import argparse
import pathlib
import re

from exprun import cost, ledger, state
from exprun.errors import ExprunError
from exprun.platforms import get_platform
from exprun.platforms.base import Platform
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


def _stop_detail(
    job: str,
    job_state: str,
    *,
    already: bool = False,
    noop: bool = False,
    instance_stopped: bool = False,
    settled_cny: float | int | None = None,
    cost_known: bool | None = None,
    fetched: bool = False,
) -> dict:
    return {
        "job": job,
        "state": job_state,
        "already": already,
        "noop": noop,
        "instance_stopped": instance_stopped,
        "settled_cny": settled_cny,
        "cost_known": cost_known,
        "fetched": fetched,
    }


def _settle_entry(
    state_dir: pathlib.Path,
    entry: dict | None,
    cost_cny: float | int | None,
    record: dict | None = None,
    stop_res: dict | None = None,
) -> tuple[float | int | None, bool | None]:
    if entry is None:
        return None, None
    entry_id = entry["entry_id"]
    if record is not None:
        # 费用兜底：停机时把本次尝试的实际花费（时长 × 单价，不超过预留）记进账本；
        # 终态时 status 已记过的保持原值（finish_attempt 幂等）。
        attempt = record.get("attempt")
        # 时长取本机自提交起的时长与平台 stop 报告的时长（若有）中的较大值。
        elapsed = cost.elapsed_seconds(record, stop_res)
        actual = cost.measured_cny(record, elapsed)
        if actual is not None and isinstance(attempt, int) and not isinstance(attempt, bool):
            ledger.finish_attempt(state_dir, entry_id, attempt, actual, elapsed)
    if entry.get("state") == "RESERVED":
        ledger.transition(state_dir, entry_id, "COMMITTED")
    settled = ledger.transition(state_dir, entry_id, "SETTLED", actual_cny=cost_cny)
    return settled.get("settled_cny"), settled.get("cost_known")


def _stop_platform_instance(plat: Platform, remote_id: str) -> dict:
    try:
        return plat.stop(remote_id)
    except ExprunError as exc:
        if exc.code == "PLATFORM_ERROR":
            raise ExprunError(
                "PLATFORM_ERROR",
                detail=exc.detail,
                retryable=True,
                action="stop",
            ) from exc
        raise


def stop_job(state_dir: pathlib.Path, job: str) -> dict:
    """持 job 锁幂等停机并落定或释放账本条目。"""
    _validate_job_name(job)
    state_path = pathlib.Path(state_dir)

    with state.job_lock(state_path, job):
        record = state.load_job(state_path, job)
        entry = ledger.active_entry(state_path, job)
        job_state = str(record.get("state", ""))
        fetched = bool(record.get("fetched", False))

        if job_state in ("NEW", "STOPPED"):
            if entry is not None:
                entry_state = entry.get("state")
                if entry_state == "COMMITTED":
                    raise ExprunError(
                        "JOB_STATE_CONFLICT",
                        detail={
                            "job": job,
                            "state": job_state,
                            "entry_id": entry["entry_id"],
                            "entry_state": "COMMITTED",
                        },
                        action="ask_human",
                    )
                if entry_state == "RESERVED":
                    ledger.transition(state_path, entry["entry_id"], "RELEASED")
                    return make_result(
                        "OK",
                        detail=_stop_detail(
                            job,
                            job_state,
                            already=False,
                            noop=False,
                            fetched=fetched,
                        ),
                    )
            return make_result(
                "OK",
                detail=_stop_detail(
                    job,
                    job_state,
                    already=(job_state == "STOPPED"),
                    noop=(job_state == "NEW"),
                    fetched=fetched,
                ),
            )

        if job_state == "CONFIRMED":
            if entry is not None:
                ledger.transition(state_path, entry["entry_id"], "RELEASED")
            updated = dict(record)
            updated["state"] = "STOPPED"
            state.save_job(state_path, job, updated)
            return make_result(
                "OK",
                detail=_stop_detail(job, "STOPPED", fetched=fetched),
            )

        if job_state in ("SUBMITTING", "SUBMIT_FAILED"):
            platform_name = record.get("platform")
            if not isinstance(platform_name, str) or not platform_name:
                raise ExprunError(
                    "JOB_STATE_CONFLICT",
                    detail={"job": job, "state": job_state, "reason": "missing_platform"},
                    action="ask_human",
                )
            attempt = int(record.get("attempt", 0))
            plat: Platform | None = None
            rid: str | None = None
            try:
                plat = get_platform(platform_name, state_path)
                rid = plat.find(job, attempt)
            except ExprunError as exc:
                if exc.code == "PLATFORM_UNSUPPORTED":
                    rid = None
                elif exc.code == "PLATFORM_ERROR":
                    raise ExprunError(
                        "PLATFORM_ERROR",
                        detail=exc.detail,
                        retryable=True,
                        action="stop",
                    ) from exc
                else:
                    raise

            if rid is not None:
                assert plat is not None
                res = _stop_platform_instance(plat, rid)
                settled_cny, cost_known = _settle_entry(
                    state_path, entry, res.get("cost_cny"), record, res
                )
                updated = dict(record)
                updated["remote_id"] = rid
                updated["state"] = "STOPPED"
                state.save_job(state_path, job, updated)
                return make_result(
                    "OK",
                    detail=_stop_detail(
                        job,
                        "STOPPED",
                        instance_stopped=True,
                        settled_cny=settled_cny,
                        cost_known=cost_known,
                        fetched=fetched,
                    ),
                )

            if entry is not None:
                entry_state = entry.get("state")
                if entry_state == "COMMITTED":
                    raise ExprunError(
                        "JOB_STATE_CONFLICT",
                        detail={
                            "job": job,
                            "state": job_state,
                            "entry_id": entry["entry_id"],
                            "entry_state": "COMMITTED",
                        },
                        action="ask_human",
                    )
                if entry_state == "RESERVED":
                    # 平台上没有这次尝试的远端运行：实际花费按 0 落定，再释放预留。
                    if isinstance(attempt, int) and attempt >= 1:
                        ledger.finish_attempt(state_path, entry["entry_id"], attempt, 0.0, 0.0)
                    ledger.transition(state_path, entry["entry_id"], "RELEASED")

            updated = dict(record)
            updated["state"] = "STOPPED"
            state.save_job(state_path, job, updated)
            return make_result(
                "OK",
                detail=_stop_detail(job, "STOPPED", fetched=fetched),
            )

        if job_state in ("RUNNING", "DONE", "FAILED"):
            platform_name = str(record.get("platform") or "")
            remote_id = str(record.get("remote_id") or "")
            plat = get_platform(platform_name, state_path)
            res = _stop_platform_instance(plat, remote_id)
            settled_cny, cost_known = _settle_entry(
                state_path, entry, res.get("cost_cny"), record, res
            )
            updated = dict(record)
            updated["state"] = "STOPPED"
            state.save_job(state_path, job, updated)
            return make_result(
                "OK",
                detail=_stop_detail(
                    job,
                    "STOPPED",
                    instance_stopped=True,
                    settled_cny=settled_cny,
                    cost_known=cost_known,
                    fetched=fetched,
                ),
            )

        raise ExprunError(
            "JOB_STATE_CONFLICT",
            detail={"job": job, "state": job_state},
            action="ask_human",
        )


def stop_handler(args: argparse.Namespace) -> dict:
    """stop 子命令处理器。"""
    return stop_job(args.state_dir, args.job)


def add_parser(subparsers: argparse._SubParsersAction) -> None:
    """向 cli 注册 stop 子命令。"""
    p_stop = subparsers.add_parser("stop", help="幂等停机并落定或释放账本条目")
    p_stop.add_argument("--job", required=True, help="任务 ID")
    p_stop.set_defaults(handler=stop_handler)
