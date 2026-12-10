"""preflight 子命令的离线测试。"""

from __future__ import annotations

import hashlib
import json
import pathlib
import subprocess

import pytest

from exprun.state import atomic_write_json, job_lock, load_job, sha256_file


def _write_text(path: pathlib.Path, content: str) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _write_bytes(path: pathlib.Path, content: bytes) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _build_manifest(run_cli, root: pathlib.Path, job: str = "exp-001") -> dict:
    rc, res = run_cli(["manifest", "build", "--job", job, "--root", str(root)])
    assert rc == 0, res
    assert res["code"] == "OK"
    return res["detail"]


def _valid_spec_dict(job: str = "exp-001", entry: str = "train.py") -> dict:
    return {
        "job": job,
        "platform": "stub",
        "entry": entry,
        "runs": [{"arm": "baseline", "seed": 1, "eval_sets": ["dev"]}],
        "max_hours": 2,
    }


def _setup_minimal(tmp_path: pathlib.Path, run_cli, job: str = "exp-001"):
    root = tmp_path / "proj"
    _write_text(root / "helper.py", "VALUE = 42\n")
    _write_text(root / "train.py", "import json\nimport helper\n")
    manifest_detail = _build_manifest(run_cli, root, job=job)
    spec_path = _write_text(
        tmp_path / "job_spec.json",
        json.dumps(_valid_spec_dict(job=job, entry="train.py")),
    )
    lock_path = _write_text(tmp_path / "reqs.lock", "pytest==8.0.0\n")
    return root, manifest_detail, spec_path, lock_path


# ---------------------------------------------------------------------------
# 1. 最小工程 + 原始字节副本 + 三个 sha256
# ---------------------------------------------------------------------------


def test_preflight_minimal_project_ok_and_hashes(tmp_path, state_dir, run_cli):
    _, manifest_detail, spec_path, lock_path = _setup_minimal(tmp_path, run_cli)

    rc, res = run_cli(
        [
            "preflight",
            "--job",
            "exp-001",
            "--job-spec",
            str(spec_path),
            "--lock",
            str(lock_path),
        ]
    )
    assert rc == 0, res
    assert res["ok"] is True
    assert res["code"] == "OK"
    detail = res["detail"]
    assert detail["job"] == "exp-001"
    assert detail["manifest_sha256"] == manifest_detail["manifest_sha256"]
    assert detail["job_spec_sha256"] == sha256_file(spec_path)
    assert detail["env_sha256"] == sha256_file(lock_path)
    assert detail["env_kind"] == "lock"
    assert detail["stubbed"] == []

    pf_path = state_dir / "jobs" / "exp-001" / "preflight.json"
    assert pf_path.exists()
    pf = json.loads(pf_path.read_text(encoding="utf-8"))
    assert pf["job"] == "exp-001"
    assert pf["manifest_sha256"] == manifest_detail["manifest_sha256"]
    assert pf["job_spec_sha256"] == sha256_file(spec_path)
    assert pf["env_sha256"] == sha256_file(lock_path)
    assert pf["env_kind"] == "lock"
    assert pf["stubbed"] == []
    assert isinstance(pf["python"], str) and pf["python"]
    assert isinstance(pf["created"], str) and pf["created"].endswith("Z")


def test_preflight_raw_bytes_copy_noncanonical_spec_and_binary_lock(tmp_path, state_dir, run_cli):
    root = tmp_path / "proj"
    _write_text(root / "helper.py", "X = 1\n")
    _write_text(root / "train.py", "import json\nimport helper\n")
    _build_manifest(run_cli, root, job="exp-001")

    # 非规范 JSON：多余空白、键乱序、省略可选字段、末尾无换行
    raw_spec = (
        b'{\n  "max_hours" :  1.5 ,\n'
        b'  "runs": [ { "eval_sets": [], "seed": 0, "arm": "a" } ],\n'
        b'  "entry": "train.py",\n'
        b'  "platform": "stub",\n'
        b'  "job": "exp-001"\n}'
    )
    spec_path = _write_bytes(tmp_path / "raw_spec.json", raw_spec)
    # 非 JSON 纯文本且含非 ASCII 字节的 lock 文件
    raw_lock = b"# lock\npkg==1.0\xff\xfe\x80\n"
    lock_path = _write_bytes(tmp_path / "raw.lock", raw_lock)

    rc, res = run_cli(
        [
            "preflight",
            "--job",
            "exp-001",
            "--job-spec",
            str(spec_path),
            "--lock",
            str(lock_path),
        ]
    )
    assert rc == 0, res
    job_dir = state_dir / "jobs" / "exp-001"
    assert (job_dir / "job_spec.json").read_bytes() == raw_spec
    assert (job_dir / "env_file").read_bytes() == raw_lock
    assert res["detail"]["job_spec_sha256"] == _sha256(raw_spec)
    assert res["detail"]["env_sha256"] == _sha256(raw_lock)


