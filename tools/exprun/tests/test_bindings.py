"""check_bindings 绑定复核的离线测试（按约定的 provides / acceptance / errors 编写）。"""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import shutil
import threading

import pytest

from exprun.errors import ExprunError
from exprun.preflight import check_bindings
from exprun.state import atomic_write_json, job_lock

JOB = "exp-001"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_bytes(path: pathlib.Path, data: bytes) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _setup_project(
    tmp_path: pathlib.Path,
    run_cli,
    *,
    job: str = JOB,
    allow_holdout: bool = False,
    prereg_path: pathlib.Path | None = None,
    prereg_sha: str | None = None,
    holdout_file: bool = False,
) -> pathlib.Path:
    root = tmp_path / "proj"
    _write_bytes(root / "train.py", b"import json\n")
    if holdout_file:
        _write_bytes(root / "holdout" / "val.jsonl", b'{"x": 1}\n')
    cmd = ["manifest", "build", "--job", job, "--root", str(root)]
    if allow_holdout:
        assert prereg_path is not None and prereg_sha is not None
        cmd.extend(
            [
                "--allow-holdout",
                "--prereg",
                str(prereg_path),
                "--prereg-sha256",
                prereg_sha,
            ]
        )
    rc, res = run_cli(cmd)
    assert rc == 0, res
    return root


def _write_noncanonical_spec(
    tmp_path: pathlib.Path,
    *,
    job: str = JOB,
    eval_sets: list[str] | None = None,
    name: str = "job_spec.json",
) -> pathlib.Path:
    eval_json = json.dumps([] if eval_sets is None else eval_sets)
    # 故意打乱键顺序、加多余空白、省略可选字段 args/self_stop/resources、末尾无换行
    raw = (
        f'{{"max_hours":  2, "runs" : [{{"seed": 1, "eval_sets": {eval_json}, "arm": "a"}}], '
        f'"entry": "train.py", "platform": "stub", "job": "{job}"}}'
    )
    return _write_bytes(tmp_path / name, raw.encode("utf-8"))


def _write_lock(tmp_path: pathlib.Path, name: str = "req.lock") -> pathlib.Path:
    return _write_bytes(tmp_path / name, b"# lock\nnumpy==1.26.0\n")


def _write_prereg(tmp_path: pathlib.Path, by_set: dict, name: str = "prereg.json") -> tuple[pathlib.Path, str]:
    data = json.dumps({"eval_scope": {"by_set": by_set}}, ensure_ascii=True).encode("utf-8")
    p = _write_bytes(tmp_path / name, data)
    return p, _sha256_bytes(data)


def _run_preflight(run_cli, spec_path: pathlib.Path, lock_path: pathlib.Path, job: str = JOB) -> dict:
    rc, res = run_cli(
        [
            "preflight",
            "--job",
            job,
            "--job-spec",
            str(spec_path),
            "--lock",
            str(lock_path),
        ]
    )
    assert rc == 0, res
    return res["detail"]


def _run_prereg_check(
    run_cli,
    spec_path: pathlib.Path,
    prereg_path: pathlib.Path,
    prereg_sha: str,
    job: str = JOB,
) -> dict:
    rc, res = run_cli(
        [
            "prereg-check",
            "--job",
            job,
            "--job-spec",
            str(spec_path),
            "--prereg",
            str(prereg_path),
            "--prereg-sha256",
            prereg_sha,
        ]
    )
    assert rc == 0, res
    return res["detail"]


# ---------------------------------------------------------------------------
# 验收 1：preflight + prereg-check 后通过，并返回含默认值的 job_spec；无锁只读
# ---------------------------------------------------------------------------


def test_check_bindings_passes_with_noncanonical_spec_and_returns_defaults(
    tmp_path, state_dir, run_cli
):
    _setup_project(tmp_path, run_cli)
    spec_path = _write_noncanonical_spec(tmp_path, eval_sets=["dev"])
    lock_path = _write_lock(tmp_path)
    prereg_path, prereg_sha = _write_prereg(tmp_path, {"dev": ["a@1"]})

    _run_preflight(run_cli, spec_path, lock_path)
    _run_prereg_check(run_cli, spec_path, prereg_path, prereg_sha)

    out = check_bindings(state_dir, JOB)
    assert set(out.keys()) == {"preflight", "manifest", "job_spec"}
    assert out["preflight"]["job"] == JOB
    assert out["manifest"]["job"] == JOB
    assert out["job_spec"]["job"] == JOB
    assert out["job_spec"]["args"] == []
    assert out["job_spec"]["self_stop"] is False
    assert out["job_spec"]["resources"] == {}


