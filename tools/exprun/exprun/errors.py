"""错误码表、建议动作表与业务异常定义。"""

from __future__ import annotations

ACTIONS: tuple[str, ...] = (
    "none",
    "fix_input",
    "retry_same",
    "status",
    "watch",
    "manifest_build",
    "preflight",
    "prereg_check",
    "confirm",
    "submit",
    "retry",
    "fetch",
    "stop",
    "ask_human",
)

CODES: dict[str, dict[str, bool | str]] = {
    "OK": {"ok": True, "retryable": False, "action": "none"},
    "PARTIAL": {"ok": True, "retryable": True, "action": "fetch"},
    "USAGE": {"ok": False, "retryable": False, "action": "fix_input"},
    "INPUT_INVALID": {"ok": False, "retryable": False, "action": "fix_input"},
    "INTERNAL": {"ok": False, "retryable": False, "action": "ask_human"},
    "STATE_DIR_INVALID": {"ok": False, "retryable": False, "action": "ask_human"},
    "LOCK_BUSY": {"ok": False, "retryable": True, "action": "retry_same"},
    "JOB_NOT_FOUND": {"ok": False, "retryable": False, "action": "fix_input"},
    "JOB_STATE_CONFLICT": {"ok": False, "retryable": False, "action": "status"},
    "MANIFEST_FORBIDDEN": {"ok": False, "retryable": False, "action": "ask_human"},
    "MANIFEST_HOLDOUT_BLOCKED": {"ok": False, "retryable": False, "action": "ask_human"},
    "MANIFEST_PATH_ESCAPE": {"ok": False, "retryable": False, "action": "fix_input"},
    "MANIFEST_ARCHIVE_UNREADABLE": {"ok": False, "retryable": False, "action": "fix_input"},
    "MANIFEST_MISMATCH": {"ok": False, "retryable": False, "action": "manifest_build"},
    "PREREG_REQUIRED": {"ok": False, "retryable": False, "action": "fix_input"},
    "PREREG_SHA_MISMATCH": {"ok": False, "retryable": False, "action": "ask_human"},
    "PREREG_SCOPE_VIOLATION": {"ok": False, "retryable": False, "action": "ask_human"},
    "SPEC_INVALID": {"ok": False, "retryable": False, "action": "fix_input"},
    "PREFLIGHT_FAILED": {"ok": False, "retryable": False, "action": "fix_input"},
    "PREFLIGHT_STALE": {"ok": False, "retryable": False, "action": "preflight"},
    "TRACE_INVALID": {"ok": False, "retryable": False, "action": "ask_human"},
    "SPEND_NOT_APPROVED": {"ok": False, "retryable": False, "action": "ask_human"},
    "SPEND_ALREADY_USED": {"ok": False, "retryable": False, "action": "ask_human"},
    "COST_CAP_INVALID": {"ok": False, "retryable": False, "action": "ask_human"},
    "PLATFORM_UNSUPPORTED": {"ok": False, "retryable": False, "action": "ask_human"},
    "PLATFORM_ERROR": {"ok": False, "retryable": True, "action": "retry_same"},
    "FETCH_FAILED": {"ok": False, "retryable": True, "action": "fetch"},
    # 费用兜底：算不出单价（非免费平台，既没有表价也没写 price_cny_per_hour）。
    "PRICE_UNKNOWN": {"ok": False, "retryable": False, "action": "fix_input"},
    # 费用兜底：提交时剩余预算可跑时长不足下限，或运行中估算花费达到本次允许额度。
    "COST_LIMIT_EXCEEDED": {"ok": False, "retryable": False, "action": "stop"},
}


class ExprunError(Exception):
    """业务错误的唯一异常类型。"""

    def __init__(
        self,
        code: str,
        detail: dict | None = None,
        retryable: bool | None = None,
        action: str | None = None,
    ) -> None:
        if code not in CODES:
            raise ValueError(f"未知错误码: {code!r}")
        spec = CODES[code]
        if spec["ok"]:
            raise ValueError(f"ExprunError 不接受 ok=true 的状态码: {code!r}")
        resolved_retryable = bool(spec["retryable"]) if retryable is None else retryable
        resolved_action = str(spec["action"]) if action is None else action
        if resolved_action not in ACTIONS:
            raise ValueError(f"未知 action: {resolved_action!r}")

        self.code = code
        self.detail: dict = {} if detail is None else detail
        self.retryable: bool = resolved_retryable
        self.action: str = resolved_action
        super().__init__(code)
