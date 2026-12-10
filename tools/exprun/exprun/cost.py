"""费用兜底：单价、提交时的最长运行时长、运行中的花费估算。

决议第三节「花钱确认 / 费用兜底」：人确认一次给一个预算 cost_cap_cny（账本条目的 amount_cny）；
确认后提交、重试、监控、取回自动跑，累计花费到上限就停。

- 单价（元/小时）：job_spec.resources.price_cny_per_hour 显式给价优先；否则免费平台（kaggle、stub）
  按 0；colab 按 config.COLAB_CU_PER_HOUR[resources.gpu] × config.CNY_PER_CU；都算不出抛 PRICE_UNKNOWN。
- 本次尝试允许秒数 = min(max_hours × 3600, (cost_cap − 本次确认下已花) ÷ 单价)；
  免费平台只受 max_hours 限制。按预算算出的秒数低于 config.MIN_RUN_SECONDS 抛 COST_LIMIT_EXCEEDED。
- 不变量：同一确认下各尝试 allowed_cny（实际花费不超过它）之和 ≤ cost_cap；由 ledger.record_attempt 在账本锁内复核。
"""

from __future__ import annotations

import math
import time

from exprun import config
from exprun.errors import ExprunError

# 浮点比较余量（元）。
EPS_CNY: float = 1e-9


def now() -> float:
    """当前 Unix 时间戳（秒）。单独成函数，测试可替换。"""
    return time.time()


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def colab_gpu(job_spec: dict) -> str:
    """取 colab 的 GPU 型号（job_spec.resources.gpu）；缺失或不是非空字符串抛 SPEC_INVALID。"""
    resources = job_spec.get("resources") or {}
    gpu = resources.get("gpu") if isinstance(resources, dict) else None
    if not isinstance(gpu, str) or not gpu.strip():
        raise ExprunError(
            "SPEC_INVALID",
            detail={"errors": ["$.resources.gpu: colab 必须写 GPU 型号（非空字符串，如 \"L4\"）"]},
        )
    return gpu.strip()


def price_cny_per_hour(job_spec: dict) -> float:
    """算 job 的单价（元/小时）。

    - resources.price_cny_per_hour 显式给价：须为有限数且 >= 0；付费平台（非 kaggle/stub）须 > 0。
    - 未显式给价：kaggle/stub 按 0；colab 查表；其余（autodl）抛 PRICE_UNKNOWN。
    - colab 无论是否显式给价都必须写 resources.gpu（适配器要据此申请 GPU）。
    """
    platform = job_spec.get("platform")
    resources = job_spec.get("resources") or {}
    if not isinstance(resources, dict):
        raise ExprunError("SPEC_INVALID", detail={"errors": ["$.resources: 必须是对象"]})

    gpu: str | None = None
    if platform == "colab":
        gpu = colab_gpu(job_spec)

    if "price_cny_per_hour" in resources:
        explicit = resources["price_cny_per_hour"]
        if not _is_number(explicit) or explicit < 0:
            raise ExprunError(
                "SPEC_INVALID",
                detail={"errors": ["$.resources.price_cny_per_hour: 必须是 >= 0 的数"]},
            )
        if explicit == 0 and platform not in config.FREE_PLATFORMS:
            raise ExprunError(
                "SPEC_INVALID",
                detail={"errors": [f"$.resources.price_cny_per_hour: {platform} 是付费平台，单价必须 > 0"]},
            )
        return float(explicit)

    if platform in config.FREE_PLATFORMS:
        return 0.0

    if platform == "colab" and gpu in config.COLAB_CU_PER_HOUR:
        return float(config.COLAB_CU_PER_HOUR[gpu]) * float(config.CNY_PER_CU)

    detail: dict = {"platform": platform, "reason": "no_price"}
    if gpu is not None:
        detail["gpu"] = gpu
    raise ExprunError("PRICE_UNKNOWN", detail=detail)


def attempt_charge_cny(attempt: dict) -> float:
    """一次尝试计入的花费：已落定的取 actual_cny，未落定的按预留 allowed_cny（保守）。"""
    actual = attempt.get("actual_cny")
    if _is_number(actual):
        return float(actual)
    allowed = attempt.get("allowed_cny")
    return float(allowed) if _is_number(allowed) else 0.0


def spent_cny(entry: dict, *, exclude_attempt: int | None = None) -> float:
    """账本条目（一次确认）下各尝试计入的花费之和。"""
    total = 0.0
    for att in entry.get("attempts") or []:
        if not isinstance(att, dict):
            continue
        if exclude_attempt is not None and att.get("attempt") == exclude_attempt:
            continue
        total += attempt_charge_cny(att)
    return total