def test_check_bindings_passes_without_prereg_when_no_eval_sets_and_no_holdout(
    tmp_path, state_dir, run_cli
):
    _setup_project(tmp_path, run_cli)
    spec_path = _write_noncanonical_spec(tmp_path, eval_sets=[])
    lock_path = _write_lock(tmp_path)
    _run_preflight(run_cli, spec_path, lock_path)

    out = check_bindings(state_dir, JOB)
    assert out["job_spec"]["args"] == []
    assert out["job_spec"]["self_stop"] is False
    assert out["job_spec"]["resources"] == {}


def test_check_bindings_is_lockless_and_readonly(tmp_path, state_dir, run_cli):
    _setup_project(tmp_path, run_cli)
    spec_path = _write_noncanonical_spec(tmp_path, eval_sets=[])
    lock_path = _write_lock(tmp_path)
    _run_preflight(run_cli, spec_path, lock_path)

    job_dir = state_dir / "jobs" / JOB
    before_files = {p.name: p.read_bytes() for p in job_dir.iterdir() if p.is_file()}

    # 另一线程持有 job_lock 时，无锁的 check_bindings 仍可立即完成
    holder_entered = threading.Event()
    release_holder = threading.Event()
    holder_error: list[BaseException] = []

    def _hold():
        try:
            with job_lock(state_dir, JOB, timeout=5.0):
                holder_entered.set()
                release_holder.wait(timeout=5.0)
        except BaseException as exc:
            holder_error.append(exc)

    t = threading.Thread(target=_hold)
    t.start()
    try:
        assert holder_entered.wait(timeout=2.0)
        out = check_bindings(state_dir, JOB)
        assert out["job_spec"]["job"] == JOB
    finally:
        release_holder.set()
        t.join(timeout=2.0)

    assert not holder_error
    after_files = {p.name: p.read_bytes() for p in job_dir.iterdir() if p.is_file()}
    assert after_files == before_files


# ---------------------------------------------------------------------------
# 验收 2：root 改动/缺失 → MANIFEST_MISMATCH；副本改动/缺失 → PREFLIGHT_STALE
# ---------------------------------------------------------------------------


def test_root_file_modified_raises_manifest_mismatch(tmp_path, state_dir, run_cli):
    root = _setup_project(tmp_path, run_cli)
    spec_path = _write_noncanonical_spec(tmp_path, eval_sets=[])
    lock_path = _write_lock(tmp_path)
    _run_preflight(run_cli, spec_path, lock_path)

    _write_bytes(root / "train.py", b"import json\n# modified\n")

    with pytest.raises(ExprunError) as exc_info:
        check_bindings(state_dir, JOB)
    assert exc_info.value.code == "MANIFEST_MISMATCH"


def test_root_deleted_raises_manifest_mismatch(tmp_path, state_dir, run_cli):
    root = _setup_project(tmp_path, run_cli)
    spec_path = _write_noncanonical_spec(tmp_path, eval_sets=[])
    lock_path = _write_lock(tmp_path)
    _run_preflight(run_cli, spec_path, lock_path)

    shutil.rmtree(root)

    with pytest.raises(ExprunError) as exc_info:
        check_bindings(state_dir, JOB)
    assert exc_info.value.code == "MANIFEST_MISMATCH"


def test_preflight_json_missing_raises_preflight_stale(tmp_path, state_dir, run_cli):
    _setup_project(tmp_path, run_cli)
    spec_path = _write_noncanonical_spec(tmp_path, eval_sets=[])
    lock_path = _write_lock(tmp_path)
    _run_preflight(run_cli, spec_path, lock_path)

    (state_dir / "jobs" / JOB / "preflight.json").unlink()

    with pytest.raises(ExprunError) as exc_info:
        check_bindings(state_dir, JOB)
    assert exc_info.value.code == "PREFLIGHT_STALE"


def test_manifest_sha256_mismatch_raises_preflight_stale(tmp_path, state_dir, run_cli):
    root = _setup_project(tmp_path, run_cli)
    spec_path = _write_noncanonical_spec(tmp_path, eval_sets=[])
    lock_path = _write_lock(tmp_path)
    _run_preflight(run_cli, spec_path, lock_path)

    # root 新增文件并重建 manifest，但没有重跑 preflight
    _write_bytes(root / "extra.py", b"x = 1\n")
    rc, res = run_cli(["manifest", "build", "--job", JOB, "--root", str(root)])
    assert rc == 0, res
    # manifest build 会删掉 preflight.json，这里模拟 preflight.json 仍存在但 manifest_sha256 旧的情况
    preflight_path = state_dir / "jobs" / JOB / "preflight.json"
    atomic_write_json(
        preflight_path,
        {
            "job": JOB,
            "manifest_sha256": "0" * 64,
            "job_spec_sha256": _sha256_bytes(spec_path.read_bytes()),
            "env_sha256": _sha256_bytes(lock_path.read_bytes()),
            "env_kind": "lock",
            "stubbed": [],
            "python": "3.10",
            "created": "2026-01-01T00:00:00Z",
        },
    )
    (state_dir / "jobs" / JOB / "job_spec.json").write_bytes(spec_path.read_bytes())
    (state_dir / "jobs" / JOB / "env_file").write_bytes(lock_path.read_bytes())

    with pytest.raises(ExprunError) as exc_info:
        check_bindings(state_dir, JOB)
    assert exc_info.value.code == "PREFLIGHT_STALE"
    assert "manifest_sha256" in exc_info.value.detail["mismatch"]


