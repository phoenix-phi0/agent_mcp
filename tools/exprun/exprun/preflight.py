"""preflight 子命令：job_spec 校验、清单复核、编译与 -B -I 顶层导入检查及原始字节落盘。"""

from __future__ import annotations

import argparse
import ast
import datetime
import json
import keyword
import pathlib
import platform
import subprocess
import sys

from exprun import cost
from exprun.errors import ExprunError
from exprun.jobspec import load_job_spec
from exprun.manifest import verify_manifest
from exprun.result import make_result
from exprun.state import (
    atomic_write_bytes,
    atomic_write_json,
    job_lock,
    load_job,
    read_json,
    sha256_file,
)

_MAX_ERRORS = 50
_SUBPROCESS_TIMEOUT = 120

_SUBPROCESS_RUNNER = r"""
import importlib
import importlib.abc
import importlib.machinery
import json
import sys
import types

class _StubValue:
    def __call__(self, *args, **kwargs):
        return _StubValue()
    def __getattr__(self, name):
        if name.startswith("__") and name.endswith("__"):
            raise AttributeError(name)
        return _StubValue()
    def __getitem__(self, key):
        return _StubValue()
    def __iter__(self):
        return iter(())
    def __bool__(self):
        return False
    def __mro_entries__(self, bases):
        return (object,)

class _StubModule(types.ModuleType):
    def __init__(self, name):
        super().__init__(name)
        self.__path__ = []
        self.__all__ = []
        self.__file__ = f"<stub:{name}>"
    def __getattr__(self, name):
        if name.startswith("__") and name.endswith("__"):
            raise AttributeError(name)
        val = _StubValue()
        setattr(self, name, val)
        return val

class _StubLoader(importlib.abc.Loader):
    def create_module(self, spec):
        return _StubModule(spec.name)
    def exec_module(self, module):
        pass

class _StubFinder(importlib.abc.MetaPathFinder):
    def __init__(self, stubbed):
        self._stubbed = tuple(stubbed)
        self._loader = _StubLoader()
    def find_spec(self, fullname, path, target=None):
        for root_pkg in self._stubbed:
            if fullname == root_pkg or fullname.startswith(root_pkg + "."):
                return importlib.machinery.ModuleSpec(
                    fullname, self._loader, is_package=True
                )
        return None

def main():
    payload = json.load(sys.stdin)
    root = payload["root"]
    stubbed = payload["stubbed"]
    checks = payload["checks"]

    sys.path.insert(0, root)
    if stubbed:
        finder = _StubFinder(stubbed)
        sys.meta_path.insert(0, finder)
        for pkg in stubbed:
            sys.modules[pkg] = _StubModule(pkg)

    errors = []
    for item in checks:
        if len(errors) >= 50:
            break
        kind = item["kind"]
        if kind == "module":
            target = item["target"]
            try:
                importlib.import_module(target)
            except Exception as exc:
                errors.append({"target": target, "message": f"{type(exc).__name__}: {exc}"})
        elif kind == "from_empty":
            base = item["base"]
            try:
                base_mod = importlib.import_module(base)
            except Exception as exc:
                errors.append({"target": base, "message": f"{type(exc).__name__}: {exc}"})
                continue
            for name in item["names"]:
                if len(errors) >= 50:
                    break
                if hasattr(base_mod, name):
                    continue
                sub_target = f"{base}.{name}"
                try:
                    importlib.import_module(sub_target)
                except Exception as exc:
                    errors.append({"target": sub_target, "message": f"{type(exc).__name__}: {exc}"})

    sys.stdout.write(json.dumps({"errors": errors[:50]}, ensure_ascii=True))
    sys.stdout.flush()

if __name__ == "__main__":
    main()
"""


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _reject_constant(name: str) -> None:
    raise ValueError(f"非法常量 {name}")


def _has_unencodable(value: object) -> bool:
    if isinstance(value, str):
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            return True
        return False
    if isinstance(value, dict):
        return any(_has_unencodable(k) or _has_unencodable(v) for k, v in value.items())
    if isinstance(value, list):
        return any(_has_unencodable(v) for v in value)
    return False