def plan_attempt(job_spec: dict, cap_cny: float, spent: float, price: float) -> dict:
    """算本次尝试允许的最长秒数与对应金额。

    返回 {'max_seconds': int, 'allowed_cny': float, 'price_cny_per_hour': float,
          'spec_seconds': int, 'budget_seconds': int | None, 'remaining_cny': float}。
    按预算算出的秒数低于 MIN_RUN_SECONDS 时抛 COST_LIMIT_EXCEEDED（action=stop）。
    """
    spec_seconds = int(math.floor(float(job_spec["max_hours"]) * 3600))
    remaining = float(cap_cny) - float(spent)
    if price <= 0:
        return {
            "max_seconds": spec_seconds,
            "allowed_cny": 0.0,
            "price_cny_per_hour": 0.0,
            "spec_seconds": spec_seconds,
            "budget_seconds": None,
            "remaining_cny": remaining,
        }

    budget_seconds = 0
    if remaining > 0:
        budget_seconds = int(math.floor(remaining / price * 3600))
        # 浮点误差兜底：保证 budget_seconds × 单价 不超过剩余额度。
        while budget_seconds > 0 and budget_seconds * price / 3600 > remaining + EPS_CNY:
            budget_seconds -= 1
    if budget_seconds < config.MIN_RUN_SECONDS:
        raise ExprunError(
            "COST_LIMIT_EXCEEDED",
            detail={
                "reason": "budget_too_low",
                "cost_cap_cny": cap_cny,
                "spent_cny": spent,
                "remaining_cny": remaining,
                "price_cny_per_hour": price,
                "budget_seconds": budget_seconds,
                "min_run_seconds": config.MIN_RUN_SECONDS,
            },
            action="stop",
        )
    max_seconds = min(spec_seconds, budget_seconds)
    return {
        "max_seconds": max_seconds,
        "allowed_cny": max_seconds * price / 3600,
        "price_cny_per_hour": price,
        "spec_seconds": spec_seconds,
        "budget_seconds": budget_seconds,
        "remaining_cny": remaining,
    }


def elapsed_seconds(record: dict, poll_res: dict | None = None, at: float | None = None) -> float | None:
    """本次尝试已运行秒数：本机自提交起的时长与平台报告时长取大（保守）。

    job 记录没有 started_ts（旧记录）且平台也没报告时返回 None。
    """
    candidates: list[float] = []
    started = record.get("started_ts")
    if _is_number(started):
        candidates.append(max(0.0, (now() if at is None else at) - float(started)))
    if isinstance(poll_res, dict) and _is_number(poll_res.get("elapsed_seconds")):
        candidates.append(max(0.0, float(poll_res["elapsed_seconds"])))
    return max(candidates) if candidates else None


def measured_cny(record: dict, elapsed: float | None) -> float | None:
    """本次实测花费 = 时长 × 单价（未封顶，账本落定时再按 allowed_cny 封顶并标 overrun）。

    记录无费用信息（旧记录）时返回 None。
    """
    price = record.get("price_cny_per_hour")
    allowed = record.get("allowed_cny")
    if elapsed is None or not _is_number(price) or not _is_number(allowed):
        return None
    return float(elapsed) * float(price) / 3600


def actual_cny(record: dict, elapsed: float | None) -> float | None:
    """本次实际花费 = 时长 × 单价，不超过本次预留 allowed_cny；记录无费用信息时返回 None。"""
    measured = measured_cny(record, elapsed)
    if measured is None:
        return None
    return min(measured, float(record["allowed_cny"]))


def check_running(record: dict, elapsed: float | None) -> dict | None:
    """运行中的费用硬闸。

    返回费用快照 dict（记录无费用信息时返回 None）；估算花费达到本次允许额度时抛
    COST_LIMIT_EXCEEDED（action=stop）。免费平台（单价 0）不设费用闸。
    """
    price = record.get("price_cny_per_hour")
    allowed = record.get("allowed_cny")
    max_seconds = record.get("max_seconds")
    if not _is_number(price) or not _is_number(allowed) or not _is_number(max_seconds):
        return None
    est = None if elapsed is None else float(elapsed) * float(price) / 3600
    snapshot = {
        "price_cny_per_hour": price,
        "max_seconds": max_seconds,
        "allowed_cny": allowed,
        "elapsed_seconds": elapsed,
        "est_cny": est,
    }
    if price > 0 and est is not None and est >= float(allowed) - EPS_CNY:
        raise ExprunError(
            "COST_LIMIT_EXCEEDED",
            detail={
                "job": record.get("job"),
                "job_state": record.get("state"),
                "attempt": record.get("attempt"),
                "remote_id": record.get("remote_id"),
                "reason": "running_over_allowance",
                **snapshot,
            },
            action="stop",
        )
    return snapshot
