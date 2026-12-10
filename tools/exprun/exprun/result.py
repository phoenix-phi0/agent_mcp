"""统一结果行构造。

结果行恰有 ok、code、retryable、action、detail 五个键。
超长裁剪由 exprun.cli.run 统一做，这里不处理。
"""

from exprun.errors import ACTIONS, CODES


def make_result(
    code: str,
    detail: dict | None = None,
    retryable: bool | None = None,
    action: str | None = None,
) -> dict:
    if code not in CODES:
        raise ValueError(f"未知错误码: {code!r}")
    spec = CODES[code]
    if retryable is None:
        retryable = spec["retryable"]
    if action is None:
        action = spec["action"]
    if action not in ACTIONS:
        raise ValueError(f"未知 action: {action!r}")
    return {
        "ok": spec["ok"],
        "code": code,
        "retryable": retryable,
        "action": action,
        "detail": {} if detail is None else detail,
    }
