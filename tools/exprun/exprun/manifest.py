"""上传清单生成（manifest build）：目录遍历、符号链接/realpath 校验、归档成员扫描与落盘。"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import lzma
import os
import pathlib
import re
import tarfile
import zipfile
import zlib
from dataclasses import dataclass, field

from exprun.errors import ExprunError
from exprun.result import make_result
from exprun.rules import CONTROLLED, FORBIDDEN, OK, classify
from exprun.state import (
    _now_iso,
    atomic_write_json,
    job_lock,
    load_job,
    read_json,
    save_job,
    sha256_file,
)

_JOB_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{2,63}$")
_HEX64_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_MAX_HITS = 50

_ZIP_EXTS = (".zip",)
_TAR_EXTS = (".tar.gz", ".tar.bz2", ".tar.xz", ".tgz", ".tar")

_ZIP_MAGICS = (b"PK\x03\x04", b"PK\x05\x06")
_TAR_MAGIC = b"ustar"
_TAR_MAGIC_OFFSET = 257
_COMPRESSED_MAGICS = (b"\x1f\x8b", b"BZh", b"\xfd7zXZ\x00")


@dataclass
class _ScanResult:
    """目录扫描聚合结果，按错误优先级统一汇报。"""

    input_invalid: dict | None = None
    escape_hits: list[dict[str, str]] = field(default_factory=list)
    forbidden_hits: list[dict[str, str | None]] = field(default_factory=list)
    archive_unreadable_hits: list[dict[str, str]] = field(default_factory=list)
    holdout_hits: list[dict[str, str | None]] = field(default_factory=list)
    candidate_files: list[tuple[str, str]] = field(default_factory=list)


def _check_encodable_str(value: str, field_name: str) -> None:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ExprunError("INPUT_INVALID", {"field": field_name}) from exc


def _is_within_root(target_realpath: str, root_realpath: str) -> bool:
    return pathlib.Path(target_realpath).is_relative_to(root_realpath)


def _rel_posix(target_realpath: str, root_realpath: str) -> str:
    rel = pathlib.Path(target_realpath).relative_to(root_realpath)
    posix = rel.as_posix()
    return "" if posix == "." else posix


def _combine_severity(rel_path: str, target_rel: str) -> str:
    c1 = classify(rel_path)
    c2 = classify(target_rel) if target_rel else OK
    if c1 == FORBIDDEN or c2 == FORBIDDEN:
        return FORBIDDEN
    if c1 == CONTROLLED or c2 == CONTROLLED:
        return CONTROLLED
    return OK


def _record_rule_hit(
    scan: _ScanResult,
    rel_path: str,
    member: str | None,
    severity: str,
    allow_holdout: bool,
) -> bool:
    """若命中规则则记入对应列表并返回 True（表示已命中，不得再打开内容）。"""
    if severity == FORBIDDEN:
        scan.forbidden_hits.append({"path": rel_path, "member": member, "rule": FORBIDDEN})
        return True
    if severity == CONTROLLED and not allow_holdout:
        scan.holdout_hits.append({"path": rel_path, "member": member, "rule": CONTROLLED})
        return True
    return False


def _read_magic(fs_path: str, size: int = 264) -> bytes:
    with open(fs_path, "rb") as f:
        return f.read(size)


def _scan_zip(fs_path: str, rel_path: str, allow_holdout: bool, scan: _ScanResult) -> None:
    try:
        with zipfile.ZipFile(fs_path, "r") as zf:
            for info in zf.infolist():
                if info.flag_bits & 0x1:
                    scan.archive_unreadable_hits.append({"path": rel_path})
                    return
                severity = classify(info.filename)
                _record_rule_hit(scan, rel_path, info.filename, severity, allow_holdout)
    except (zipfile.BadZipFile, EOFError, OSError, zlib.error, RuntimeError):
        scan.archive_unreadable_hits.append({"path": rel_path})


def _scan_tar(fs_path: str, rel_path: str, allow_holdout: bool, scan: _ScanResult) -> bool:
    """按 tar（含压缩 tar）扫描成员；成功返回 True，失败返回 False。"""
    try:
        with tarfile.open(fs_path, "r:*") as tf:
            for member in tf.getmembers():
                severity = classify(member.name)
                _record_rule_hit(scan, rel_path, member.name, severity, allow_holdout)
        return True
    except (
        tarfile.TarError,
        EOFError,
        OSError,
        zlib.error,
        gzip.BadGzipFile,
        lzma.LZMAError,
    ):
        return False


def _inspect_archive_if_needed(
    fs_path: str,
    rel_path: str,
    allow_holdout: bool,
    scan: _ScanResult,
) -> None:
    lower_name = os.path.basename(rel_path).lower()
    is_zip_ext = lower_name.endswith(_ZIP_EXTS)
    is_tar_ext = lower_name.endswith(_TAR_EXTS)

    try:
        header = _read_magic(fs_path)
    except OSError:
        if is_zip_ext or is_tar_ext:
            scan.archive_unreadable_hits.append({"path": rel_path})
        return

    has_zip_magic = any(header.startswith(m) for m in _ZIP_MAGICS)
    has_tar_magic = (
        len(header) >= _TAR_MAGIC_OFFSET + len(_TAR_MAGIC)
        and header[_TAR_MAGIC_OFFSET : _TAR_MAGIC_OFFSET + len(_TAR_MAGIC)] == _TAR_MAGIC
    )

    if is_zip_ext or has_zip_magic:
        _scan_zip(fs_path, rel_path, allow_holdout, scan)
        return

    if is_tar_ext or has_tar_magic:
        if not _scan_tar(fs_path, rel_path, allow_holdout, scan):
            scan.archive_unreadable_hits.append({"path": rel_path})
        return

    if any(header.startswith(m) for m in _COMPRESSED_MAGICS):
        # 扩展名未命中但为 gzip/bzip2/xz 魔数：尝试按压缩 tar 打开，失败则当普通文件
        _scan_tar(fs_path, rel_path, allow_holdout, scan)


def _scan_dir(
    dir_fs_path: str,
    cur_rel: str,
    root_realpath: str,
    ancestors: frozenset[tuple[int, int]],
    allow_holdout: bool,
    scan: _ScanResult,
) -> None:
    with os.scandir(dir_fs_path) as it:
        entries = sorted(it, key=lambda e: e.name)

    for entry in entries:
        rel_path = f"{cur_rel}/{entry.name}" if cur_rel else entry.name
        try:
            entry.name.encode("utf-8")
        except UnicodeEncodeError:
            if scan.input_invalid is None:
                scan.input_invalid = {"path": rel_path, "reason": "unencodable_filename"}
            continue

        if entry.is_symlink():
            target_realpath = os.path.realpath(entry.path)
            if not _is_within_root(target_realpath, root_realpath):
                scan.escape_hits.append({"path": rel_path, "target": target_realpath})
                continue
            if not os.path.exists(entry.path):
                if scan.input_invalid is None:
                    scan.input_invalid = {"path": rel_path, "reason": "dangling_symlink"}
                continue
            target_rel = _rel_posix(target_realpath, root_realpath)
            if os.path.isdir(entry.path):
                st = os.stat(entry.path)
                dir_id = (st.st_dev, st.st_ino)
                if dir_id in ancestors:
                    continue
                _scan_dir(
                    entry.path,
                    rel_path,
                    root_realpath,
                    ancestors | {dir_id},
                    allow_holdout,
                    scan,
                )
            elif os.path.isfile(entry.path):
                severity = _combine_severity(rel_path, target_rel)
                if not _record_rule_hit(scan, rel_path, None, severity, allow_holdout):
                    _inspect_archive_if_needed(entry.path, rel_path, allow_holdout, scan)
                    scan.candidate_files.append((rel_path, entry.path))
            continue

        if entry.is_dir(follow_symlinks=False):
            st = entry.stat(follow_symlinks=False)
            dir_id = (st.st_dev, st.st_ino)
            if dir_id in ancestors:
                continue
            _scan_dir(
                entry.path,
                rel_path,
                root_realpath,
                ancestors | {dir_id},
                allow_holdout,
                scan,
            )
        elif entry.is_file(follow_symlinks=False):
            target_realpath = os.path.realpath(entry.path)
            if not _is_within_root(target_realpath, root_realpath):
                scan.escape_hits.append({"path": rel_path, "target": target_realpath})
                continue
            target_rel = _rel_posix(target_realpath, root_realpath)
            severity = _combine_severity(rel_path, target_rel)
            if not _record_rule_hit(scan, rel_path, None, severity, allow_holdout):
                _inspect_archive_if_needed(entry.path, rel_path, allow_holdout, scan)
                scan.candidate_files.append((rel_path, entry.path))


def _raise_scan_errors(scan: _ScanResult) -> None:
    if scan.input_invalid is not None:
        raise ExprunError("INPUT_INVALID", scan.input_invalid)

    for code, hits in (
        ("MANIFEST_PATH_ESCAPE", scan.escape_hits),
        ("MANIFEST_FORBIDDEN", scan.forbidden_hits),
        ("MANIFEST_ARCHIVE_UNREADABLE", scan.archive_unreadable_hits),
        ("MANIFEST_HOLDOUT_BLOCKED", scan.holdout_hits),
    ):
        if hits:
            detail: dict = {"hits": hits[:_MAX_HITS]}
            if len(hits) > _MAX_HITS:
                detail["truncated"] = True
            raise ExprunError(code, detail)


def scan_root(root_realpath: str, allow_holdout: bool) -> list[tuple[str, str]]:
    """扫描 root_realpath 下所有文件，校验规则/符号链接/归档后返回 (rel_path, fs_path) 列表。"""
    root_stat = os.stat(root_realpath)
    ancestors = frozenset({(root_stat.st_dev, root_stat.st_ino)})
    scan = _ScanResult()
    _scan_dir(root_realpath, "", root_realpath, ancestors, allow_holdout, scan)
    _raise_scan_errors(scan)
    return sorted(scan.candidate_files, key=lambda item: item[0])


def compute_manifest_sha256(files: list[dict]) -> str:
    """计算 files 数组的规范 JSON（sort_keys、紧凑分隔符、UTF-8）的 sha256。"""
    canonical = json_canonical(files)
    return hashlib.sha256(canonical).hexdigest()


def json_canonical(files: list[dict]) -> bytes:
    return json.dumps(
        files,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")


def _validate_build_inputs(
    job: str,
    root: pathlib.Path | str,
    allow_holdout: bool,
    prereg: pathlib.Path | str | None,
    prereg_sha256: str | None,
) -> tuple[pathlib.Path, str | None, str | None]:
    _check_encodable_str(job, "job")
    if _JOB_RE.fullmatch(job) is None:
        raise ExprunError("INPUT_INVALID", {"field": "job"})

    root_str = os.fspath(root)
    _check_encodable_str(root_str, "root")
    root_path = pathlib.Path(root_str)
    if not root_path.exists() or not root_path.is_dir():
        raise ExprunError("INPUT_INVALID", {"field": "root"})

    prereg_str: str | None = None
    if prereg is not None:
        prereg_str = os.fspath(prereg)
        _check_encodable_str(prereg_str, "prereg")

    norm_sha: str | None = None
    if prereg_sha256 is not None:
        _check_encodable_str(prereg_sha256, "prereg_sha256")
        if _HEX64_RE.fullmatch(prereg_sha256) is None:
            raise ExprunError("INPUT_INVALID", {"field": "prereg_sha256"})
        norm_sha = prereg_sha256.lower()

    has_any = allow_holdout or (prereg_str is not None) or (norm_sha is not None)
    has_all = allow_holdout and (prereg_str is not None) and (norm_sha is not None)
    if has_any and not has_all:
        missing = []
        if not allow_holdout:
            missing.append("--allow-holdout")
        if prereg_str is None:
            missing.append("--prereg")
        if norm_sha is None:
            missing.append("--prereg-sha256")
        raise ExprunError("PREREG_REQUIRED", {"missing": missing}, action="fix_input")

    return root_path, prereg_str, norm_sha


def _verify_prereg_file(prereg_str: str, expected_sha: str) -> str:
    prereg_path = pathlib.Path(prereg_str)
    if not prereg_path.is_file():
        raise ExprunError("PREREG_SHA_MISMATCH", {"prereg": prereg_str})
    try:
        actual_sha = sha256_file(prereg_path)
    except ExprunError as exc:
        raise ExprunError("PREREG_SHA_MISMATCH", {"prereg": prereg_str}) from exc
    if actual_sha != expected_sha:
        raise ExprunError("PREREG_SHA_MISMATCH", {"prereg": prereg_str})
    return os.path.realpath(prereg_path)


def build_manifest(
    state_dir: pathlib.Path,
    job: str,
    root: pathlib.Path | str,
    allow_holdout: bool = False,
    prereg: pathlib.Path | str | None = None,
    prereg_sha256: str | None = None,
) -> dict:
    """扫描 root 生成上传清单并写 manifest.json；job 不存在时创建 state=NEW 的 job 记录。"""
    root_path, prereg_str, norm_sha = _validate_build_inputs(
        job, root, allow_holdout, prereg, prereg_sha256
    )
    root_realpath = os.path.realpath(root_path)
    state_path = pathlib.Path(state_dir)

    with job_lock(state_path, job):
        existing_job: dict | None = None
        try:
            existing_job = load_job(state_path, job)
        except ExprunError as exc:
            if exc.code != "JOB_NOT_FOUND":
                raise

        if existing_job is not None and existing_job.get("state") not in ("NEW", "STOPPED"):
            raise ExprunError(
                "JOB_STATE_CONFLICT",
                {"job": job, "state": existing_job.get("state")},
            )

        prereg_realpath: str | None = None
        if allow_holdout:
            assert prereg_str is not None and norm_sha is not None
            prereg_realpath = _verify_prereg_file(prereg_str, norm_sha)

        candidates = scan_root(root_realpath, allow_holdout)
        files_list: list[dict] = []
        total_bytes = 0
        for rel_path, fs_path in candidates:
            size = os.path.getsize(fs_path)
            digest = sha256_file(pathlib.Path(fs_path))
            total_bytes += size
            files_list.append({"path": rel_path, "size": size, "sha256": digest})

        manifest_sha256 = compute_manifest_sha256(files_list)
        manifest_record = {
            "job": job,
            "root_realpath": root_realpath,
            "files": files_list,
            "manifest_sha256": manifest_sha256,
            "allow_holdout": bool(allow_holdout),
            "prereg_path": prereg_realpath if allow_holdout else None,
            "prereg_sha256": norm_sha if allow_holdout else None,
            "created": _now_iso(),
        }

        job_dir = state_path / "jobs" / job
        atomic_write_json(job_dir / "manifest.json", manifest_record)
        for old_file in ("preflight.json", "prereg_check.json"):
            (job_dir / old_file).unlink(missing_ok=True)

        if existing_job is None:
            save_job(
                state_path,
                job,
                {
                    "job": job,
                    "state": "NEW",
                    "attempt": 0,
                    "platform": None,
                    "remote_id": None,
                    "self_stop_requested": None,
                    "self_stop": None,
                    "fetched": False,
                },
            )

    return {
        "job": job,
        "manifest_sha256": manifest_sha256,
        "files": len(files_list),
        "bytes": total_bytes,
        "allow_holdout": bool(allow_holdout),
    }


def _escape_ascii_path(path: str) -> str:
    return json.dumps(path, ensure_ascii=True)[1:-1]


def verify_manifest(state_dir: pathlib.Path, job: str) -> dict:
    """只读复核 jobs/<job>/manifest.json：不加锁、不写文件，决不外抛 INPUT_INVALID。"""
    state_path = pathlib.Path(state_dir)
    manifest_path = state_path / "jobs" / job / "manifest.json"
    manifest_record = read_json(manifest_path)
    if manifest_record is None:
        raise ExprunError(
            "MANIFEST_MISMATCH",
            {"diff": {"added": [], "removed": [], "changed": []}},
        )
    if not isinstance(manifest_record, dict):
        raise ExprunError("INTERNAL", {"error": "TypeError"})

    allow_holdout = bool(manifest_record.get("allow_holdout", False))
    if allow_holdout:
        prereg_path = manifest_record.get("prereg_path")
        expected_prereg_sha = manifest_record.get("prereg_sha256")
        if not isinstance(prereg_path, str) or not isinstance(expected_prereg_sha, str):
            raise ExprunError("PREREG_SHA_MISMATCH", {"prereg": prereg_path})
        _verify_prereg_file(prereg_path, expected_prereg_sha)

    recorded_files_raw = manifest_record.get("files")
    if not isinstance(recorded_files_raw, list):
        recorded_files_raw = []
    recorded_map: dict[str, dict] = {
        item["path"]: item
        for item in recorded_files_raw
        if isinstance(item, dict) and isinstance(item.get("path"), str)
    }

    root_realpath = manifest_record.get("root_realpath")
    if not isinstance(root_realpath, str) or not root_realpath or not os.path.isdir(root_realpath):
        removed = sorted(recorded_map.keys())
        detail: dict = {
            "diff": {
                "added": [],
                "removed": removed[:_MAX_HITS],
                "changed": [],
            }
        }
        if len(removed) > _MAX_HITS:
            detail["truncated"] = True
        raise ExprunError("MANIFEST_MISMATCH", detail)

    try:
        candidates = scan_root(root_realpath, allow_holdout)
    except ExprunError as exc:
        if exc.code == "INPUT_INVALID":
            bad_path = exc.detail.get("path", "")
            escaped = _escape_ascii_path(bad_path) if isinstance(bad_path, str) else str(bad_path)
            raise ExprunError(
                "MANIFEST_MISMATCH",
                {"diff": {"added": [escaped], "removed": [], "changed": []}},
            ) from exc
        raise

    current_files: list[dict] = []
    current_map: dict[str, dict] = {}
    unreadable_paths: list[str] = []
    for rel_path, fs_path in candidates:
        try:
            size = os.path.getsize(fs_path)
            digest = sha256_file(pathlib.Path(fs_path))
        except (OSError, ExprunError):
            unreadable_paths.append(rel_path)
            continue
        entry = {"path": rel_path, "size": size, "sha256": digest}
        current_files.append(entry)
        current_map[rel_path] = entry

    current_manifest_sha256 = compute_manifest_sha256(current_files)
    added = sorted(p for p in current_map if p not in recorded_map)
    removed = sorted(p for p in recorded_map if p not in current_map)
    changed = sorted(
        p
        for p in current_map
        if p in recorded_map
        and (
            current_map[p]["sha256"] != recorded_map[p].get("sha256")
            or current_map[p]["size"] != recorded_map[p].get("size")
        )
    )
    for p in unreadable_paths:
        if p in recorded_map and p not in removed:
            removed.append(p)
        elif p not in recorded_map and p not in added:
            added.append(_escape_ascii_path(p))
    added.sort()
    removed.sort()

    if (
        current_manifest_sha256 != manifest_record.get("manifest_sha256")
        or added
        or removed
        or changed
    ):
        diff = {
            "added": added[:_MAX_HITS],
            "removed": removed[:_MAX_HITS],
            "changed": changed[:_MAX_HITS],
        }
        detail = {"diff": diff}
        if len(added) > _MAX_HITS or len(removed) > _MAX_HITS or len(changed) > _MAX_HITS:
            detail["truncated"] = True
        raise ExprunError("MANIFEST_MISMATCH", detail)

    return manifest_record


def _handle_build(args: argparse.Namespace) -> dict:
    detail = build_manifest(
        state_dir=args.state_dir,
        job=args.job,
        root=args.root,
        allow_holdout=bool(args.allow_holdout),
        prereg=args.prereg,
        prereg_sha256=args.prereg_sha256,
    )
    return make_result("OK", detail)


def _handle_verify(args: argparse.Namespace) -> dict:
    load_job(args.state_dir, args.job)
    record = verify_manifest(args.state_dir, args.job)
    files = record.get("files", [])
    total_bytes = sum(int(item.get("size", 0)) for item in files)
    return make_result(
        "OK",
        {
            "job": record.get("job", args.job),
            "manifest_sha256": record.get("manifest_sha256"),
            "files": len(files),
            "bytes": total_bytes,
            "allow_holdout": bool(record.get("allow_holdout", False)),
        },
    )


def add_parser(subparsers: argparse._SubParsersAction) -> None:
    """向 cli 注册 manifest 命令组及 build / verify 子命令。"""
    manifest_parser = subparsers.add_parser("manifest", help="上传清单管理")
    manifest_sub = manifest_parser.add_subparsers(dest="manifest_command", required=True)

    build_parser = manifest_sub.add_parser("build", help="生成上传清单")
    build_parser.add_argument("--job", required=True, help="任务 ID")
    build_parser.add_argument("--root", required=True, help="待上传根目录")
    build_parser.add_argument("--allow-holdout", action="store_true", default=False)
    build_parser.add_argument("--prereg", default=None, help="预注册文件路径")
    build_parser.add_argument("--prereg-sha256", default=None, help="预注册文件 SHA-256")
    build_parser.set_defaults(handler=_handle_build)

    verify_parser = manifest_sub.add_parser("verify", help="只读复核上传清单")
    verify_parser.add_argument("--job", required=True, help="任务 ID")
    verify_parser.set_defaults(handler=_handle_verify)
