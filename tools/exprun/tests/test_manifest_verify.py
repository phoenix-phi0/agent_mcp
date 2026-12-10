"""manifest verify 与 verify_manifest 测试：只读性、增删改比对、缺失映射、禁传与规则复核。"""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import shutil

import pytest

from exprun.errors import ExprunError
from exprun.manifest import verify_manifest


def _write_file(path: pathlib.Path, content: bytes = b"hello") -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _snapshot_tree(root: pathlib.Path) -> dict[str, str]:
    snap: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        if p.is_symlink():
            snap[rel] = f"symlink:{os.readlink(p)}"
        elif p.is_dir():
            snap[rel] = "dir"
        else:
            snap[rel] = _sha256_bytes(p.read_bytes())
    return snap


# ---------------------------------------------------------------------------
# 1. 一致与纯只读性（state_dir 目录树前后哈希不变、不加锁）
# ---------------------------------------------------------------------------


def test_verify_ok_and_readonly_state_dir(tmp_path, state_dir, run_cli):
    root = tmp_path / "proj"
    _write_file(root / "train.py", b"print('hi')\n")
    _write_file(root / "data/sample.txt", b"12345")

    rc, build_res = run_cli(["manifest", "build", "--job", "job1", "--root", str(root)])
    assert rc == 0
    assert build_res["code"] == "OK"

    # 删除 build 时创建的 lock 文件，验证 verify 不会再创建 lock 或写任何文件
    lock_file = state_dir / "jobs" / "job1" / "lock"
    lock_file.unlink(missing_ok=True)
    before = _snapshot_tree(state_dir)

    rc, verify_res = run_cli(["manifest", "verify", "--job", "job1"])
    after = _snapshot_tree(state_dir)

    assert rc == 0
    assert verify_res["ok"] is True
    assert verify_res["code"] == "OK"
    assert set(verify_res["detail"].keys()) == {
        "job",
        "manifest_sha256",
        "files",
        "bytes",
        "allow_holdout",
    }
    assert verify_res["detail"] == build_res["detail"]
    assert before == after
    assert not lock_file.exists()

    # 直接调用 verify_manifest 返回完整 manifest 记录 dict
    record = verify_manifest(state_dir, "job1")
    assert record["job"] == "job1"
    assert record["manifest_sha256"] == build_res["detail"]["manifest_sha256"]
    assert len(record["files"]) == 2
    assert _snapshot_tree(state_dir) == before


def test_verify_works_even_when_job_lock_held(tmp_path, state_dir, run_cli):
    """verify_manifest 不加锁，即使别的线程/fd 持有 job 锁也能完成。"""
    from exprun.state import job_lock

    root = tmp_path / "proj"
    _write_file(root / "a.txt", b"aaa")
    rc, _ = run_cli(["manifest", "build", "--job", "job_locked", "--root", str(root)])
    assert rc == 0

    with job_lock(state_dir, "job_locked"):
        rc, res = run_cli(["manifest", "verify", "--job", "job_locked"])
        assert rc == 0
        assert res["code"] == "OK"


# ---------------------------------------------------------------------------
# 2. 文件增 / 删 / 改 -> MANIFEST_MISMATCH + detail.diff
# ---------------------------------------------------------------------------


def test_verify_detects_added_removed_changed(tmp_path, run_cli):
    root = tmp_path / "proj"
    _write_file(root / "keep.txt", b"same")
    _write_file(root / "modify.txt", b"v1")
    _write_file(root / "delete.txt", b"bye")

    rc, _ = run_cli(["manifest", "build", "--job", "job_diff", "--root", str(root)])
    assert rc == 0

    _write_file(root / "added.txt", b"new")
    _write_file(root / "modify.txt", b"v2-longer")
    (root / "delete.txt").unlink()

    rc, res = run_cli(["manifest", "verify", "--job", "job_diff"])
    assert rc == 1
    assert res["ok"] is False
    assert res["code"] == "MANIFEST_MISMATCH"
    assert res["action"] == "manifest_build"
    assert res["detail"]["diff"] == {
        "added": ["added.txt"],
        "removed": ["delete.txt"],
        "changed": ["modify.txt"],
    }