def test_preflight_env_spec_raw_bytes_ok(tmp_path, state_dir, run_cli):
    _, _, spec_path, _ = _setup_minimal(tmp_path, run_cli)
    raw_env = b'{  "python": "3.11",  "packages": ["numpy"] }'
    env_path = _write_bytes(tmp_path / "env_spec.json", raw_env)

    rc, res = run_cli(
        [
            "preflight",
            "--job",
            "exp-001",
            "--job-spec",
            str(spec_path),
            "--env-spec",
            str(env_path),
        ]
    )
    assert rc == 0, res
    assert res["detail"]["env_kind"] == "env-spec"
    assert res["detail"]["env_sha256"] == _sha256(raw_env)
    assert (state_dir / "jobs" / "exp-001" / "env_file").read_bytes() == raw_env


def test_preflight_stopped_state_allowed(tmp_path, state_dir, run_cli):
    _, _, spec_path, lock_path = _setup_minimal(tmp_path, run_cli)
    job_rec = load_job(state_dir, "exp-001")
    job_rec["state"] = "STOPPED"
    atomic_write_json(state_dir / "jobs" / "exp-001" / "job.json", job_rec)

    rc, res = run_cli(
        [
            "preflight",
            "--job",
            "exp-001",
            "--job-spec",
            str(spec_path),
            "--lock",
            str(lock_path),
        ]
    )
    assert rc == 0, res


# ---------------------------------------------------------------------------
# 2. 编译错误、导入失败与 --stub-imports
# ---------------------------------------------------------------------------


def test_preflight_compile_error_in_any_py_file(tmp_path, state_dir, run_cli):
    root = tmp_path / "proj"
    _write_text(root / "train.py", "import json\n")
    _write_text(root / "broken.py", "def bad(:\n    pass\n")
    _build_manifest(run_cli, root, job="exp-001")
    spec_path = _write_text(tmp_path / "job_spec.json", json.dumps(_valid_spec_dict()))
    lock_path = _write_text(tmp_path / "reqs.lock", "x==1\n")

    rc, res = run_cli(
        [
            "preflight",
            "--job",
            "exp-001",
            "--job-spec",
            str(spec_path),
            "--lock",
            str(lock_path),
        ]
    )
    assert rc == 1
    assert res["code"] == "PREFLIGHT_FAILED"
    assert res["detail"]["stage"] == "compile"
    assert any(e["target"] == "broken.py" for e in res["detail"]["errors"])


def test_preflight_missing_import_and_stub_imports(tmp_path, state_dir, run_cli):
    root = tmp_path / "proj"
    _write_text(root / "train.py", "import nonexistent_xyz_pkg\n")
    _build_manifest(run_cli, root, job="exp-001")
    spec_path = _write_text(tmp_path / "job_spec.json", json.dumps(_valid_spec_dict()))
    lock_path = _write_text(tmp_path / "reqs.lock", "x==1\n")

    rc, res = run_cli(
        [
            "preflight",
            "--job",
            "exp-001",
            "--job-spec",
            str(spec_path),
            "--lock",
            str(lock_path),
        ]
    )
    assert rc == 1
    assert res["code"] == "PREFLIGHT_FAILED"
    assert res["detail"]["stage"] == "import"
    assert res["detail"]["errors"][0]["target"] == "nonexistent_xyz_pkg"

    rc2, res2 = run_cli(
        [
            "preflight",
            "--job",
            "exp-001",
            "--job-spec",
            str(spec_path),
            "--lock",
            str(lock_path),
            "--stub-imports",
            "nonexistent_xyz_pkg",
        ]
    )
    assert rc2 == 0, res2
    assert res2["detail"]["stubbed"] == ["nonexistent_xyz_pkg"]


