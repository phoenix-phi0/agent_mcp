"""花费状态机：confirm、submit、retry 命令与 CLI 注册。"""

from __future__ import annotations

import argparse
import pathlib
from typing import NoReturn

from exprun import cost, ledger, preflight, state
from exprun.errors import ExprunError
from exprun.platforms import Platform, get_platform
from exprun.result import make_result
from exprun.trace import load_spend_approval

_CONFIRMED_STOP_CODES: frozenset[str] = frozenset(
    {
        "MANIFEST_MISMATCH",
        "MANIFEST_PATH_ESCAPE",
        "MANIFEST_ARCHIVE_UNREADABLE",
        "PREFLIGHT_STALE",
        "PREREG_REQUIRED",
    }
)


def _check_bindings_for_state(
    state_dir: pathlib.Path,
    job: str,
    *,
    override_to_stop: bool,
) -> dict:
    """调用 preflight.check_bindings；在 CONFIRMED 等状态下按约定把可停机修复的错误 action 覆写为 'stop'。"""
    try:
        return preflight.check_bindings(state_dir, job)
    except ExprunError as exc:
        if override_to_stop and exc.code in _CONFIRMED_STOP_CODES:
            raise ExprunError(
                exc.code,
                detail=exc.detail,
                retryable=exc.retryable,
                action="stop",
            ) from exc
        raise


def confirm(state_dir: pathlib.Path, job: str, trace: str) -> dict:
    """确认花费批准并预留额度，返回标准结果 dict。"""
    state_path = pathlib.Path(state_dir)
    with state.job_lock(state_path, job):
        record = state.load_job(state_path, job)
        job_state = record.get("state")

        if job_state in ("SUBMITTING", "SUBMIT_FAILED"):
            raise ExprunError(
                "JOB_STATE_CONFLICT",
                detail={"job": job, "state": job_state},
                action="retry",
            )
        if job_state in ("RUNNING", "DONE", "FAILED"):
            raise ExprunError(
                "JOB_STATE_CONFLICT",
                detail={"job": job, "state": job_state},
                action="status",
            )

        if job_state == "CONFIRMED":
            entry = ledger.active_entry(state_path, job)
            if entry is None:
                raise ExprunError(
                    "JOB_STATE_CONFLICT",
                    detail={"job": job, "state": job_state, "reason": "no_active_entry"},
                    action="ask_human",
                )
            _check_bindings_for_state(state_path, job, override_to_stop=True)
            approval = load_spend_approval(trace)
            entry_key = (entry["trace_realpath"], entry["step"], entry["started"])
            if approval["key"] != entry_key:
                raise ExprunError(
                    "JOB_STATE_CONFLICT",
                    detail={
                        "job": job,
                        "state": job_state,
                        "entry_id": entry["entry_id"],
                        "reason": "key_mismatch",
                    },
                )
            return make_result(
                "OK",
                {
                    "job": job,
                    "state": "CONFIRMED",
                    "entry_id": entry["entry_id"],
                    "reserved_cny": entry["amount_cny"],
                    "already": True,
                },
            )

        if job_state not in ("NEW", "STOPPED"):
            raise ExprunError(
                "JOB_STATE_CONFLICT",
                detail={"job": job, "state": job_state},
                action="ask_human",
            )

        _check_bindings_for_state(state_path, job, override_to_stop=False)
        approval = load_spend_approval(trace)
        entry, _created = ledger.reserve(
            state_path,
            approval["key"],
            job,
            approval["cost_cap_cny"],
        )

        updated = dict(record)
        if job_state == "STOPPED":
            fetch_path = state_path / "jobs" / job / "fetch.json"
            fetch_path.unlink(missing_ok=True)
            updated["fetched"] = False
            updated["platform"] = None
            updated["remote_id"] = None
            updated["self_stop"] = None
            updated["self_stop_requested"] = None

        updated["state"] = "CONFIRMED"
        state.save_job(state_path, job, updated)

        return make_result(
            "OK",
            {
                "job": job,
                "state": "CONFIRMED",
                "entry_id": entry["entry_id"],
                "reserved_cny": entry["amount_cny"],
                "already": False,
            },
        )


