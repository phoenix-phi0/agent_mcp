"""流程记录读取：取最后一条 exp_spend_v4 事件，判定是否为人工同意的花钱批准。

字段映射常量集中在本文件顶部，按 README「实现前核对」第 1、2 条的真实流程记录字段配置。
"""

from __future__ import annotations

import json
import math
import os

from exprun import config
from exprun.errors import ExprunError

# ---- 字段映射常量（按 README「实现前核对」第 1、2 条真实字段，对外签名与返回结构不变） ----
EVENTS_KEY = "events"                 # 流程记录顶层的事件列表
EVENT_TYPE_KEY = "type"               # 事件类型，任务事件为 'task'
EVENT_TYPE_TASK = "task"
EVENT_SOURCE_KEY = "source"           # 事件来源，外部回填为 'external'
EVENT_SOURCE_EXTERNAL = "external"
EVENT_STEP_KEY = "step"               # 节点名/序号
EVENT_STARTED_KEY = "started"         # 开始时间戳
EVENT_ROLE_KEY = "role"               # 执行者角色，人工节点为 'HUMAN'
EVENT_ACTOR_KEY = "actor"             # 外部回填时的执行者
EVENT_FORMAT_KEY = "format"           # 输出格式名
EVENT_RESULT_KEY = "result"           # 载荷对象
RESULT_DECIDE_KEY = "decide"          # result 中的决定
RESULT_COST_CAP_KEY = "cost_cap_cny"  # result 中的费用上限（元）

SPEND_FORMAT = "exp_spend_v4"
HUMAN_AGENT = "HUMAN"
DECIDE_AGREE = "同意"


def _trace_invalid(reason: str) -> ExprunError:
    return ExprunError("TRACE_INVALID", {"reason": reason})


def _check_encodable(value, reason: str) -> None:
    """递归检查 JSON 解析结果里的每个字符串（含键）都能按 UTF-8 编码。"""
    stack = [value]
    while stack:
        cur = stack.pop()
        if isinstance(cur, str):
            try:
                cur.encode("utf-8")
            except UnicodeEncodeError:
                raise _trace_invalid(reason) from None
        elif isinstance(cur, dict):
            for k, v in cur.items():
                stack.append(k)
                stack.append(v)
        elif isinstance(cur, list):
            stack.extend(cur)


def _read_trace(trace_path: str):
    try:
        with open(trace_path, "rb") as f:
            raw = f.read()
    except (OSError, ValueError):
        # 文件不存在、是目录、路径含 NUL 等。
        raise _trace_invalid("unreadable") from None
    try:
        text = raw.decode("utf-8")
        data = json.loads(text)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise _trace_invalid("not_json") from None
    return data


def _validate_structure(data) -> list:
    if not isinstance(data, dict) or not isinstance(data.get(EVENTS_KEY), list):
        raise _trace_invalid("no_events")
    events = data[EVENTS_KEY]
    for ev in events:
        if not isinstance(ev, dict):
            raise _trace_invalid("event_not_object")
    return events


def _is_valid_key_part(value) -> bool:
    return not isinstance(value, bool) and isinstance(value, (str, int, float))


def _validate_selected_step_started(ev: dict) -> None:
    if EVENT_STEP_KEY not in ev or EVENT_STARTED_KEY not in ev:
        raise _trace_invalid("event_missing_step_or_started")
    if (
        not _is_valid_key_part(ev[EVENT_STEP_KEY])
        or not _is_valid_key_part(ev[EVENT_STARTED_KEY])
    ):
        raise _trace_invalid("event_invalid_step_or_started")


def _cost_cap(result) -> float:
    if not isinstance(result, dict) or result.get(RESULT_COST_CAP_KEY) is None:
        # 人没写上限（缺失或 null）：按默认上限。
        return float(config.DEFAULT_COST_CAP_CNY)
    value = result[RESULT_COST_CAP_KEY]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ExprunError("COST_CAP_INVALID", {"reason": "not_number"})
    value = float(value)
    if not math.isfinite(value):
        raise ExprunError("COST_CAP_INVALID", {"reason": "not_finite"})
    if value <= 0:
        raise ExprunError("COST_CAP_INVALID", {"reason": "not_positive"})
    if value > config.HARD_CAP_CNY:
        raise ExprunError("COST_CAP_INVALID", {"reason": "over_cap"})
    return value


def load_spend_approval(trace_path: str) -> dict:
    """读取流程记录，返回最后一条 exp_spend_v4 的人工同意批准。

    返回 {'key': (trace_realpath, str(step), str(started)), 'cost_cap_cny': float}。
    """
    if not isinstance(trace_path, str):
        raise _trace_invalid("path_not_str")
    try:
        trace_path.encode("utf-8")
    except UnicodeEncodeError:
        raise _trace_invalid("path_not_encodable") from None

    data = _read_trace(trace_path)
    _check_encodable(data, "not_encodable")
    events = _validate_structure(data)

    spend_events = [
        ev
        for ev in events
        if ev.get(EVENT_TYPE_KEY) == EVENT_TYPE_TASK
        and ev.get(EVENT_SOURCE_KEY) == EVENT_SOURCE_EXTERNAL
        and ev.get(EVENT_FORMAT_KEY) == SPEND_FORMAT
    ]
    if not spend_events:
        raise ExprunError("SPEND_NOT_APPROVED", {"reason": "no_spend_event"})
    last = spend_events[-1]

    _validate_selected_step_started(last)

    if last.get(EVENT_ROLE_KEY) != HUMAN_AGENT and last.get(EVENT_ACTOR_KEY) != HUMAN_AGENT:
        raise ExprunError("SPEND_NOT_APPROVED", {"reason": "not_human"})

    result = last.get(EVENT_RESULT_KEY)
    if not isinstance(result, dict):
        raise _trace_invalid("result_not_object")
    if result.get(RESULT_DECIDE_KEY) != DECIDE_AGREE:
        raise ExprunError("SPEND_NOT_APPROVED", {"reason": "not_agreed"})

    cost_cap = _cost_cap(result)
    key = (
        os.path.realpath(trace_path),
        str(last[EVENT_STEP_KEY]),
        str(last[EVENT_STARTED_KEY]),
    )
    return {"key": key, "cost_cap_cny": cost_cap}
