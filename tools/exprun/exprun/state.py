"""state-dir 文件锁、原子写、JSON 读取与文件哈希。"""

from __future__ import annotations

import contextlib
import datetime
import errno
import fcntl
import hashlib
import json
import os
import pathlib
import tempfile
import time
from collections.abc import Iterator

from exprun.config import LOCK_TIMEOUT_SECONDS
from exprun.errors import ExprunError

JOB_STATES: tuple[str, ...] = (
    "NEW",
    "CONFIRMED",
    "SUBMITTING",
    "SUBMIT_FAILED",
    "RUNNING",
    "DONE",
    "FAILED",
    "STOPPED",
)


def atomic_write_bytes(path: pathlib.Path, data: bytes) -> None:
    """将原始字节原子写入目标路径（同目录临时文件 + fsync + os.replace）。"""
    if not isinstance(data, bytes):
        raise ExprunError(
            "INPUT_INVALID",
            detail={"field": "data", "expected": "bytes", "actual": type(data).__name__},
        )

    target = pathlib.Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.",
        suffix=".tmp",
        dir=str(target.parent),
    )
    tmp_path = pathlib.Path(tmp_name)
    try:
        try:
            view = memoryview(data)
            written = 0
            while written < len(data):
                written += os.write(fd, view[written:])
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp_path, target)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def atomic_write_json(path: pathlib.Path, obj: object) -> None:
    """将对象序列化为 UTF-8 JSON（ensure_ascii=True）后原子写入目标路径。"""
    try:
        encoded = json.dumps(obj, ensure_ascii=True).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ExprunError("INPUT_INVALID", detail={"error": type(exc).__name__}) from exc

    atomic_write_bytes(path, encoded)


def read_json(path: pathlib.Path, default: object = None) -> object:
    """读取并解析 JSON 文件；文件不存在时返回 default。"""
    target = pathlib.Path(path)
    try:
        raw = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        return default
    except UnicodeDecodeError as exc:
        raise ExprunError("INTERNAL", detail={"error": type(exc).__name__}) from exc

    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ExprunError("INTERNAL", detail={"error": type(exc).__name__}) from exc


def _now_iso() -> str:
    """当前 UTC 时间，秒精度，Z 结尾。"""
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _job_path(state_dir: pathlib.Path, job: str) -> pathlib.Path:
    return pathlib.Path(state_dir) / "jobs" / job / "job.json"


def load_job(state_dir: pathlib.Path, job: str) -> dict:
    """读取 jobs/<job>/job.json 并返回 job 记录；不加锁。"""
    path = _job_path(state_dir, job)
    if not path.exists():
        raise ExprunError("JOB_NOT_FOUND", detail={"job": job})

    record = read_json(path)
    if not isinstance(record, dict):
        raise ExprunError("INTERNAL", detail={"error": "TypeError"})
    return record


def save_job(state_dir: pathlib.Path, job: str, record: dict) -> None:
    """原子写入 jobs/<job>/job.json，刷新 updated，首次写入补 created。

    调用方必须已持有该 job 的 job_lock；本函数不加锁。
    """
    state = record.get("state") if isinstance(record, dict) else None
    if not isinstance(state, str) or state not in JOB_STATES:
        raise ExprunError("INTERNAL", detail={"error": "ValueError"})

    path = _job_path(state_dir, job)
    now = _now_iso()
    existing = read_json(path)
    existing_created = existing.get("created") if isinstance(existing, dict) else None

    out = dict(record)
    out["created"] = existing_created or out.get("created") or now
    out["updated"] = now
    atomic_write_json(path, out)


@contextlib.contextmanager
def _file_lock(lock_path: pathlib.Path, timeout: float, detail: dict) -> Iterator[None]:
    """对指定锁文件加独占 flock；每次进入新开 fd，退出时释放并关闭。"""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + max(0.0, float(timeout))
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o666)
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN):
                    raise
                if time.monotonic() >= deadline:
                    raise ExprunError("LOCK_BUSY", detail=detail, retryable=True) from exc
                time.sleep(min(0.01, max(0.001, deadline - time.monotonic())))
    except BaseException:
        os.close(fd)
        raise

    try:
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def job_lock(
    state_dir: pathlib.Path,
    job: str,
    timeout: float = LOCK_TIMEOUT_SECONDS,
) -> contextlib.AbstractContextManager[None]:
    """对 <state_dir>/jobs/<job>/lock 加独占文件锁（不可重入）。"""
    lock_path = pathlib.Path(state_dir) / "jobs" / job / "lock"
    return _file_lock(lock_path, timeout, {"lock": "job", "job": job})


def ledger_lock(
    state_dir: pathlib.Path,
    timeout: float = LOCK_TIMEOUT_SECONDS,
) -> contextlib.AbstractContextManager[None]:
    """对 <state_dir>/ledger.lock 加独占文件锁（不可重入）。"""
    lock_path = pathlib.Path(state_dir) / "ledger.lock"
    return _file_lock(lock_path, timeout, {"lock": "ledger"})


def sha256_file(path: pathlib.Path) -> str:
    """分块读取文件，返回 64 位小写十六进制 sha256。"""
    target = pathlib.Path(path)
    h = hashlib.sha256()
    try:
        with open(target, "rb") as f:
            while chunk := f.read(65536):
                h.update(chunk)
    except (OSError, UnicodeError) as exc:
        raise ExprunError("INPUT_INVALID", detail={"path": str(path)}) from exc
    return h.hexdigest()