def test_preflight_stub_submodules_and_indirect_local_import(tmp_path, state_dir, run_cli):
    root = tmp_path / "proj"
    _write_text(
        root / "helper.py",
        "from torch.optim import Adam\n"
        "import torch.nn as nn\n"
        "class Net(nn.Module):\n"
        "    pass\n",
    )
    _write_text(
        root / "train.py",
        "import torch\n"
        "import torch.nn.functional as F\n"
        "from torch.nn import Module\n"
        "from torch.utils.data import DataLoader\n"
        "import helper\n",
    )
    _build_manifest(run_cli, root, job="exp-001")
    spec_path = _write_text(tmp_path / "job_spec.json", json.dumps(_valid_spec_dict()))
    lock_path = _write_text(tmp_path / "reqs.lock", "torch==2.0\n")

    rc_fail, res_fail = run_cli(
        [
            "preflight",
            "--job",
            "exp-001",
            "--job-spec",
            str(spec_path),
            "--lock",
            str(lock_path),
        ]
    )
    assert rc_fail == 1
    assert res_fail["code"] == "PREFLIGHT_FAILED"
    assert res_fail["detail"]["stage"] == "import"

    rc_ok, res_ok = run_cli(
        [
            "preflight",
            "--job",
            "exp-001",
            "--job-spec",
            str(spec_path),
            "--lock",
            str(lock_path),
            "--stub-imports",
            "torch",
        ]
    )
    assert rc_ok == 0, res_ok
    assert res_ok["detail"]["stubbed"] == ["torch"]


# ---------------------------------------------------------------------------
# 3. 顶层 AST 范围与相对导入规则
# ---------------------------------------------------------------------------


def test_preflight_ignores_imports_inside_blocks(tmp_path, state_dir, run_cli):
    root = tmp_path / "proj"
    _write_text(
        root / "train.py",
        "import json\n"
        "TYPE_CHECKING = False\n"
        "if TYPE_CHECKING:\n"
        "    import nonexistent_typing_only\n"
        "def fn():\n"
        "    import nonexistent_in_fn\n"
        "class Cls:\n"
        "    import nonexistent_in_cls\n"
        "try:\n"
        "    import nonexistent_in_try\n"
        "except ImportError:\n"
        "    pass\n",
    )
    _build_manifest(run_cli, root, job="exp-001")
    spec_path = _write_text(tmp_path / "job_spec.json", json.dumps(_valid_spec_dict()))
    lock_path = _write_text(tmp_path / "reqs.lock", "x==1\n")

    rc, res = run_cli(
        [
            "preflight",
            "--job",
            "exp-001",
            "--job-spec",
            str(spec_path),
            "--lock",
            str(lock_path),
        ]
    )
    assert rc == 0, res


def test_preflight_relative_import_submodule_and_attrs_and_errors(tmp_path, state_dir, run_cli):
    root = tmp_path / "proj"
    _write_text(
        root / "pkg" / "__init__.py",
        "VERSION = '1.0'\ndef make():\n    return 1\n",
    )
    _write_text(root / "pkg" / "helper.py", "OK = True\n")
    _write_text(
        root / "pkg" / "train.py",
        "from . import helper\nfrom . import VERSION, make\n",
    )
    _build_manifest(run_cli, root, job="exp-001")
    spec_path = _write_text(
        tmp_path / "job_spec.json",
        json.dumps(_valid_spec_dict(entry="pkg/train.py")),
    )
    lock_path = _write_text(tmp_path / "reqs.lock", "x==1\n")

    rc, res = run_cli(
        [
            "preflight",
            "--job",
            "exp-001",
            "--job-spec",
            str(spec_path),
            "--lock",
            str(lock_path),
        ]
    )
    assert rc == 0, res

    # 存在 helper 但不存在 nosuch -> 只报 pkg.nosuch
    _write_text(root / "pkg" / "train.py", "from . import helper, nosuch\n")
    _build_manifest(run_cli, root, job="exp-001")
    rc2, res2 = run_cli(
        [
            "preflight",
            "--job",
            "exp-001",
            "--job-spec",
            str(spec_path),
            "--lock",
            str(lock_path),
        ]
    )
    assert rc2 == 1
    assert res2["code"] == "PREFLIGHT_FAILED"
    assert res2["detail"]["stage"] == "import"
    targets = [e["target"] for e in res2["detail"]["errors"]]
    assert targets == ["pkg.nosuch"]