def test_job_spec_modified_raises_preflight_stale(tmp_path, state_dir, run_cli):
    _setup_project(tmp_path, run_cli)
    spec_path = _write_noncanonical_spec(tmp_path, eval_sets=[])
    lock_path = _write_lock(tmp_path)
    _run_preflight(run_cli, spec_path, lock_path)

    copy_path = state_dir / "jobs" / JOB / "job_spec.json"
    copy_path.write_bytes(copy_path.read_bytes() + b"\n")

    with pytest.raises(ExprunError) as exc_info:
        check_bindings(state_dir, JOB)
    assert exc_info.value.code == "PREFLIGHT_STALE"
    assert "job_spec_sha256" in exc_info.value.detail["mismatch"]


def test_env_file_modified_raises_preflight_stale(tmp_path, state_dir, run_cli):
    _setup_project(tmp_path, run_cli)
    spec_path = _write_noncanonical_spec(tmp_path, eval_sets=[])
    lock_path = _write_lock(tmp_path)
    _run_preflight(run_cli, spec_path, lock_path)

    env_copy = state_dir / "jobs" / JOB / "env_file"
    env_copy.write_bytes(b"tampered\n")

    with pytest.raises(ExprunError) as exc_info:
        check_bindings(state_dir, JOB)
    assert exc_info.value.code == "PREFLIGHT_STALE"
    assert "env_sha256" in exc_info.value.detail["mismatch"]


@pytest.mark.parametrize(
    ("filename", "expected_mismatch"),
    [
        ("job_spec.json", "job_spec_sha256"),
        ("env_file", "env_sha256"),
    ],
)
def test_job_spec_or_env_file_deleted_raises_preflight_stale_not_input_invalid(
    tmp_path, state_dir, run_cli, filename, expected_mismatch
):
    _setup_project(tmp_path, run_cli)
    spec_path = _write_noncanonical_spec(tmp_path, eval_sets=[])
    lock_path = _write_lock(tmp_path)
    _run_preflight(run_cli, spec_path, lock_path)

    (state_dir / "jobs" / JOB / filename).unlink()

    with pytest.raises(ExprunError) as exc_info:
        check_bindings(state_dir, JOB)
    assert exc_info.value.code == "PREFLIGHT_STALE"
    assert expected_mismatch in exc_info.value.detail["mismatch"]


# ---------------------------------------------------------------------------
# 验收 3：eval_sets 非空或 allow_holdout 时缺/过期 prereg_check.json → PREREG_REQUIRED
# ---------------------------------------------------------------------------


def test_eval_sets_without_prereg_check_raises_prereg_required(tmp_path, state_dir, run_cli):
    _setup_project(tmp_path, run_cli)
    spec_path = _write_noncanonical_spec(tmp_path, eval_sets=["dev"])
    lock_path = _write_lock(tmp_path)
    _run_preflight(run_cli, spec_path, lock_path)

    with pytest.raises(ExprunError) as exc_info:
        check_bindings(state_dir, JOB)
    assert exc_info.value.code == "PREREG_REQUIRED"
    assert exc_info.value.action == "prereg_check"


def test_eval_sets_with_stale_prereg_check_job_spec_sha_raises_prereg_required(
    tmp_path, state_dir, run_cli
):
    _setup_project(tmp_path, run_cli)
    spec1 = _write_noncanonical_spec(tmp_path, eval_sets=["dev"], name="spec1.json")
    spec2 = _write_noncanonical_spec(tmp_path, eval_sets=["dev"], name="spec2.json")
    # 让 spec2 字节不同但同样合法
    spec2.write_bytes(spec2.read_bytes() + b" ")
    lock_path = _write_lock(tmp_path)
    prereg_path, prereg_sha = _write_prereg(tmp_path, {"dev": ["a@1"]})

    _run_prereg_check(run_cli, spec1, prereg_path, prereg_sha)
    _run_preflight(run_cli, spec2, lock_path)

    with pytest.raises(ExprunError) as exc_info:
        check_bindings(state_dir, JOB)
    assert exc_info.value.code == "PREREG_REQUIRED"
    assert exc_info.value.action == "prereg_check"


