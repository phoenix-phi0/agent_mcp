"""运行后产出取回命令：fetch（分段 90 秒、1 MiB 分块、断点续传、校验）。"""

from __future__ import annotations

import argparse
import math
import os
import pathlib
import re
import time
from collections.abc import Callable

from exprun import config, state
from exprun.errors import ExprunError
from exprun.platforms import get_platform
from exprun.result import make_result

_JOB_RE = re.compile(r"[a-z0-9][a-z0-9_-]{2,63}")
_CHUNK_SIZE = 1024 * 1024
_FETCHABLE_STATES = ("DONE", "FAILED", "STOPPED")


def _validate_job_name(job: str) -> None:
    if not isinstance(job, str):
        raise ExprunError("INPUT_INVALID", detail={"field": "job"})
    try:
        job.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ExprunError("INPUT_INVALID", detail={"field": "job"}) from exc
    if _JOB_RE.fullmatch(job) is None:
        raise ExprunError("INPUT_INVALID", detail={"field": "job"})


def _prepare_dest(dest: pathlib.Path | str) -> tuple[pathlib.Path, str]:
    raw = os.fspath(dest)
    if not isinstance(raw, str) or not raw:
        raise ExprunError("INPUT_INVALID", detail={"field": "dest"})
    try:
        raw.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ExprunError("INPUT_INVALID", detail={"field": "dest"}) from exc

    dest_path = pathlib.Path(raw)
    if dest_path.exists() or dest_path.is_symlink():
        if not dest_path.is_dir():
            raise ExprunError(
                "INPUT_INVALID",
                detail={"field": "dest", "reason": "not_a_directory"},
            )
    else:
        try:
            dest_path.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ExprunError(
                "INPUT_INVALID",
                detail={"field": "dest", "reason": "cannot_create"},
            ) from exc

    dest_realpath = os.path.realpath(dest_path)
    return pathlib.Path(dest_realpath), dest_realpath


def _safe_path_repr(path: object) -> str:
    if not isinstance(path, str):
        return "<invalid>"
    try:
        path.encode("utf-8")
    except UnicodeEncodeError:
        return "<invalid>"
    return path


def _resolve_remote_target(dest_real: pathlib.Path, rel_path: object, job: str) -> pathlib.Path:
    if not isinstance(rel_path, str) or not rel_path:
        raise ExprunError(
            "FETCH_FAILED",
            detail={"job": job, "path": "<invalid>", "reason": "unsafe_path"},
            retryable=False,
            action="ask_human",
        )
    try:
        rel_path.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ExprunError(
            "FETCH_FAILED",
            detail={"job": job, "path": "<invalid>", "reason": "unsafe_path"},
            retryable=False,
            action="ask_human",
        ) from exc

    if "\x00" in rel_path or "\\" in rel_path or rel_path.startswith("/"):
        raise ExprunError(
            "FETCH_FAILED",
            detail={"job": job, "path": _safe_path_repr(rel_path), "reason": "unsafe_path"},
            retryable=False,
            action="ask_human",
        )

    pure = pathlib.PurePosixPath(rel_path)
    if pure.is_absolute() or ".." in pure.parts:
        raise ExprunError(
            "FETCH_FAILED",
            detail={"job": job, "path": rel_path, "reason": "unsafe_path"},
            retryable=False,
            action="ask_human",
        )

    target = (dest_real / pure).resolve()
    if not target.is_relative_to(dest_real) or target == dest_real:
        raise ExprunError(
            "FETCH_FAILED",
            detail={"job": job, "path": rel_path, "reason": "unsafe_path"},
            retryable=False,
            action="ask_human",
        )
    return target


def _fetch_detail(job: str, fetch_data: dict, dest_realpath: str) -> dict:
    files = fetch_data.get("files", [])
    done_files = sum(1 for item in files if item.get("complete"))
    total_files = len(files)
    done_bytes = sum(int(item.get("done_bytes", 0)) for item in files)
    total_bytes = sum(int(item.get("size", 0)) for item in files)
    return {
        "job": job,
        "done_files": done_files,
        "total_files": total_files,
        "done_bytes": done_bytes,
        "total_bytes": total_bytes,
        "dest": dest_realpath,
    }


