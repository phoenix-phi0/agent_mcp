"""账本核心读写与状态迁移：唯一键预留、状态转换与活动条目查询。"""

from __future__ import annotations

import argparse
import datetime
import math
import pathlib

from exprun import config, cost
from exprun.errors import ExprunError
from exprun.result import make_result
from exprun.state import atomic_write_json, ledger_lock, read_json

_ACTIVE_STATES: tuple[str, ...] = ("RESERVED", "COMMITTED")
_ALLOWED_TRANSITIONS: set[tuple[str, str]] = {
    ("RESERVED", "COMMITTED"),
    ("RESERVED", "RELEASED"),
    ("COMMITTED", "SETTLED"),
}
_LEDGER_LIST_LIMIT: int = 50


def _now_iso() -> str:
    """当前 UTC 时间，秒精度，Z 结尾。"""
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ledger_path(state_dir: pathlib.Path) -> pathlib.Path:
    return pathlib.Path(state_dir) / "ledger.json"


def _check_encodable_str(value: object, field: str) -> str:
    """校验字符串类型及 UTF-8 可编码性，失败抛 INPUT_INVALID。"""
    if not isinstance(value, str):
        raise ExprunError("INPUT_INVALID", detail={"field": field})
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ExprunError("INPUT_INVALID", detail={"field": field}) from exc
    return value


def _is_finite_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _load_ledger(state_dir: pathlib.Path) -> dict:
    """读取账本文件；不存在时返回空账本结构。"""
    data = read_json(_ledger_path(state_dir), default={"seq": 0, "entries": []})
    if not isinstance(data, dict):
        raise ExprunError("INTERNAL", detail={"error": "TypeError"})
    seq = data.get("seq")
    entries = data.get("entries")
    if isinstance(seq, bool) or not isinstance(seq, int) or not isinstance(entries, list):
        raise ExprunError("INTERNAL", detail={"error": "ValueError"})
    return {"seq": seq, "entries": list(entries)}


def _entry_key(entry: dict) -> tuple[str, str, str]:
    return (entry["trace_realpath"], entry["step"], entry["started"])


def reserve(
    state_dir: pathlib.Path,
    key: tuple[str, str, str],
    job: str,
    amount_cny: float,
) -> tuple[dict, bool]:
    """在账本锁内按固定顺序校验并预留费用条目。"""
    if not _is_finite_number(amount_cny) or amount_cny <= 0 or amount_cny > config.HARD_CAP_CNY:
        raise ExprunError(
            "COST_CAP_INVALID",
            detail={"field": "amount_cny", "hard_cap_cny": config.HARD_CAP_CNY},
        )
    if not isinstance(key, tuple) or len(key) != 3:
        raise ExprunError("INPUT_INVALID", detail={"field": "key"})
    trace_realpath = _check_encodable_str(key[0], "key")
    step = _check_encodable_str(key[1], "key")
    started = _check_encodable_str(key[2], "key")
    norm_key = (trace_realpath, step, started)
    job_id = _check_encodable_str(job, "job")

    with ledger_lock(state_dir, timeout=config.LOCK_TIMEOUT_SECONDS):
        ledger = _load_ledger(state_dir)
        entries: list[dict] = ledger["entries"]

        # 顺序 3：先检查该 job 是否已有另一把键的活动条目（即使 key 已被别人占用也先报这个）
        for entry in entries:
            if (
                entry.get("job") == job_id
                and entry.get("state") in _ACTIVE_STATES
                and _entry_key(entry) != norm_key
            ):
                raise ExprunError(
                    "JOB_STATE_CONFLICT",
                    detail={"job": job_id, "entry_id": entry["entry_id"], "state": entry["state"]},
                )

        # 顺序 4：检查 key 是否已存在
        for entry in entries:
            if _entry_key(entry) == norm_key:
                if entry.get("job") == job_id and entry.get("state") in _ACTIVE_STATES:
                    return dict(entry), False
                raise ExprunError(
                    "SPEND_ALREADY_USED",
                    detail={"entry_id": entry["entry_id"], "job": entry["job"]},
                )

        # 顺序 5：新键追加 RESERVED 条目
        seq = ledger["seq"] + 1
        now = _now_iso()
        new_entry = {
            "entry_id": f"e{seq:06d}",
            "trace_realpath": trace_realpath,
            "step": step,
            "started": started,
            "job": job_id,
            "amount_cny": amount_cny,
            "state": "RESERVED",
            "settled_cny": None,
            "cost_known": None,
            "created": now,
            "updated": now,
        }
        entries.append(new_entry)
        ledger["seq"] = seq
        atomic_write_json(_ledger_path(state_dir), ledger)
        return dict(new_entry), True