def test_verify_diff_caps_at_50(tmp_path, run_cli):
    root = tmp_path / "proj"
    _write_file(root / "base.txt", b"0")
    rc, _ = run_cli(["manifest", "build", "--job", "job_cap", "--root", str(root)])
    assert rc == 0

    for i in range(60):
        _write_file(root / f"extra_{i:02d}.txt", b"x")

    rc, res = run_cli(["manifest", "verify", "--job", "job_cap"])
    assert rc == 1
    assert res["code"] == "MANIFEST_MISMATCH"
    assert len(res["detail"]["diff"]["added"]) == 50
    assert res["detail"]["truncated"] is True


# ---------------------------------------------------------------------------
# 3. 删整个 root 目录或删 manifest.json -> MANIFEST_MISMATCH（非 INPUT_INVALID/INTERNAL）
# ---------------------------------------------------------------------------


def test_verify_missing_root_dir_returns_manifest_mismatch(tmp_path, state_dir, run_cli):
    root = tmp_path / "proj"
    _write_file(root / "a.txt", b"hello")

    rc, _ = run_cli(["manifest", "build", "--job", "job_noroot", "--root", str(root)])
    assert rc == 0

    shutil.rmtree(root)

    rc, res = run_cli(["manifest", "verify", "--job", "job_noroot"])
    assert rc == 1
    assert res["code"] == "MANIFEST_MISMATCH"
    assert res["detail"]["diff"]["removed"] == ["a.txt"]

    with pytest.raises(ExprunError) as exc_info:
        verify_manifest(state_dir, "job_noroot")
    assert exc_info.value.code == "MANIFEST_MISMATCH"


def test_verify_missing_manifest_json_returns_manifest_mismatch(tmp_path, state_dir, run_cli):
    root = tmp_path / "proj"
    _write_file(root / "a.txt", b"hello")

    rc, _ = run_cli(["manifest", "build", "--job", "job_noman", "--root", str(root)])
    assert rc == 0

    (state_dir / "jobs" / "job_noman" / "manifest.json").unlink()

    rc, res = run_cli(["manifest", "verify", "--job", "job_noman"])
    assert rc == 1
    assert res["code"] == "MANIFEST_MISMATCH"
    assert res["detail"]["diff"] == {"added": [], "removed": [], "changed": []}

    with pytest.raises(ExprunError) as exc_info:
        verify_manifest(state_dir, "job_noman")
    assert exc_info.value.code == "MANIFEST_MISMATCH"


def test_verify_job_not_found_and_invalid_job(run_cli):
    rc, res = run_cli(["manifest", "verify", "--job", "missing_job"])
    assert rc == 1
    assert res["code"] == "JOB_NOT_FOUND"

    rc, res = run_cli(["manifest", "verify", "--job", "BAD_JOB"])
    assert rc == 1
    assert res["code"] == "INPUT_INVALID"


# ---------------------------------------------------------------------------
# 4. allow_holdout 后修改或删除 prereg 文件 -> PREREG_SHA_MISMATCH
# ---------------------------------------------------------------------------


def test_verify_allow_holdout_prereg_modified_or_deleted(tmp_path, run_cli):
    root = tmp_path / "proj"
    _write_file(root / "holdout/a.txt", b"holdout-data")
    prereg = tmp_path / "prereg.json"
    prereg_bytes = b'{"arms": ["a"]}'
    _write_file(prereg, prereg_bytes)
    prereg_sha = _sha256_bytes(prereg_bytes)

    rc, build_res = run_cli(
        [
            "manifest",
            "build",
            "--job",
            "job_holdout",
            "--root",
            str(root),
            "--allow-holdout",
            "--prereg",
            str(prereg),
            "--prereg-sha256",
            prereg_sha,
        ]
    )
    assert rc == 0

    rc, ok_res = run_cli(["manifest", "verify", "--job", "job_holdout"])
    assert rc == 0
    assert ok_res["code"] == "OK"
    assert ok_res["detail"]["allow_holdout"] is True

    # 修改 prereg 文件
    _write_file(prereg, b'{"arms": ["b"]}')
    rc, mod_res = run_cli(["manifest", "verify", "--job", "job_holdout"])
    assert rc == 1
    assert mod_res["code"] == "PREREG_SHA_MISMATCH"

    # 删除 prereg 文件
    prereg.unlink()
    rc, del_res = run_cli(["manifest", "verify", "--job", "job_holdout"])
    assert rc == 1
    assert del_res["code"] == "PREREG_SHA_MISMATCH"