def _state_conflict_action(job_state: str | None) -> str:
    if job_state in ("NEW", "STOPPED"):
        return "confirm"
    if job_state == "CONFIRMED":
        return "submit"
    if job_state in ("SUBMITTING", "SUBMIT_FAILED"):
        return "retry"
    if job_state in ("RUNNING", "DONE", "FAILED"):
        return "status"
    return "ask_human"


def _handle_platform_error(
    state_path: pathlib.Path,
    job: str,
    record: dict,
    exc: ExprunError,
    *,
    retryable_on_platform_error: bool,
) -> NoReturn:
    failed = dict(record)
    failed["state"] = "SUBMIT_FAILED"
    state.save_job(state_path, job, failed)
    if exc.code == "PLATFORM_ERROR":
        raise ExprunError(
            "PLATFORM_ERROR",
            detail=exc.detail,
            retryable=retryable_on_platform_error,
            action="retry",
        ) from exc
    if exc.code == "PLATFORM_UNSUPPORTED":
        raise ExprunError(
            "PLATFORM_UNSUPPORTED",
            detail=exc.detail,
            retryable=False,
            action="stop",
        ) from exc
    raise exc


def _commit_and_save_running(
    state_path: pathlib.Path,
    job: str,
    record: dict,
    entry_id: str,
    remote_id: str,
    actual_self_stop: bool,
) -> dict:
    ledger.transition(state_path, entry_id, "COMMITTED")
    running = dict(record)
    running["state"] = "RUNNING"
    running["remote_id"] = remote_id
    running["self_stop"] = actual_self_stop
    state.save_job(state_path, job, running)
    return running


def _plan_attempt(entry: dict, job_spec: dict, attempt: int) -> dict:
    """费用兜底：算本次尝试的单价与最长运行秒数。

    PRICE_UNKNOWN / SPEC_INVALID / COST_LIMIT_EXCEEDED 都发生在已确认之后，action 统一为 stop
    （释放本次确认的预留，改 job_spec 或重新确认）。状态与账本都不动。
    """
    try:
        price = cost.price_cny_per_hour(job_spec)
        spent = cost.spent_cny(entry, exclude_attempt=attempt)
        plan = cost.plan_attempt(job_spec, float(entry["amount_cny"]), spent, price)
    except ExprunError as exc:
        raise ExprunError(exc.code, detail=exc.detail, retryable=False, action="stop") from exc
    plan["spent_before_cny"] = spent
    plan["cost_cap_cny"] = entry["amount_cny"]
    return plan


def _submit_to_platform(
    state_path: pathlib.Path,
    job: str,
    record: dict,
    entry_id: str,
    plat: Platform | None,
    platform_name: str,
    attempt: int,
    job_spec: dict,
    manifest: dict,
    self_stop_requested: bool,
    plan: dict,
    *,
    retryable_on_platform_error: bool,
) -> tuple[str, bool]:
    started_ts = cost.now()
    # 先在账本记本次尝试的预留（账本锁内复核「各尝试之和 ≤ 上限」），再落 SUBMITTING、调平台。
    ledger.record_attempt(
        state_path,
        entry_id,
        {
            "attempt": attempt,
            "platform": platform_name,
            "price_cny_per_hour": plan["price_cny_per_hour"],
            "max_seconds": plan["max_seconds"],
            "allowed_cny": plan["allowed_cny"],
            "started_ts": started_ts,
        },
    )

    submitting = dict(record)
    submitting["attempt"] = attempt
    submitting["state"] = "SUBMITTING"
    submitting["platform"] = platform_name
    submitting["self_stop_requested"] = self_stop_requested
    submitting["max_seconds"] = plan["max_seconds"]
    submitting["price_cny_per_hour"] = plan["price_cny_per_hour"]
    submitting["allowed_cny"] = plan["allowed_cny"]
    submitting["cost_cap_cny"] = plan["cost_cap_cny"]
    submitting["started_ts"] = started_ts
    state.save_job(state_path, job, submitting)

    try:
        if plat is None:
            plat = get_platform(platform_name, state_path)
        res = plat.submit(
            job,
            attempt,
            job_spec,
            manifest,
            self_stop_requested,
            max_seconds=plan["max_seconds"],
        )
    except ExprunError as exc:
        _handle_platform_error(
            state_path,
            job,
            submitting,
            exc,
            retryable_on_platform_error=retryable_on_platform_error,
        )

    remote_id = str(res["remote_id"])
    actual_self_stop = bool(res["self_stop"])
    _commit_and_save_running(
        state_path,
        job,
        submitting,
        entry_id,
        remote_id,
        actual_self_stop,
    )
    return remote_id, actual_self_stop


