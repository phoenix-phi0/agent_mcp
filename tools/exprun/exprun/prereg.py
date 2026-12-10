"""prereg-check 子命令：核对 job_spec 的 臂@种子 × 评测集 组合是否在预注册的 eval_scope.by_set 范围内。"""

from __future__ import annotations

import argparse
import datetime
import json
import pathlib
import re

from exprun.errors import ExprunError
from exprun.jobspec import load_job_spec
from exprun.result import make_result
from exprun.state import (
    atomic_write_json,
    job_lock,
    load_job,
    sha256_file,
)

_MAX_VIOLATIONS = 50
_SHA256_RE = re.compile(r"[0-9a-fA-F]{64}")
_ALLOWED_STATES = ("NEW", "STOPPED")


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _spec_invalid(message: str) -> ExprunError:
    return ExprunError("SPEC_INVALID", detail={"errors": [message]})


def _load_by_set(prereg_path: pathlib.Path) -> dict[str, list[str]]:
    """读取 prereg JSON，返回 eval_scope.by_set；结构不对抛 SPEC_INVALID。"""
    try:
        raw = prereg_path.read_text(encoding="utf-8")
        prereg = json.loads(raw)
    except (OSError, UnicodeError, ValueError, RecursionError):
        raise _spec_invalid("prereg 不是合法的 UTF-8 JSON 文件") from None

    if not isinstance(prereg, dict):
        raise _spec_invalid("prereg 顶层必须是 JSON 对象")

    scope = prereg.get("eval_scope")
    if not isinstance(scope, dict):
        raise _spec_invalid("prereg 缺少 eval_scope 对象")

    by_set = scope.get("by_set")
    if not isinstance(by_set, dict):
        raise _spec_invalid("eval_scope.by_set 必须是对象")

    for name, combos in by_set.items():
        if not isinstance(combos, list) or not all(isinstance(c, str) for c in combos):
            raise _spec_invalid(f"eval_scope.by_set[{name!r}] 必须是字符串数组")
    return by_set


def _check_scope(job_spec: dict, by_set: dict[str, list[str]]) -> tuple[int, list[dict]]:
    """返回 (核对组合数, 违规列表)。违规列表不截断，由调用方截断。"""
    checked = 0
    violations: list[dict] = []
    for run in job_spec["runs"]:
        combo = f"{run['arm']}@{run['seed']}"
        for eval_set in run["eval_sets"]:
            checked += 1
            allowed = by_set.get(eval_set)
            if allowed is None or combo not in allowed:
                violations.append({"set": eval_set, "run": combo})
    return checked, violations


def _handle_prereg_check(args: argparse.Namespace) -> dict:
    job = args.job
    prereg_sha256 = args.prereg_sha256
    if not isinstance(prereg_sha256, str) or _SHA256_RE.fullmatch(prereg_sha256) is None:
        raise ExprunError("INPUT_INVALID", detail={"field": "prereg_sha256"})
    prereg_sha256 = prereg_sha256.lower()

    job_spec_path = pathlib.Path(args.job_spec)
    prereg_path = pathlib.Path(args.prereg)
    state_dir = args.state_dir

    with job_lock(state_dir, job):
        record = load_job(state_dir, job)
        state = record.get("state")
        if state not in _ALLOWED_STATES:
            raise ExprunError(
                "JOB_STATE_CONFLICT",
                detail={"job": job, "state": state, "allowed": list(_ALLOWED_STATES)},
            )

        job_spec = load_job_spec(job_spec_path)
        if job_spec["job"] != job:
            raise _spec_invalid("job_spec.job 与 --job 不一致")

        mismatch = ExprunError(
            "PREREG_SHA_MISMATCH",
            detail={"prereg": str(prereg_path)},
        )
        if not prereg_path.is_file():
            raise mismatch
        try:
            actual_sha256 = sha256_file(prereg_path)
        except ExprunError:
            raise mismatch from None
        if actual_sha256 != prereg_sha256:
            raise mismatch

        by_set = _load_by_set(prereg_path)
        checked, violations = _check_scope(job_spec, by_set)
        if violations:
            detail: dict = {"violations": violations[:_MAX_VIOLATIONS]}
            if len(violations) > _MAX_VIOLATIONS:
                detail["truncated"] = True
            raise ExprunError("PREREG_SCOPE_VIOLATION", detail=detail)

        job_spec_sha256 = sha256_file(job_spec_path)
        out = {
            "job": job,
            "prereg_sha256": prereg_sha256,
            "job_spec_sha256": job_spec_sha256,
            "checked": checked,
            "created": _now_iso(),
        }
        atomic_write_json(pathlib.Path(state_dir) / "jobs" / job / "prereg_check.json", out)

    return make_result(
        "OK",
        {
            "job": job,
            "prereg_sha256": prereg_sha256,
            "job_spec_sha256": job_spec_sha256,
            "checked": checked,
        },
    )


def add_parser(subparsers: argparse._SubParsersAction) -> None:
    """向 cli 注册 prereg-check 子命令。"""
    p = subparsers.add_parser("prereg-check", help="核对 job_spec 的臂@种子范围与预注册 by_set")
    p.add_argument("--job", required=True, help="任务 ID")
    p.add_argument("--job-spec", required=True, help="job_spec JSON 文件路径")
    p.add_argument("--prereg", required=True, help="预注册 JSON 文件路径")
    p.add_argument("--prereg-sha256", required=True, help="预注册文件的 sha256（64 位十六进制）")
    p.set_defaults(handler=_handle_prereg_check)