def test_preflight_relative_import_beyond_root_fails(tmp_path, state_dir, run_cli):
    root = tmp_path / "proj"
    _write_text(root / "train.py", "from . import x\n")
    _build_manifest(run_cli, root, job="exp-001")
    spec_path = _write_text(tmp_path / "job_spec.json", json.dumps(_valid_spec_dict()))
    lock_path = _write_text(tmp_path / "reqs.lock", "x==1\n")

    rc, res = run_cli(
        [
            "preflight",
            "--job",
            "exp-001",
            "--job-spec",
            str(spec_path),
            "--lock",
            str(lock_path),
        ]
    )
    assert rc == 1
    assert res["code"] == "PREFLIGHT_FAILED"
    assert res["detail"]["stage"] == "import"


# ---------------------------------------------------------------------------
# 4. 不产生 .pyc、不执行 entry 顶层副作用、-B -I 断言与超时
# ---------------------------------------------------------------------------


def test_preflight_no_pyc_and_no_entry_side_effects(tmp_path, state_dir, run_cli):
    root = tmp_path / "proj"
    marker = tmp_path / "entry_executed.marker"
    _write_text(root / "helper.py", "VAL = 1\n")
    _write_text(
        root / "train.py",
        "import pathlib\n"
        "import helper\n"
        f"pathlib.Path({str(marker)!r}).write_text('ran')\n",
    )
    _build_manifest(run_cli, root, job="exp-001")
    spec_path = _write_text(tmp_path / "job_spec.json", json.dumps(_valid_spec_dict()))
    lock_path = _write_text(tmp_path / "reqs.lock", "x==1\n")

    rc, res = run_cli(
        [
            "preflight",
            "--job",
            "exp-001",
            "--job-spec",
            str(spec_path),
            "--lock",
            str(lock_path),
        ]
    )
    assert rc == 0, res
    assert not marker.exists(), "entry 顶层副作用不应被执行"
    pycache = list(root.rglob("__pycache__"))
    pyc_files = list(root.rglob("*.pyc"))
    assert pycache == []
    assert pyc_files == []


def test_preflight_subprocess_uses_B_and_I_flags(tmp_path, state_dir, run_cli, monkeypatch):
    _, _, spec_path, lock_path = _setup_minimal(tmp_path, run_cli)
    recorded_cmds: list[list[str]] = []
    real_run = subprocess.run

    def spy_run(cmd, *args, **kwargs):
        recorded_cmds.append(list(cmd))
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", spy_run)
    rc, res = run_cli(
        [
            "preflight",
            "--job",
            "exp-001",
            "--job-spec",
            str(spec_path),
            "--lock",
            str(lock_path),
        ]
    )
    assert rc == 0, res
    assert len(recorded_cmds) == 1
    assert "-B" in recorded_cmds[0]
    assert "-I" in recorded_cmds[0]


def test_preflight_subprocess_timeout(tmp_path, state_dir, run_cli, monkeypatch):
    _, _, spec_path, lock_path = _setup_minimal(tmp_path, run_cli)

    def fake_run(cmd, *args, **kwargs):
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=kwargs.get("timeout", 120))

    monkeypatch.setattr(subprocess, "run", fake_run)
    rc, res = run_cli(
        [
            "preflight",
            "--job",
            "exp-001",
            "--job-spec",
            str(spec_path),
            "--lock",
            str(lock_path),
        ]
    )
    assert rc == 1
    assert res["code"] == "PREFLIGHT_FAILED"
    assert res["detail"]["stage"] == "timeout"


# ---------------------------------------------------------------------------
# 5. 参数校验、错误码与旧记录保留/删除规则
# ---------------------------------------------------------------------------