def _init_fetch_state(
    plat,
    remote_id: str,
    dest_real: pathlib.Path,
    dest_realpath: str,
    job: str,
) -> dict:
    outputs = plat.list_outputs(remote_id)
    files: list[dict] = []
    for item in outputs:
        rel_path = item.get("path")
        _resolve_remote_target(dest_real, rel_path, job)
        size = int(item.get("size", 0))
        if size < 0:
            raise ExprunError(
                "FETCH_FAILED",
                detail={"job": job, "path": rel_path, "reason": "invalid_size"},
                retryable=False,
                action="ask_human",
            )
        files.append(
            {
                "path": rel_path,
                "size": size,
                "sha256": item.get("sha256"),
                "done_bytes": 0,
                "complete": False,
            }
        )
    return {
        "dest_realpath": dest_realpath,
        "files": files,
        "complete": False,
    }


def _prepare_part_file(part_path: pathlib.Path, done_bytes: int) -> int:
    part_path.parent.mkdir(parents=True, exist_ok=True)
    if not part_path.exists():
        return 0
    actual_size = part_path.stat().st_size
    if actual_size > done_bytes:
        with open(part_path, "r+b") as f:
            f.truncate(done_bytes)
        return done_bytes
    return actual_size


def _reset_file_progress(
    part_path: pathlib.Path,
    file_entry: dict,
    fetch_json_path: pathlib.Path,
    fetch_data: dict,
) -> None:
    part_path.unlink(missing_ok=True)
    file_entry["done_bytes"] = 0
    file_entry["complete"] = False
    state.atomic_write_json(fetch_json_path, fetch_data)