def _parse_stub_imports(raw: str | None) -> list[str]:
    if raw is None:
        return []
    parts = raw.split(",")
    if not parts or any(not p for p in parts):
        raise ExprunError("INPUT_INVALID", {"field": "stub_imports"})
    result: list[str] = []
    for p in parts:
        if not p.isidentifier() or keyword.iskeyword(p):
            raise ExprunError("INPUT_INVALID", {"field": "stub_imports", "value": p})
        if p not in result:
            result.append(p)
    return result


def _read_and_validate_env_file(path_str: str, env_kind: str) -> bytes:
    field = "lock" if env_kind == "lock" else "env_spec"
    path = pathlib.Path(path_str)
    if not path.is_file():
        raise ExprunError("INPUT_INVALID", {"field": field, "reason": "not_found"})
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ExprunError("INPUT_INVALID", {"field": field, "reason": "unreadable"}) from exc
    if not raw:
        raise ExprunError("INPUT_INVALID", {"field": field, "reason": "empty"})

    if env_kind == "env-spec":
        try:
            text = raw.decode("utf-8")
            obj = json.loads(text, parse_constant=_reject_constant)
        except (UnicodeDecodeError, ValueError, RecursionError) as exc:
            raise ExprunError("INPUT_INVALID", {"field": field, "reason": "invalid_json"}) from exc
        if _has_unencodable(obj) or not isinstance(obj, dict):
            raise ExprunError("INPUT_INVALID", {"field": field, "reason": "must_be_json_object"})
    return raw


def _compile_check(root_realpath: str, manifest_files: list[dict]) -> None:
    root = pathlib.Path(root_realpath)
    errors: list[dict[str, str]] = []
    for item in manifest_files:
        rel_path = item.get("path")
        if not isinstance(rel_path, str) or not rel_path.endswith(".py"):
            continue
        file_path = root / rel_path
        try:
            source = file_path.read_bytes()
            compile(source, rel_path, "exec", dont_inherit=True)
        except (SyntaxError, ValueError, OSError) as exc:
            errors.append({"target": rel_path, "message": f"{type(exc).__name__}: {exc}"})
            if len(errors) >= _MAX_ERRORS:
                break
    if errors:
        raise ExprunError("PREFLIGHT_FAILED", {"stage": "compile", "errors": errors})


def _is_stubbed(target: str, stubbed: list[str]) -> bool:
    return any(target == m or target.startswith(m + ".") for m in stubbed)


def _extract_import_checks(
    root_realpath: str,
    entry_rel: str,
    stubbed: list[str],
) -> tuple[list[dict], list[dict[str, str]]]:
    entry_path = pathlib.Path(root_realpath) / entry_rel
    source = entry_path.read_bytes()
    tree = ast.parse(source, filename=entry_rel)
    pkg_parts = entry_rel.split("/")[:-1]

    checks: list[dict] = []
    errors: list[dict[str, str]] = []

    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if not _is_stubbed(alias.name, stubbed):
                    checks.append({"kind": "module", "target": alias.name})
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                if node.module and not _is_stubbed(node.module, stubbed):
                    checks.append({"kind": "module", "target": node.module})
                continue

            if node.level > len(pkg_parts):
                dots = "." * node.level
                mod_part = node.module or ""
                errors.append(
                    {
                        "target": f"{dots}{mod_part}",
                        "message": "relative import beyond top-level package",
                    }
                )
                continue

            base_parts = pkg_parts[: len(pkg_parts) - (node.level - 1)]
            base = ".".join(base_parts)
            if node.module:
                target = f"{base}.{node.module}" if base else node.module
                if not _is_stubbed(target, stubbed):
                    checks.append({"kind": "module", "target": target})
            else:
                if not _is_stubbed(base, stubbed):
                    names = [a.name for a in node.names if a.name != "*"]
                    checks.append({"kind": "from_empty", "base": base, "names": names})

    return checks, errors[:_MAX_ERRORS]