def submit(state_dir: pathlib.Path, job: str) -> dict:
    """将已确认的任务提交到执行平台并占用预留额度。"""
    state_path = pathlib.Path(state_dir)
    with state.job_lock(state_path, job):
        record = state.load_job(state_path, job)
        job_state = record.get("state")
        if job_state != "CONFIRMED":
            raise ExprunError(
                "JOB_STATE_CONFLICT",
                detail={"job": job, "state": job_state},
                action=_state_conflict_action(job_state),
            )

        bindings = _check_bindings_for_state(state_path, job, override_to_stop=True)
        entry = ledger.active_entry(state_path, job)
        if entry is None or entry.get("state") != "RESERVED":
            raise ExprunError(
                "SPEND_NOT_APPROVED",
                detail={"job": job, "reason": "no_reserved_entry"},
                action="ask_human",
            )

        job_spec = bindings["job_spec"]
        manifest = bindings["manifest"]
        platform_name = str(job_spec["platform"])
        self_stop_requested = bool(job_spec["self_stop"])
        attempt = int(record.get("attempt", 0)) + 1
        plan = _plan_attempt(entry, job_spec, attempt)

        remote_id, actual_self_stop = _submit_to_platform(
            state_path,
            job,
            record,
            entry["entry_id"],
            None,
            platform_name,
            attempt,
            job_spec,
            manifest,
            self_stop_requested,
            plan,
            retryable_on_platform_error=False,
        )
        return make_result(
            "OK",
            {
                "job": job,
                "state": "RUNNING",
                "attempt": attempt,
                "platform": platform_name,
                "remote_id": remote_id,
                "entry_id": entry["entry_id"],
                "self_stop": actual_self_stop,
                "max_seconds": plan["max_seconds"],
                "allowed_cny": plan["allowed_cny"],
                "price_cny_per_hour": plan["price_cny_per_hour"],
            },
        )