def test_preflight_usage_lock_env_spec_mutually_exclusive(tmp_path, state_dir, run_cli):
    _, _, spec_path, lock_path = _setup_minimal(tmp_path, run_cli)
    env_path = _write_text(tmp_path / "env.json", "{}")

    rc_none, res_none = run_cli(
        ["preflight", "--job", "exp-001", "--job-spec", str(spec_path)]
    )
    assert rc_none == 1
    assert res_none["code"] == "USAGE"

    rc_both, res_both = run_cli(
        [
            "preflight",
            "--job",
            "exp-001",
            "--job-spec",
            str(spec_path),
            "--lock",
            str(lock_path),
            "--env-spec",
            str(env_path),
        ]
    )
    assert rc_both == 1
    assert res_both["code"] == "USAGE"


def test_preflight_input_invalid_cases(tmp_path, state_dir, run_cli):
    _, _, spec_path, lock_path = _setup_minimal(tmp_path, run_cli)

    # 空 lock 文件
    empty_lock = _write_bytes(tmp_path / "empty.lock", b"")
    rc, res = run_cli(
        [
            "preflight",
            "--job",
            "exp-001",
            "--job-spec",
            str(spec_path),
            "--lock",
            str(empty_lock),
        ]
    )
    assert rc == 1 and res["code"] == "INPUT_INVALID"

    # 不存在的 lock 文件
    rc, res = run_cli(
        [
            "preflight",
            "--job",
            "exp-001",
            "--job-spec",
            str(spec_path),
            "--lock",
            str(tmp_path / "missing.lock"),
        ]
    )
    assert rc == 1 and res["code"] == "INPUT_INVALID"

    # env-spec 不是 JSON 对象
    bad_env = _write_text(tmp_path / "bad_env.json", "[1, 2, 3]")
    rc, res = run_cli(
        [
            "preflight",
            "--job",
            "exp-001",
            "--job-spec",
            str(spec_path),
            "--env-spec",
            str(bad_env),
        ]
    )
    assert rc == 1 and res["code"] == "INPUT_INVALID"

    # --stub-imports 非法模块名
    for bad_stub in ["", "123bad", "foo-bar", "torch,"]:
        rc, res = run_cli(
            [
                "preflight",
                "--job",
                "exp-001",
                "--job-spec",
                str(spec_path),
                "--lock",
                str(lock_path),
                "--stub-imports",
                bad_stub,
            ]
        )
        assert rc == 1 and res["code"] == "INPUT_INVALID", bad_stub

    # 孤立代理字符参数
    rc, res = run_cli(
        [
            "preflight",
            "--job",
            "exp-001",
            "--job-spec",
            str(spec_path),
            "--lock",
            str(lock_path),
            "--stub-imports",
            "a\ud800b",
        ]
    )
    assert rc == 1 and res["code"] == "INPUT_INVALID"


def test_preflight_job_not_found_and_lock_busy(tmp_path, state_dir, run_cli, monkeypatch):
    spec_path = _write_text(tmp_path / "job_spec.json", json.dumps(_valid_spec_dict("no-such")))
    lock_path = _write_text(tmp_path / "reqs.lock", "x==1\n")

    rc, res = run_cli(
        [
            "preflight",
            "--job",
            "no-such",
            "--job-spec",
            str(spec_path),
            "--lock",
            str(lock_path),
        ]
    )
    assert rc == 1
    assert res["code"] == "JOB_NOT_FOUND"

    # LOCK_BUSY: 在另一个 fd 上持有锁，使 preflight 拿锁超时
    _, _, spec2, lock2 = _setup_minimal(tmp_path, run_cli, job="exp-002")
    from exprun import preflight as preflight_mod
    from exprun import state as state_mod

    monkeypatch.setattr(
        preflight_mod,
        "job_lock",
        lambda sd, j: state_mod.job_lock(sd, j, timeout=0.05),
    )
    with job_lock(state_dir, "exp-002"):
        rc2, res2 = run_cli(
            [
                "preflight",
                "--job",
                "exp-002",
                "--job-spec",
                str(spec2),
                "--lock",
                str(lock2),
            ]
        )
    assert rc2 == 1
    assert res2["code"] == "LOCK_BUSY"