# ---------------------------------------------------------------------------
# 5. 事后新建 root 内悬空链接或不可编码文件名 -> MANIFEST_MISMATCH
# ---------------------------------------------------------------------------


def test_verify_dangling_symlink_inside_root_returns_manifest_mismatch(tmp_path, state_dir, run_cli):
    root = tmp_path / "proj"
    _write_file(root / "a.txt", b"ok")

    rc, _ = run_cli(["manifest", "build", "--job", "job_dangle", "--root", str(root)])
    assert rc == 0

    os.symlink(str(root / "nonexistent_target"), str(root / "dangling_link"))

    rc, res = run_cli(["manifest", "verify", "--job", "job_dangle"])
    assert rc == 1
    assert res["code"] == "MANIFEST_MISMATCH"
    assert "dangling_link" in res["detail"]["diff"]["added"]

    with pytest.raises(ExprunError) as exc_info:
        verify_manifest(state_dir, "job_dangle")
    assert exc_info.value.code == "MANIFEST_MISMATCH"


def test_verify_unencodable_filename_returns_manifest_mismatch(
    tmp_path, state_dir, run_cli, capsys
):
    root = tmp_path / "proj"
    _write_file(root / "a.txt", b"ok")

    rc, _ = run_cli(["manifest", "build", "--job", "job_badname", "--root", str(root)])
    assert rc == 0

    bad_path_bytes = os.fsencode(root) + b"/bad_\xc3_name.txt"
    try:
        with open(bad_path_bytes, "wb") as f:
            f.write(b"x")
    except OSError as exc:
        pytest.skip(f"文件系统不支持不可编码文件名: {exc}")

    capsys.readouterr()
    rc, res = run_cli(["manifest", "verify", "--job", "job_badname"])
    captured = capsys.readouterr()

    assert rc == 1
    assert res["code"] == "MANIFEST_MISMATCH"
    assert len(res["detail"]["diff"]["added"]) == 1
    # 结果行能正常以 ensure_ascii=True 单行 JSON 打印
    last_line = captured.out.strip().splitlines()[-1]
    parsed = json.loads(last_line)
    assert parsed["code"] == "MANIFEST_MISMATCH"
    last_line.encode("ascii")

    with pytest.raises(ExprunError) as exc_info:
        verify_manifest(state_dir, "job_badname")
    assert exc_info.value.code == "MANIFEST_MISMATCH"


# ---------------------------------------------------------------------------
# 6. 重新扫描命中禁传 / 逃逸 / 不可读归档 / 受控项
# ---------------------------------------------------------------------------


def test_verify_rescan_rule_errors(tmp_path, run_cli):
    root = tmp_path / "proj"
    _write_file(root / "a.txt", b"ok")
    rc, _ = run_cli(["manifest", "build", "--job", "job_rules", "--root", str(root)])
    assert rc == 0

    # 1) 受控项 -> MANIFEST_HOLDOUT_BLOCKED
    _write_file(root / "holdout/eval.txt", b"h")
    rc, res = run_cli(["manifest", "verify", "--job", "job_rules"])
    assert rc == 1
    assert res["code"] == "MANIFEST_HOLDOUT_BLOCKED"

    # 2) 不可读归档优先级高于受控项 -> MANIFEST_ARCHIVE_UNREADABLE
    _write_file(root / "bad.zip", b"not-a-zip")
    rc, res = run_cli(["manifest", "verify", "--job", "job_rules"])
    assert rc == 1
    assert res["code"] == "MANIFEST_ARCHIVE_UNREADABLE"

    # 3) 永久禁传优先级高于不可读归档 -> MANIFEST_FORBIDDEN
    _write_file(root / "x_answers.jsonl", b"{}")
    rc, res = run_cli(["manifest", "verify", "--job", "job_rules"])
    assert rc == 1
    assert res["code"] == "MANIFEST_FORBIDDEN"

    # 4) 路径逃逸优先级高于永久禁传 -> MANIFEST_PATH_ESCAPE
    outside = tmp_path / "outside.txt"
    _write_file(outside, b"out")
    os.symlink(str(outside), str(root / "escape_link"))
    rc, res = run_cli(["manifest", "verify", "--job", "job_rules"])
    assert rc == 1
    assert res["code"] == "MANIFEST_PATH_ESCAPE"