def fetch_job(
    state_dir: pathlib.Path,
    job: str,
    dest: pathlib.Path,
    budget_seconds: float = float(config.FETCH_SEGMENT_SECONDS),
    clock: Callable[[], float] = time.monotonic,
) -> dict:
    """分段取回远端运行产出（1 MiB 分块、支持断点续传与校验）。"""
    _validate_job_name(job)
    dest_real, dest_realpath = _prepare_dest(dest)
    state_path = pathlib.Path(state_dir)

    with state.job_lock(state_path, job):
        record = state.load_job(state_path, job)
        job_state = str(record.get("state", ""))
        remote_id = record.get("remote_id")
        if job_state not in _FETCHABLE_STATES or not remote_id:
            raise ExprunError(
                "JOB_STATE_CONFLICT",
                detail={"job": job, "state": job_state, "remote_id": remote_id},
            )

        fetch_json_path = state_path / "jobs" / job / "fetch.json"
        fetch_data = state.read_json(fetch_json_path, default=None)
        if fetch_data is not None:
            if not isinstance(fetch_data, dict):
                raise ExprunError("INTERNAL", detail={"error": "TypeError"})
            recorded_dest = fetch_data.get("dest_realpath")
            if recorded_dest != dest_realpath:
                raise ExprunError(
                    "JOB_STATE_CONFLICT",
                    detail={
                        "job": job,
                        "reason": "dest_mismatch",
                        "dest": dest_realpath,
                        "recorded_dest": recorded_dest,
                    },
                )

        if bool(record.get("fetched", False)):
            detail = (
                _fetch_detail(job, fetch_data, dest_realpath)
                if fetch_data is not None
                else {
                    "job": job,
                    "done_files": 0,
                    "total_files": 0,
                    "done_bytes": 0,
                    "total_bytes": 0,
                    "dest": dest_realpath,
                }
            )
            return make_result("OK", detail=detail)

        plat = get_platform(str(record.get("platform") or ""), state_path)
        if fetch_data is None:
            fetch_data = _init_fetch_state(
                plat, str(remote_id), dest_real, dest_realpath, job
            )
            state.atomic_write_json(fetch_json_path, fetch_data)

        start = clock()
        files: list[dict] = fetch_data["files"]

        for file_entry in files:
            if file_entry.get("complete"):
                continue

            rel_path = file_entry["path"]
            target_path = _resolve_remote_target(dest_real, rel_path, job)
            size = int(file_entry["size"])

            if size == 0:
                target_path.parent.mkdir(parents=True, exist_ok=True)
                target_path.write_bytes(b"")
                file_entry["done_bytes"] = 0
                file_entry["complete"] = True
                state.atomic_write_json(fetch_json_path, fetch_data)
                continue

            part_path = target_path.with_name(target_path.name + ".part")
            done_bytes = _prepare_part_file(part_path, int(file_entry.get("done_bytes", 0)))
            file_entry["done_bytes"] = done_bytes

            while done_bytes < size:
                to_read = min(_CHUNK_SIZE, size - done_bytes)
                chunk = plat.read_output(str(remote_id), rel_path, done_bytes, to_read)
                if not chunk:
                    _reset_file_progress(part_path, file_entry, fetch_json_path, fetch_data)
                    raise ExprunError(
                        "FETCH_FAILED",
                        detail={"job": job, "path": rel_path, "reason": "short_read"},
                        retryable=True,
                    )

                with open(part_path, "ab") as f:
                    f.write(chunk)

                done_bytes += len(chunk)
                file_entry["done_bytes"] = done_bytes
                state.atomic_write_json(fetch_json_path, fetch_data)

                if done_bytes < size and (clock() - start) >= budget_seconds:
                    return make_result(
                        "PARTIAL",
                        detail=_fetch_detail(job, fetch_data, dest_realpath),
                        retryable=True,
                        action="fetch",
                    )

            actual_size = part_path.stat().st_size if part_path.exists() else -1
            expected_sha = file_entry.get("sha256")
            size_ok = actual_size == size
            sha_ok = expected_sha is None or state.sha256_file(part_path) == expected_sha
            if not size_ok or not sha_ok:
                _reset_file_progress(part_path, file_entry, fetch_json_path, fetch_data)
                raise ExprunError(
                    "FETCH_FAILED",
                    detail={"job": job, "path": rel_path, "reason": "checksum_mismatch"},
                    retryable=True,
                )

            os.replace(part_path, target_path)
            file_entry["complete"] = True
            state.atomic_write_json(fetch_json_path, fetch_data)

            has_remaining = any(not item.get("complete") for item in files)
            if has_remaining and (clock() - start) >= budget_seconds:
                return make_result(
                    "PARTIAL",
                    detail=_fetch_detail(job, fetch_data, dest_realpath),
                    retryable=True,
                    action="fetch",
                )

        fetch_data["complete"] = True
        state.atomic_write_json(fetch_json_path, fetch_data)

        updated = dict(record)
        updated["fetched"] = True
        state.save_job(state_path, job, updated)
        return make_result("OK", detail=_fetch_detail(job, fetch_data, dest_realpath))


def fetch_handler(args: argparse.Namespace) -> dict:
    """fetch 子命令处理器。"""
    budget_seconds = float(args.budget_seconds)
    if not math.isfinite(budget_seconds) or budget_seconds < 1 or budget_seconds > 90:
        raise ExprunError(
            "USAGE",
            detail={"field": "budget_seconds", "value": args.budget_seconds},
        )
    return fetch_job(
        args.state_dir,
        args.job,
        pathlib.Path(args.dest),
        budget_seconds=budget_seconds,
        clock=time.monotonic,
    )


def add_parser(subparsers: argparse._SubParsersAction) -> None:
    """向 cli 注册 fetch 子命令。"""
    p_fetch = subparsers.add_parser("fetch", help="分段取回远端运行产出（支持续传与校验）")
    p_fetch.add_argument("--job", required=True, help="任务 ID")
    p_fetch.add_argument("--dest", required=True, help="本地输出目录")
    p_fetch.add_argument(
        "--budget-seconds",
        type=float,
        default=float(config.FETCH_SEGMENT_SECONDS),
        help="单次调用最大工作秒数（1..90，默认 90）",
    )
    p_fetch.set_defaults(handler=fetch_handler)