def test_preflight_spec_invalid_cases(tmp_path, state_dir, run_cli):
    root, _, _, lock_path = _setup_minimal(tmp_path, run_cli)

    # job_spec.job 与 --job 不一致
    mismatch_spec = _write_text(
        tmp_path / "mismatch.json", json.dumps(_valid_spec_dict(job="other-job"))
    )
    rc, res = run_cli(
        [
            "preflight",
            "--job",
            "exp-001",
            "--job-spec",
            str(mismatch_spec),
            "--lock",
            str(lock_path),
        ]
    )
    assert rc == 1 and res["code"] == "SPEC_INVALID"

    # entry 不在 manifest 内
    missing_entry_spec = _write_text(
        tmp_path / "missing_entry.json", json.dumps(_valid_spec_dict(entry="not_in_manifest.py"))
    )
    rc2, res2 = run_cli(
        [
            "preflight",
            "--job",
            "exp-001",
            "--job-spec",
            str(missing_entry_spec),
            "--lock",
            str(lock_path),
        ]
    )
    assert rc2 == 1 and res2["code"] == "SPEC_INVALID"


def test_preflight_failure_deletes_old_preflight_but_conflict_or_input_invalid_keeps_it(
    tmp_path, state_dir, run_cli
):
    root, _, spec_path, lock_path = _setup_minimal(tmp_path, run_cli)
    rc, res = run_cli(
        [
            "preflight",
            "--job",
            "exp-001",
            "--job-spec",
            str(spec_path),
            "--lock",
            str(lock_path),
        ]
    )
    assert rc == 0, res

    job_dir = state_dir / "jobs" / "exp-001"
    pf_path = job_dir / "preflight.json"
    spec_copy = job_dir / "job_spec.json"
    env_copy = job_dir / "env_file"
    pf_sha = sha256_file(pf_path)
    spec_sha = sha256_file(spec_copy)
    env_sha = sha256_file(env_copy)

    # 1. INPUT_INVALID (空 lock) 保留旧 preflight.json、job_spec.json、env_file
    empty_lock = _write_bytes(tmp_path / "empty.lock", b"")
    rc_inv, res_inv = run_cli(
        [
            "preflight",
            "--job",
            "exp-001",
            "--job-spec",
            str(spec_path),
            "--lock",
            str(empty_lock),
        ]
    )
    assert rc_inv == 1 and res_inv["code"] == "INPUT_INVALID"
    assert sha256_file(pf_path) == pf_sha
    assert sha256_file(spec_copy) == spec_sha
    assert sha256_file(env_copy) == env_sha

    # 2. JOB_STATE_CONFLICT (state=RUNNING) 保留旧 preflight.json、job_spec.json、env_file
    job_rec = load_job(state_dir, "exp-001")
    job_rec["state"] = "RUNNING"
    atomic_write_json(job_dir / "job.json", job_rec)
    rc_conf, res_conf = run_cli(
        [
            "preflight",
            "--job",
            "exp-001",
            "--job-spec",
            str(spec_path),
            "--lock",
            str(lock_path),
        ]
    )
    assert rc_conf == 1 and res_conf["code"] == "JOB_STATE_CONFLICT"
    assert sha256_file(pf_path) == pf_sha
    assert sha256_file(spec_copy) == spec_sha
    assert sha256_file(env_copy) == env_sha

    # 3. 恢复 NEW 状态后，让某 .py 语法错误并重建清单再跑 -> PREFLIGHT_FAILED 且删除旧 preflight.json
    job_rec["state"] = "NEW"
    atomic_write_json(job_dir / "job.json", job_rec)
    _write_text(root / "helper.py", "def broken(:\n")
    _build_manifest(run_cli, root, job="exp-001")
    # 重新放回一个假旧 preflight.json 以验证是 preflight 失败删的（因为 manifest build 会删掉旧的）
    atomic_write_json(pf_path, {"dummy": True})
    assert pf_path.exists()

    rc_fail, res_fail = run_cli(
        [
            "preflight",
            "--job",
            "exp-001",
            "--job-spec",
            str(spec_path),
            "--lock",
            str(lock_path),
        ]
    )
    assert rc_fail == 1
    assert res_fail["code"] == "PREFLIGHT_FAILED"
    assert res_fail["detail"]["stage"] == "compile"
    assert not pf_path.exists()