def _run_import_subprocess(
    root_realpath: str,
    checks: list[dict],
    stubbed: list[str],
    entry_rel: str,
) -> list[dict[str, str]]:
    payload = {"root": root_realpath, "stubbed": stubbed, "checks": checks}
    try:
        proc = subprocess.run(
            [sys.executable, "-B", "-I", "-c", _SUBPROCESS_RUNNER],
            input=json.dumps(payload, ensure_ascii=True),
            text=True,
            capture_output=True,
            cwd=root_realpath,
            timeout=_SUBPROCESS_TIMEOUT,
        )
    except subprocess.TimeoutExpired as exc:
        raise ExprunError(
            "PREFLIGHT_FAILED",
            {
                "stage": "timeout",
                "errors": [
                    {
                        "target": entry_rel,
                        "message": f"import check timed out after {_SUBPROCESS_TIMEOUT}s",
                    }
                ],
            },
        ) from exc

    if proc.returncode != 0:
        msg = (proc.stderr or proc.stdout or f"subprocess exited {proc.returncode}").strip()
        return [{"target": entry_rel, "message": msg[:500]}]

    try:
        data = json.loads(proc.stdout)
        raw_errors = data.get("errors", [])
    except ValueError as exc:
        return [{"target": entry_rel, "message": f"invalid subprocess output: {exc}"}]

    return [
        {"target": str(e.get("target", entry_rel)), "message": str(e.get("message", ""))}
        for e in raw_errors[:_MAX_ERRORS]
    ]


def run_preflight(
    state_dir: pathlib.Path,
    job: str,
    job_spec_file: str,
    lock_file: str | None,
    env_spec_file: str | None,
    stub_imports_raw: str | None = None,
) -> dict:
    """执行 preflight 检查并落盘副本与 preflight.json。"""
    if (lock_file is None) == (env_spec_file is None):
        raise ExprunError("USAGE", {"message": "must provide exactly one of --lock or --env-spec"})

    stubbed = _parse_stub_imports(stub_imports_raw)
    env_kind = "lock" if lock_file is not None else "env-spec"
    env_path_str = lock_file if lock_file is not None else str(env_spec_file)
    env_raw = _read_and_validate_env_file(env_path_str, env_kind)

    job_dir = pathlib.Path(state_dir) / "jobs" / job
    preflight_path = job_dir / "preflight.json"

    with job_lock(state_dir, job):
        job_record = load_job(state_dir, job)
        state = job_record.get("state")
        if state not in ("NEW", "STOPPED"):
            raise ExprunError(
                "JOB_STATE_CONFLICT",
                {"job": job, "state": state, "allowed": ["NEW", "STOPPED"]},
            )

        try:
            manifest_record = verify_manifest(state_dir, job)
            job_spec_path = pathlib.Path(job_spec_file)
            spec = load_job_spec(job_spec_path)

            if spec["job"] != job:
                raise ExprunError(
                    "SPEC_INVALID",
                    {"errors": [f"job_spec.job ({spec['job']!r}) 与 --job ({job!r}) 不一致"]},
                )

            # 费用兜底：算不出单价（PRICE_UNKNOWN）或价格/GPU 字段不合法（SPEC_INVALID）就拒绝。
            cost.price_cny_per_hour(spec)

            manifest_files = manifest_record.get("files", [])
            manifest_paths = {
                item["path"] for item in manifest_files if isinstance(item, dict) and "path" in item
            }
            entry_rel = spec["entry"]
            if entry_rel not in manifest_paths:
                raise ExprunError(
                    "SPEC_INVALID",
                    {"errors": [f"entry {entry_rel!r} 不在 manifest 清单内"]},
                )

            root_realpath = str(manifest_record["root_realpath"])
            _compile_check(root_realpath, manifest_files)

            checks, import_errors = _extract_import_checks(root_realpath, entry_rel, stubbed)
            if not import_errors:
                import_errors = _run_import_subprocess(root_realpath, checks, stubbed, entry_rel)
            if import_errors:
                raise ExprunError(
                    "PREFLIGHT_FAILED",
                    {"stage": "import", "errors": import_errors[:_MAX_ERRORS]},
                )

            job_spec_raw = job_spec_path.read_bytes()
        except ExprunError:
            preflight_path.unlink(missing_ok=True)
            raise

        job_spec_copy = job_dir / "job_spec.json"
        env_copy = job_dir / "env_file"
        atomic_write_bytes(job_spec_copy, job_spec_raw)
        atomic_write_bytes(env_copy, env_raw)

        manifest_sha256 = str(manifest_record["manifest_sha256"])
        job_spec_sha256 = sha256_file(job_spec_copy)
        env_sha256 = sha256_file(env_copy)

        record = {
            "job": job,
            "manifest_sha256": manifest_sha256,
            "job_spec_sha256": job_spec_sha256,
            "env_sha256": env_sha256,
            "env_kind": env_kind,
            "stubbed": stubbed,
            "python": platform.python_version(),
            "created": _now_iso(),
        }
        atomic_write_json(preflight_path, record)

    return {
        "job": job,
        "manifest_sha256": manifest_sha256,
        "job_spec_sha256": job_spec_sha256,
        "env_sha256": env_sha256,
        "env_kind": env_kind,
        "stubbed": stubbed,
    }