def retry(state_dir: pathlib.Path, job: str) -> dict:
    """在 SUBMITTING/SUBMIT_FAILED 状态下认领已有远端运行或重新提交。"""
    state_path = pathlib.Path(state_dir)
    with state.job_lock(state_path, job):
        record = state.load_job(state_path, job)
        job_state = record.get("state")
        if job_state not in ("SUBMITTING", "SUBMIT_FAILED"):
            raise ExprunError(
                "JOB_STATE_CONFLICT",
                detail={"job": job, "state": job_state},
                action=_state_conflict_action(job_state),
            )

        platform_name = record.get("platform")
        if not isinstance(platform_name, str) or not platform_name:
            raise ExprunError(
                "JOB_STATE_CONFLICT",
                detail={"job": job, "state": job_state, "reason": "missing_platform"},
                action="ask_human",
            )

        entry = ledger.active_entry(state_path, job)
        if entry is None:
            raise ExprunError(
                "SPEND_NOT_APPROVED",
                detail={"job": job, "reason": "no_active_entry"},
                action="ask_human",
            )

        attempt = int(record.get("attempt", 0))
        self_stop_requested = bool(record.get("self_stop_requested"))

        try:
            plat = get_platform(platform_name, state_path)
            remote_id = plat.find(job, attempt)
        except ExprunError as exc:
            _handle_platform_error(
                state_path,
                job,
                record,
                exc,
                retryable_on_platform_error=True,
            )

        if remote_id is not None:
            caps = plat.capabilities()
            actual_self_stop = self_stop_requested and bool(caps.get("self_stop"))
            _commit_and_save_running(
                state_path,
                job,
                record,
                entry["entry_id"],
                remote_id,
                actual_self_stop,
            )
            return make_result(
                "OK",
                {
                    "job": job,
                    "state": "RUNNING",
                    "attempt": attempt,
                    "platform": platform_name,
                    "remote_id": remote_id,
                    "entry_id": entry["entry_id"],
                    "self_stop": actual_self_stop,
                    "adopted": True,
                },
            )

        if entry.get("state") == "COMMITTED":
            raise ExprunError(
                "JOB_STATE_CONFLICT",
                detail={
                    "job": job,
                    "state": job_state,
                    "entry_id": entry["entry_id"],
                    "reason": "committed_without_remote",
                },
                action="ask_human",
            )

        bindings = _check_bindings_for_state(state_path, job, override_to_stop=True)
        new_attempt = attempt + 1
        if attempt >= 1:
            # 平台上查不到上一次尝试的远端运行：它没有跑起来，实际花费按 0 落定，
            # 释放出的额度给本次尝试用（已落定的保持原值）。
            entry = ledger.finish_attempt(state_path, entry["entry_id"], attempt, 0.0, 0.0)
        plan = _plan_attempt(entry, bindings["job_spec"], new_attempt)
        new_remote_id, actual_self_stop = _submit_to_platform(
            state_path,
            job,
            record,
            entry["entry_id"],
            plat,
            platform_name,
            new_attempt,
            bindings["job_spec"],
            bindings["manifest"],
            self_stop_requested,
            plan,
            retryable_on_platform_error=True,
        )
        return make_result(
            "OK",
            {
                "job": job,
                "state": "RUNNING",
                "attempt": new_attempt,
                "platform": platform_name,
                "remote_id": new_remote_id,
                "entry_id": entry["entry_id"],
                "self_stop": actual_self_stop,
                "adopted": False,
                "max_seconds": plan["max_seconds"],
                "allowed_cny": plan["allowed_cny"],
                "price_cny_per_hour": plan["price_cny_per_hour"],
            },
        )


def _handle_confirm(args: argparse.Namespace) -> dict:
    return confirm(args.state_dir, args.job, args.trace)


def _handle_submit(args: argparse.Namespace) -> dict:
    return submit(args.state_dir, args.job)


def _handle_retry(args: argparse.Namespace) -> dict:
    return retry(args.state_dir, args.job)


def add_parser(subparsers: argparse._SubParsersAction) -> None:
    """向 cli 注册 confirm、submit、retry 子命令。"""
    p = subparsers.add_parser("confirm", help="确认花费批准并预留额度")
    p.add_argument("--job", required=True, help="任务 ID")
    p.add_argument("--trace", required=True, help="流程记录文件路径")
    p.set_defaults(handler=_handle_confirm)

    p_submit = subparsers.add_parser("submit", help="提交任务到执行平台")
    p_submit.add_argument("--job", required=True, help="任务 ID")
    p_submit.set_defaults(handler=_handle_submit)

    p_retry = subparsers.add_parser("retry", help="认领或重新提交失败的任务")
    p_retry.add_argument("--job", required=True, help="任务 ID")
    p_retry.set_defaults(handler=_handle_retry)