def transition(
    state_dir: pathlib.Path,
    entry_id: str,
    to_state: str,
    actual_cny: float | None = None,
) -> dict:
    """在账本锁内将条目迁移到目标状态（同状态幂等）。"""
    if actual_cny is not None:
        if not _is_finite_number(actual_cny) or actual_cny < 0:
            raise ExprunError("INPUT_INVALID", detail={"field": "actual_cny"})
    eid = _check_encodable_str(entry_id, "entry_id")
    target_state = _check_encodable_str(to_state, "to_state")

    with ledger_lock(state_dir, timeout=config.LOCK_TIMEOUT_SECONDS):
        ledger = _load_ledger(state_dir)
        entries: list[dict] = ledger["entries"]

        target_entry: dict | None = None
        for entry in entries:
            if entry.get("entry_id") == eid:
                target_entry = entry
                break

        if target_entry is None:
            raise ExprunError(
                "JOB_STATE_CONFLICT",
                detail={"entry_id": eid, "reason": "not_found"},
            )

        current_state = target_entry.get("state")
        if current_state == target_state:
            return dict(target_entry)

        if (current_state, target_state) not in _ALLOWED_TRANSITIONS:
            raise ExprunError(
                "JOB_STATE_CONFLICT",
                detail={"entry_id": eid, "state": current_state, "to_state": target_state},
            )

        target_entry["state"] = target_state
        target_entry["updated"] = _now_iso()
        if target_state == "SETTLED":
            if actual_cny is not None:
                target_entry["settled_cny"] = actual_cny
                target_entry["cost_known"] = True
            else:
                target_entry["settled_cny"] = target_entry["amount_cny"]
                target_entry["cost_known"] = False

        atomic_write_json(_ledger_path(state_dir), ledger)
        return dict(target_entry)


def _find_entry(entries: list[dict], eid: str) -> dict:
    for entry in entries:
        if entry.get("entry_id") == eid:
            return entry
    raise ExprunError("JOB_STATE_CONFLICT", detail={"entry_id": eid, "reason": "not_found"})


def record_attempt(state_dir: pathlib.Path, entry_id: str, attempt: dict) -> dict:
    """在账本锁内把一次提交尝试的预留（max_seconds、allowed_cny 等）记进条目的 attempts。

    不变量：同一确认（条目）下各尝试计入花费之和 ≤ amount_cny；新尝试的 allowed_cny 加上其余
    尝试已计入的花费超过 amount_cny 时抛 COST_LIMIT_EXCEEDED，不写账本。
    同号尝试已存在且尚未落定实际花费时整条替换（提交前崩溃后重来）；已落定的拒绝覆盖。
    """
    eid = _check_encodable_str(entry_id, "entry_id")
    number = attempt.get("attempt")
    allowed = attempt.get("allowed_cny")
    if isinstance(number, bool) or not isinstance(number, int) or number < 1:
        raise ExprunError("INPUT_INVALID", detail={"field": "attempt"})
    if not _is_finite_number(allowed) or allowed < 0:
        raise ExprunError("INPUT_INVALID", detail={"field": "allowed_cny"})

    with ledger_lock(state_dir, timeout=config.LOCK_TIMEOUT_SECONDS):
        ledger = _load_ledger(state_dir)
        target = _find_entry(ledger["entries"], eid)
        if target.get("state") not in _ACTIVE_STATES:
            raise ExprunError(
                "JOB_STATE_CONFLICT",
                detail={"entry_id": eid, "state": target.get("state"), "reason": "entry_not_active"},
            )
        attempts = [a for a in (target.get("attempts") or []) if isinstance(a, dict)]
        for existing in attempts:
            if existing.get("attempt") == number and existing.get("actual_cny") is not None:
                raise ExprunError(
                    "JOB_STATE_CONFLICT",
                    detail={"entry_id": eid, "attempt": number, "reason": "attempt_already_settled"},
                )
        others = [a for a in attempts if a.get("attempt") != number]
        spent_others = sum(cost.attempt_charge_cny(a) for a in others)
        if spent_others + float(allowed) > float(target["amount_cny"]) + cost.EPS_CNY:
            raise ExprunError(
                "COST_LIMIT_EXCEEDED",
                detail={
                    "entry_id": eid,
                    "attempt": number,
                    "cost_cap_cny": target["amount_cny"],
                    "spent_cny": spent_others,
                    "allowed_cny": allowed,
                    "reason": "over_cap",
                },
                action="stop",
            )
        new_attempt = dict(attempt)
        new_attempt.setdefault("actual_cny", None)
        new_attempt.setdefault("elapsed_seconds", None)
        new_attempt["recorded"] = _now_iso()
        others.append(new_attempt)
        others.sort(key=lambda a: a.get("attempt", 0))
        target["attempts"] = others
        target["updated"] = _now_iso()
        atomic_write_json(_ledger_path(state_dir), ledger)
        return dict(target)