def _safe_sha256_file(path: pathlib.Path) -> str | None:
    """计算文件 sha256；缺失或不可读时返回 None，不外抛 INPUT_INVALID。"""
    if not path.is_file():
        return None
    try:
        return sha256_file(path)
    except ExprunError:
        return None


def check_bindings(state_dir: pathlib.Path, job: str) -> dict:
    """只读、无锁复核 manifest、preflight（三个 sha256 绑定）与 prereg_check 要求。"""
    state_path = pathlib.Path(state_dir)
    manifest_record = verify_manifest(state_path, job)

    job_dir = state_path / "jobs" / job
    preflight_path = job_dir / "preflight.json"
    preflight_record = read_json(preflight_path)
    if preflight_record is None:
        raise ExprunError("PREFLIGHT_STALE", {"mismatch": ["preflight.json"]})
    if not isinstance(preflight_record, dict):
        raise ExprunError("INTERNAL", {"error": "TypeError"})

    job_spec_path = job_dir / "job_spec.json"
    env_path = job_dir / "env_file"

    mismatch: list[str] = []
    if preflight_record.get("manifest_sha256") != manifest_record.get("manifest_sha256"):
        mismatch.append("manifest_sha256")
    if _safe_sha256_file(job_spec_path) != preflight_record.get("job_spec_sha256"):
        mismatch.append("job_spec_sha256")
    if _safe_sha256_file(env_path) != preflight_record.get("env_sha256"):
        mismatch.append("env_sha256")
    if mismatch:
        raise ExprunError("PREFLIGHT_STALE", {"mismatch": mismatch})

    job_spec = load_job_spec(job_spec_path)

    allow_holdout = bool(manifest_record.get("allow_holdout", False))
    has_eval_sets = any(bool(run.get("eval_sets")) for run in job_spec.get("runs", []))
    if allow_holdout or has_eval_sets:
        prereg_check_path = job_dir / "prereg_check.json"
        prereg_check = read_json(prereg_check_path)
        if prereg_check is None:
            raise ExprunError(
                "PREREG_REQUIRED",
                {"job": job, "reason": "missing"},
                action="prereg_check",
            )
        if not isinstance(prereg_check, dict):
            raise ExprunError("INTERNAL", {"error": "TypeError"})
        if prereg_check.get("job_spec_sha256") != preflight_record.get("job_spec_sha256"):
            raise ExprunError(
                "PREREG_REQUIRED",
                {"job": job, "reason": "job_spec_sha256_mismatch"},
                action="prereg_check",
            )
        if allow_holdout and prereg_check.get("prereg_sha256") != manifest_record.get("prereg_sha256"):
            raise ExprunError(
                "PREREG_REQUIRED",
                {"job": job, "reason": "prereg_sha256_mismatch"},
                action="prereg_check",
            )

    return {
        "preflight": preflight_record,
        "manifest": manifest_record,
        "job_spec": job_spec,
    }


def _handle_preflight(args: argparse.Namespace) -> dict:
    detail = run_preflight(
        state_dir=args.state_dir,
        job=args.job,
        job_spec_file=args.job_spec,
        lock_file=args.lock,
        env_spec_file=args.env_spec,
        stub_imports_raw=args.stub_imports,
    )
    return make_result("OK", detail)


def add_parser(subparsers: argparse._SubParsersAction) -> None:
    """向 cli 注册 preflight 子命令。"""
    p = subparsers.add_parser("preflight", help="预检 job_spec、清单与顶层导入")
    p.add_argument("--job", required=True, help="任务 ID")
    p.add_argument("--job-spec", required=True, help="job_spec JSON 文件路径")
    env_group = p.add_mutually_exclusive_group(required=True)
    env_group.add_argument("--lock", default=None, help="依赖锁文件路径")
    env_group.add_argument("--env-spec", default=None, help="环境规格 JSON 文件路径")
    p.add_argument("--stub-imports", default=None, help="逗号分隔的忽略并空壳化顶层包名")
    p.set_defaults(handler=_handle_preflight)
