"""job_spec 的读取与校验。

本模块只负责 load_job_spec；preflight、prereg-check、check_bindings 不在这里。
"""

from __future__ import annotations

import functools
import json
import pathlib

import jsonschema

from exprun.errors import ExprunError

SCHEMA_PATH = (
    pathlib.Path(__file__).resolve().parent / "schemas" / "job_spec.schema.json"
)
MAX_ERRORS = 50


def _invalid(errors: list[str]) -> ExprunError:
    return ExprunError("SPEC_INVALID", detail={"errors": errors[:MAX_ERRORS]})


def _ascii_safe(message: str) -> str:
    # 错误信息可能带出孤立代理字符，统一转成 ASCII 转义形式再放进 detail。
    return message.encode("ascii", "backslashreplace").decode("ascii")


@functools.lru_cache(maxsize=1)
def _validator() -> jsonschema.Draft202012Validator:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator.check_schema(schema)
    return jsonschema.Draft202012Validator(schema)


def _reject_constant(name: str):
    # 拒绝 NaN / Infinity 等非标准 JSON 常量。
    raise ValueError(f"非法常量 {name}")


def _find_unencodable(value: object) -> bool:
    """递归查找含孤立代理字符（无法按 UTF-8 编码）的字符串或对象键。"""
    if isinstance(value, str):
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            return True
        return False
    if isinstance(value, dict):
        return any(_find_unencodable(k) or _find_unencodable(v) for k, v in value.items())
    if isinstance(value, list):
        return any(_find_unencodable(v) for v in value)
    return False


def load_job_spec(path: pathlib.Path) -> dict:
    """读取 job_spec JSON，按 schema 校验，补齐默认值后返回 dict。

    失败抛 ExprunError('SPEC_INVALID', {'errors': [...]})。
    """
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        raise _invalid(["文件不存在"]) from None
    except OSError:
        raise _invalid(["文件不可读"]) from None

    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise _invalid(["文件不是合法的 UTF-8 文本"]) from None

    try:
        obj = json.loads(text, parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        raise _invalid(["文件不是合法的 JSON"]) from None

    if _find_unencodable(obj):
        raise _invalid(["字符串含不可编码字符（孤立代理字符）"])

    errors = sorted(
        _validator().iter_errors(obj),
        key=lambda e: [str(p) for p in e.absolute_path],
    )
    if errors:
        messages = []
        for err in errors[:MAX_ERRORS]:
            where = err.json_path or "$"
            messages.append(_ascii_safe(f"{where}: {err.message}"))
        raise _invalid(messages)

    spec = dict(obj)
    spec.setdefault("args", [])
    spec.setdefault("self_stop", False)
    spec.setdefault("resources", {})
    return spec