def finish_attempt(
    state_dir: pathlib.Path,
    entry_id: str,
    attempt: int,
    actual_cny: float,
    elapsed_seconds: float | None = None,
) -> dict:
    """在账本锁内落定一次尝试的实际花费。

    actual_cny 传实测值（时长 × 单价）；记账的 actual_cny 取它与该尝试 allowed_cny 的较小值
    （决议：不超过预留），另存未封顶的 measured_cny，超出预留时 overrun=True 便于人核查。
    幂等：已落定的保持第一次的值。条目里没有这次尝试（旧数据）时原样返回条目。
    """
    if not _is_finite_number(actual_cny) or actual_cny < 0:
        raise ExprunError("INPUT_INVALID", detail={"field": "actual_cny"})
    eid = _check_encodable_str(entry_id, "entry_id")
    with ledger_lock(state_dir, timeout=config.LOCK_TIMEOUT_SECONDS):
        ledger = _load_ledger(state_dir)
        target = _find_entry(ledger["entries"], eid)
        for att in target.get("attempts") or []:
            if not isinstance(att, dict) or att.get("attempt") != attempt:
                continue
            if att.get("actual_cny") is not None:
                return dict(target)
            allowed = att.get("allowed_cny")
            measured = float(actual_cny)
            value = measured
            overrun = False
            if _is_finite_number(allowed):
                value = min(measured, float(allowed))
                overrun = measured > float(allowed) + cost.EPS_CNY
            att["actual_cny"] = value
            att["measured_cny"] = measured
            att["overrun"] = overrun
            att["elapsed_seconds"] = elapsed_seconds
            att["finished"] = _now_iso()
            target["updated"] = _now_iso()
            atomic_write_json(_ledger_path(state_dir), ledger)
            return dict(target)
        return dict(target)


def active_entry(state_dir: pathlib.Path, job: str) -> dict | None:
    """不加锁查询 job 当前处于 RESERVED 或 COMMITTED 的账本条目。"""
    job_id = _check_encodable_str(job, "job")
    path = _ledger_path(state_dir)
    if not path.exists():
        return None
    ledger = _load_ledger(state_dir)
    for entry in ledger["entries"]:
        if entry.get("job") == job_id and entry.get("state") in _ACTIVE_STATES:
            return dict(entry)
    return None


def add_parser(subparsers: argparse._SubParsersAction) -> None:
    """向 cli 注册 ledger 只读子命令。"""
    p = subparsers.add_parser("ledger", help="只读汇报账本条目与金额汇总")
    p.add_argument("--job", default=None, help="只列该 job 的条目并只统计该 job")
    p.set_defaults(handler=_handle_ledger)


def _handle_ledger(args: argparse.Namespace) -> dict:
    """纯只读：不加锁、不写文件；账本不存在时视为空。"""
    job = getattr(args, "job", None)
    ledger = _load_ledger(args.state_dir)

    entries = [dict(e) for e in ledger["entries"] if job is None or e.get("job") == job]

    totals = {"reserved_cny": 0, "committed_cny": 0, "settled_cny": 0}
    for entry in entries:
        state = entry.get("state")
        if state == "RESERVED":
            totals["reserved_cny"] += entry["amount_cny"]
        elif state == "COMMITTED":
            totals["committed_cny"] += entry["amount_cny"]
        elif state == "SETTLED":
            totals["settled_cny"] += entry["settled_cny"]

    truncated = len(entries) > _LEDGER_LIST_LIMIT
    if truncated:
        entries = entries[-_LEDGER_LIST_LIMIT:]

    # 费用兜底：每条确认下各尝试的实际花费（未落定的按预留计）与剩余额度。
    for entry in entries:
        amount = entry.get("amount_cny")
        spent = cost.spent_cny(entry)
        entry["spent_cny"] = spent
        entry["remaining_cny"] = (float(amount) - spent) if _is_finite_number(amount) else None

    return make_result(
        "OK",
        detail={"entries": entries, "totals": totals, "truncated": truncated},
    )