def test_allow_holdout_without_prereg_check_raises_prereg_required(
    tmp_path, state_dir, run_cli
):
    prereg_path, prereg_sha = _write_prereg(tmp_path, {})
    _setup_project(
        tmp_path,
        run_cli,
        allow_holdout=True,
        prereg_path=prereg_path,
        prereg_sha=prereg_sha,
        holdout_file=True,
    )
    spec_path = _write_noncanonical_spec(tmp_path, eval_sets=[])
    lock_path = _write_lock(tmp_path)
    _run_preflight(run_cli, spec_path, lock_path)

    with pytest.raises(ExprunError) as exc_info:
        check_bindings(state_dir, JOB)
    assert exc_info.value.code == "PREREG_REQUIRED"
    assert exc_info.value.action == "prereg_check"


def test_allow_holdout_with_mismatched_prereg_sha_in_prereg_check_raises_prereg_required(
    tmp_path, state_dir, run_cli
):
    prereg1, sha1 = _write_prereg(tmp_path, {}, name="prereg1.json")
    prereg2, sha2 = _write_prereg(tmp_path, {"dev": ["a@1"]}, name="prereg2.json")
    _setup_project(
        tmp_path,
        run_cli,
        allow_holdout=True,
        prereg_path=prereg1,
        prereg_sha=sha1,
        holdout_file=True,
    )
    spec_path = _write_noncanonical_spec(tmp_path, eval_sets=[])
    lock_path = _write_lock(tmp_path)
    _run_preflight(run_cli, spec_path, lock_path)
    # 用另一份 prereg 做了 prereg-check，prereg_sha256 与 manifest.prereg_sha256 不同
    _run_prereg_check(run_cli, spec_path, prereg2, sha2)

    with pytest.raises(ExprunError) as exc_info:
        check_bindings(state_dir, JOB)
    assert exc_info.value.code == "PREREG_REQUIRED"
    assert exc_info.value.action == "prereg_check"


def test_allow_holdout_passes_when_prereg_check_matches(tmp_path, state_dir, run_cli):
    prereg_path, prereg_sha = _write_prereg(tmp_path, {})
    _setup_project(
        tmp_path,
        run_cli,
        allow_holdout=True,
        prereg_path=prereg_path,
        prereg_sha=prereg_sha,
        holdout_file=True,
    )
    spec_path = _write_noncanonical_spec(tmp_path, eval_sets=[])
    lock_path = _write_lock(tmp_path)
    _run_preflight(run_cli, spec_path, lock_path)
    _run_prereg_check(run_cli, spec_path, prereg_path, prereg_sha)

    out = check_bindings(state_dir, JOB)
    assert out["manifest"]["allow_holdout"] is True
    assert out["job_spec"]["args"] == []


def test_allow_holdout_prereg_file_deleted_propagates_prereg_sha_mismatch(
    tmp_path, state_dir, run_cli
):
    prereg_path, prereg_sha = _write_prereg(tmp_path, {})
    _setup_project(
        tmp_path,
        run_cli,
        allow_holdout=True,
        prereg_path=prereg_path,
        prereg_sha=prereg_sha,
        holdout_file=True,
    )
    spec_path = _write_noncanonical_spec(tmp_path, eval_sets=[])
    lock_path = _write_lock(tmp_path)
    _run_preflight(run_cli, spec_path, lock_path)
    _run_prereg_check(run_cli, spec_path, prereg_path, prereg_sha)

    prereg_path.unlink()

    with pytest.raises(ExprunError) as exc_info:
        check_bindings(state_dir, JOB)
    assert exc_info.value.code == "PREREG_SHA_MISMATCH"


# ---------------------------------------------------------------------------
# 验收 4：root 内不可编码文件名 → MANIFEST_MISMATCH（不抛 INPUT_INVALID）
# ---------------------------------------------------------------------------


def test_unencodable_filename_in_root_raises_manifest_mismatch(tmp_path, state_dir, run_cli):
    root = _setup_project(tmp_path, run_cli)
    spec_path = _write_noncanonical_spec(tmp_path, eval_sets=[])
    lock_path = _write_lock(tmp_path)
    _run_preflight(run_cli, spec_path, lock_path)

    bad_path_bytes = os.fsencode(root) + b"/bad_\xc3_name.txt"
    try:
        with open(bad_path_bytes, "wb") as f:
            f.write(b"x")
    except OSError as exc:
        pytest.skip(f"文件系统不支持不可编码文件名: {exc}")

    with pytest.raises(ExprunError) as exc_info:
        check_bindings(state_dir, JOB)
    assert exc_info.value.code == "MANIFEST_MISMATCH"
