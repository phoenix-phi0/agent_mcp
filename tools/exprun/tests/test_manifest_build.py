"""manifest build 测试：两级禁传、放行参数、符号链接/realpath、归档校验、错误顺序与落盘。"""

from __future__ import annotations

import builtins
import gzip
import hashlib
import io
import json
import os
import pathlib
import tarfile
import zipfile

import pytest

from exprun.state import atomic_write_json, job_lock, load_job, read_json, save_job


def _write_file(path: pathlib.Path, content: bytes = b"hello") -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def _make_zip(path: pathlib.Path, members: dict[str, bytes], encrypt_first: bool = False) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    if encrypt_first:
        raw = bytearray(path.read_bytes())
        # Local file header flag_bits at offset 6..8, central dir flag_bits:
        # 使用 zipfile 无法直接写伪加密标志，手动修改 local header 与 central dir 的 bit 0
        # Local header signature: PK\x03\x04
        idx = 0
        while True:
            pos = raw.find(b"PK\x03\x04", idx)
            if pos == -1:
                break
            raw[pos + 6] |= 0x01
            idx = pos + 4
        idx = 0
        while True:
            pos = raw.find(b"PK\x01\x02", idx)
            if pos == -1:
                break
            raw[pos + 8] |= 0x01
            idx = pos + 4
        path.write_bytes(bytes(raw))
    return path


def _make_tar(path: pathlib.Path, members: dict[str, bytes], mode: str = "w") -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(path, mode) as tf:
        for name, data in members.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return path


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------------------
# 1. 两级禁传与受控放行
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "rel_path",
    [
        "x_answers.jsonl",
        "dir_answers_v2/a.txt",
        "bucket_B/x.jsonl",
        "data/bucket_B1.jsonl",
        "t240/x.txt",
        "run_t240.json",
        ".env",
        "id_rsa",
        "key.pem",
        ".kaggle/kaggle.json",
    ],
)
def test_permanent_forbidden_always_blocked_even_with_allow_holdout(tmp_path, run_cli, rel_path):
    root = tmp_path / "proj"
    _write_file(root / rel_path, b"secret")
    prereg = _write_file(tmp_path / "prereg.md", b"prereg-content")
    prereg_sha = _sha256_bytes(b"prereg-content")

    code1, res1 = run_cli(["manifest", "build", "--job", "job1", "--root", str(root)])
    assert code1 == 1
    assert res1["code"] == "MANIFEST_FORBIDDEN"

    code2, res2 = run_cli(
        [
            "manifest",
            "build",
            "--job",
            "job1",
            "--root",
            str(root),
            "--allow-holdout",
            "--prereg",
            str(prereg),
            "--prereg-sha256",
            prereg_sha,
        ]
    )
    assert code2 == 1
    assert res2["code"] == "MANIFEST_FORBIDDEN"


@pytest.mark.parametrize(
    "rel_path",
    [
        "holdout/a.txt",
        "x/holdout2/a.txt",
        "bucket_A1.jsonl",
        "H800_eval.jsonl",
    ],
)
def test_controlled_blocked_without_release_and_allowed_with_prereg(tmp_path, run_cli, rel_path):
    root = tmp_path / "proj"
    _write_file(root / rel_path, b"eval-data")
    prereg = _write_file(tmp_path / "prereg.md", b"prereg-v1")
    prereg_sha = _sha256_bytes(b"prereg-v1")

    code1, res1 = run_cli(["manifest", "build", "--job", "job-ctrl", "--root", str(root)])
    assert code1 == 1
    assert res1["code"] == "MANIFEST_HOLDOUT_BLOCKED"

    code2, res2 = run_cli(
        [
            "manifest",
            "build",
            "--job",
            "job-ctrl",
            "--root",
            str(root),
            "--allow-holdout",
            "--prereg",
            str(prereg),
            "--prereg-sha256",
            prereg_sha,
        ]
    )
    assert code2 == 0
    assert res2["ok"] is True
    assert res2["code"] == "OK"
    assert res2["detail"]["allow_holdout"] is True
    assert res2["detail"]["files"] == 1
    assert res2["detail"]["bytes"] == len(b"eval-data")


def test_partial_prereg_params_return_prereg_required(tmp_path, run_cli):
    root = tmp_path / "proj"
    _write_file(root / "train.py", b"print(1)\n")
    prereg = _write_file(tmp_path / "prereg.md", b"prereg")
    sha = _sha256_bytes(b"prereg")

    combos = [
        ["--allow-holdout"],
        ["--prereg", str(prereg)],
        ["--prereg-sha256", sha],
        ["--allow-holdout", "--prereg", str(prereg)],
        ["--allow-holdout", "--prereg-sha256", sha],
        ["--prereg", str(prereg), "--prereg-sha256", sha],
    ]
    for extra in combos:
        code, res = run_cli(["manifest", "build", "--job", "job-p", "--root", str(root), *extra])
        assert code == 1
        assert res["code"] == "PREREG_REQUIRED"
        assert res["action"] == "fix_input"


def test_prereg_sha_mismatch_and_missing_prereg_file(tmp_path, run_cli):
    root = tmp_path / "proj"
    _write_file(root / "holdout/a.txt", b"data")
    prereg = _write_file(tmp_path / "prereg.md", b"actual")
    wrong_sha = "0" * 64

    code1, res1 = run_cli(
        [
            "manifest",
            "build",
            "--job",
            "job-sha",
            "--root",
            str(root),
            "--allow-holdout",
            "--prereg",
            str(prereg),
            "--prereg-sha256",
            wrong_sha,
        ]
    )
    assert code1 == 1
    assert res1["code"] == "PREREG_SHA_MISMATCH"

    missing = tmp_path / "nonexistent_prereg.md"
    code2, res2 = run_cli(
        [
            "manifest",
            "build",
            "--job",
            "job-sha",
            "--root",
            str(root),
            "--allow-holdout",
            "--prereg",
            str(missing),
            "--prereg-sha256",
            wrong_sha,
        ]
    )
    assert code2 == 1
    assert res2["code"] == "PREREG_SHA_MISMATCH"


def test_near_miss_harmless_names_and_sensitive_parent_dir_are_ok(tmp_path, run_cli):
    # root 的上级目录名含敏感词 holdout，但 root 内部只有无害文件
    root = tmp_path / "holdout" / "proj"
    for name in ["holdout_notes.txt", "bucket_A.txt", "answers.txt"]:
        _write_file(root / name, b"ok")

    code, res = run_cli(["manifest", "build", "--job", "job-ok", "--root", str(root)])
    assert code == 0
    assert res["code"] == "OK"
    assert res["detail"]["files"] == 3


def test_both_forbidden_and_controlled_returns_forbidden(tmp_path, run_cli):
    root = tmp_path / "proj"
    _write_file(root / "holdout/a.txt", b"1")
    _write_file(root / "x_answers.jsonl", b"2")

    code, res = run_cli(["manifest", "build", "--job", "job-both", "--root", str(root)])
    assert code == 1
    assert res["code"] == "MANIFEST_FORBIDDEN"


# ---------------------------------------------------------------------------
# 2. 错误顺序与状态冲突
# ---------------------------------------------------------------------------


def test_prereg_required_precedes_job_state_conflict(tmp_path, state_dir, run_cli):
    root = tmp_path / "proj"
    _write_file(root / "train.py", b"print(1)\n")
    prereg = _write_file(tmp_path / "prereg.md", b"prereg")
    sha = _sha256_bytes(b"prereg")

    with job_lock(state_dir, "job-conf"):
        save_job(
            state_dir,
            "job-conf",
            {
                "job": "job-conf",
                "state": "CONFIRMED",
                "attempt": 0,
                "platform": None,
                "remote_id": None,
                "self_stop_requested": None,
                "self_stop": None,
                "fetched": False,
            },
        )

    # 放行参数残缺 -> PREREG_REQUIRED（先于 JOB_STATE_CONFLICT）
    code1, res1 = run_cli(
        ["manifest", "build", "--job", "job-conf", "--root", str(root), "--allow-holdout"]
    )
    assert code1 == 1
    assert res1["code"] == "PREREG_REQUIRED"
    assert res1["action"] == "fix_input"

    # 放行参数齐全 -> JOB_STATE_CONFLICT
    code2, res2 = run_cli(
        [
            "manifest",
            "build",
            "--job",
            "job-conf",
            "--root",
            str(root),
            "--allow-holdout",
            "--prereg",
            str(prereg),
            "--prereg-sha256",
            sha,
        ]
    )
    assert code2 == 1
    assert res2["code"] == "JOB_STATE_CONFLICT"


def test_input_invalid_cases_and_lock_busy(tmp_path, state_dir, run_cli, monkeypatch):
    # root 不是目录
    not_dir = _write_file(tmp_path / "file.txt", b"x")
    code1, res1 = run_cli(["manifest", "build", "--job", "job-inv", "--root", str(not_dir)])
    assert code1 == 1
    assert res1["code"] == "INPUT_INVALID"

    # --prereg-sha256 非 64 位十六进制
    root = tmp_path / "proj"
    _write_file(root / "a.py", b"x")
    prereg = _write_file(tmp_path / "prereg.md", b"p")
    code2, res2 = run_cli(
        [
            "manifest",
            "build",
            "--job",
            "job-inv",
            "--root",
            str(root),
            "--allow-holdout",
            "--prereg",
            str(prereg),
            "--prereg-sha256",
            "not-hex64",
        ]
    )
    assert code2 == 1
    assert res2["code"] == "INPUT_INVALID"

    # LOCK_BUSY
    import functools
    import threading

    monkeypatch.setattr("exprun.manifest.job_lock", functools.partial(job_lock, timeout=0.05))

    entered = threading.Event()
    release = threading.Event()

    def hold_lock():
        with job_lock(state_dir, "job-lock", timeout=1.0):
            entered.set()
            release.wait(timeout=2.0)

    t = threading.Thread(target=hold_lock)
    t.start()
    entered.wait(timeout=1.0)
    try:
        code3, res3 = run_cli(["manifest", "build", "--job", "job-lock", "--root", str(root)])
        assert code3 == 1
        assert res3["code"] == "LOCK_BUSY"
    finally:
        release.set()
        t.join(timeout=2.0)


def test_scan_input_invalid_unencodable_filename_precedes_manifest_errors(tmp_path, run_cli):
    root = tmp_path / "proj"
    root.mkdir()
    _write_file(root / "x_answers.jsonl", b"secret")
    # 在 Linux 上用孤立代理字符 / 非法 UTF-8 字节创建文件名
    bad_path = os.fsencode(str(root)) + b"/bad_\xff.txt"
    try:
        with open(bad_path, "wb") as f:
            f.write(b"x")
    except OSError:
        pytest.skip("当前文件系统不支持非 UTF-8 字节文件名")

    code, res = run_cli(["manifest", "build", "--job", "job-enc", "--root", str(root)])
    assert code == 1
    assert res["code"] == "INPUT_INVALID"


# ---------------------------------------------------------------------------
# 3. 符号链接、逃逸、成环、悬空
# ---------------------------------------------------------------------------


def test_symlink_escape_file_dir_and_dangling(tmp_path, run_cli):
    outside = _write_file(tmp_path / "outside.txt", b"out")
    outside_dir = tmp_path / "outside_dir"
    _write_file(outside_dir / "f.txt", b"out")

    # 文件符号链接逃逸
    root1 = tmp_path / "r1"
    root1.mkdir()
    os.symlink(outside, root1 / "link.txt")
    code1, res1 = run_cli(["manifest", "build", "--job", "job-esc1", "--root", str(root1)])
    assert code1 == 1
    assert res1["code"] == "MANIFEST_PATH_ESCAPE"
    assert res1["detail"]["hits"] == [{"path": "link.txt", "target": os.path.realpath(outside)}]

    # 目录符号链接逃逸
    root2 = tmp_path / "r2"
    root2.mkdir()
    os.symlink(outside_dir, root2 / "d")
    code2, res2 = run_cli(["manifest", "build", "--job", "job-esc2", "--root", str(root2)])
    assert code2 == 1
    assert res2["code"] == "MANIFEST_PATH_ESCAPE"
    assert res2["detail"]["hits"] == [{"path": "d", "target": os.path.realpath(outside_dir)}]

    # 悬空符号链接指向 root 外
    root3 = tmp_path / "r3"
    root3.mkdir()
    missing_out = tmp_path / "missing_outside"
    os.symlink(missing_out, root3 / "dangle_out")
    code3, res3 = run_cli(["manifest", "build", "--job", "job-esc3", "--root", str(root3)])
    assert code3 == 1
    assert res3["code"] == "MANIFEST_PATH_ESCAPE"
    assert res3["detail"]["hits"] == [
        {"path": "dangle_out", "target": os.path.realpath(missing_out)}
    ]


def test_symlink_internal_sensitive_targets(tmp_path, run_cli):
    # 无害文件符号链接指向 root 内 holdout/a.txt
    root1 = tmp_path / "r1"
    _write_file(root1 / "holdout/a.txt", b"h")
    os.symlink(root1 / "holdout/a.txt", root1 / "innocent.txt")
    code1, res1 = run_cli(["manifest", "build", "--job", "job-sym1", "--root", str(root1)])
    assert code1 == 1
    assert res1["code"] == "MANIFEST_HOLDOUT_BLOCKED"

    # 无害文件符号链接指向 root 内 x_answers.jsonl
    root2 = tmp_path / "r2"
    _write_file(root2 / "sub/x_answers.jsonl", b"a")
    os.symlink(root2 / "sub/x_answers.jsonl", root2 / "innocent.txt")
    code2, res2 = run_cli(["manifest", "build", "--job", "job-sym2", "--root", str(root2)])
    assert code2 == 1
    assert res2["code"] == "MANIFEST_FORBIDDEN"

    # 无害目录符号链接 d -> holdout2（root 内，含文件）
    root3 = tmp_path / "r3"
    _write_file(root3 / "holdout2/a.txt", b"h2")
    os.symlink(root3 / "holdout2", root3 / "d")
    code3, res3 = run_cli(["manifest", "build", "--job", "job-sym3", "--root", str(root3)])
    assert code3 == 1
    assert res3["code"] == "MANIFEST_HOLDOUT_BLOCKED"

    # 无害目录符号链接 d -> 含 x_answers.jsonl 的 root 内目录
    root4 = tmp_path / "r4"
    _write_file(root4 / "secret_dir/x_answers.jsonl", b"ans")
    os.symlink(root4 / "secret_dir", root4 / "d")
    code4, res4 = run_cli(["manifest", "build", "--job", "job-sym4", "--root", str(root4)])
    assert code4 == 1
    assert res4["code"] == "MANIFEST_FORBIDDEN"


def test_symlink_internal_harmless_loop_and_dangling_inside_root(tmp_path, state_dir, run_cli):
    root = tmp_path / "proj"
    _write_file(root / "real_dir/code.py", b"print(1)\n")
    os.symlink(root / "real_dir", root / "link_dir")
    os.symlink("..", root / "real_dir" / "loop")

    code, res = run_cli(["manifest", "build", "--job", "job-loop", "--root", str(root)])
    assert code == 0
    assert res["code"] == "OK"
    manifest = read_json(state_dir / "jobs" / "job-loop" / "manifest.json")
    paths = [f["path"] for f in manifest["files"]]
    assert "link_dir/code.py" in paths
    assert "real_dir/code.py" in paths

    # root 内悬空符号链接 -> INPUT_INVALID（且先于 MANIFEST_*）
    _write_file(root / "x_answers.jsonl", b"ans")
    os.symlink(root / "does_not_exist.txt", root / "dangling_in")
    code2, res2 = run_cli(["manifest", "build", "--job", "job-dangle", "--root", str(root)])
    assert code2 == 1
    assert res2["code"] == "INPUT_INVALID"
    assert res2["detail"]["path"] == "dangling_in"


# ---------------------------------------------------------------------------
# 4. 归档判定、魔数、损坏、加密、单独 .gz
# ---------------------------------------------------------------------------


def test_archives_forbidden_controlled_and_disguised_magic(tmp_path, run_cli):
    for ext, maker in [
        ("a.zip", lambda p, m: _make_zip(p, m)),
        ("a.tar", lambda p, m: _make_tar(p, m, "w")),
        ("a.tar.gz", lambda p, m: _make_tar(p, m, "w:gz")),
        ("a.bin", lambda p, m: _make_zip(p, m)),  # 伪装成 .bin 的 zip
    ]:
        root = tmp_path / f"r_{ext.replace('.', '_')}"
        maker(root / ext, {"sub/x_answers.jsonl": b"ans"})
        code, res = run_cli(["manifest", "build", "--job", "job-arc", "--root", str(root)])
        assert code == 1
        assert res["code"] == "MANIFEST_FORBIDDEN"
        assert res["detail"]["hits"][0] == {
            "path": ext,
            "member": "sub/x_answers.jsonl",
            "rule": "forbidden",
        }

    # 归档成员命中 holdout2/
    root_h = tmp_path / "r_holdout"
    _make_zip(root_h / "pack.zip", {"holdout2/eval.txt": b"e"})
    code_h, res_h = run_cli(["manifest", "build", "--job", "job-arc-h", "--root", str(root_h)])
    assert code_h == 1
    assert res_h["code"] == "MANIFEST_HOLDOUT_BLOCKED"
    assert res_h["detail"]["hits"][0] == {
        "path": "pack.zip",
        "member": "holdout2/eval.txt",
        "rule": "controlled",
    }


def test_unreadable_archives_and_standalone_gz(tmp_path, run_cli):
    # 随机字节 a.zip
    r1 = tmp_path / "r1"
    _write_file(r1 / "a.zip", b"not-a-zip-random-bytes")
    assert run_cli(["manifest", "build", "--job", "job-u1", "--root", str(r1)])[1]["code"] == "MANIFEST_ARCHIVE_UNREADABLE"

    # 截断一半的 b.zip
    r2 = tmp_path / "r2"
    full_zip = _make_zip(tmp_path / "tmp.zip", {"ok.txt": b"1234567890" * 50}).read_bytes()
    _write_file(r2 / "b.zip", full_zip[: len(full_zip) // 2])
    assert run_cli(["manifest", "build", "--job", "job-u2", "--root", str(r2)])[1]["code"] == "MANIFEST_ARCHIVE_UNREADABLE"

    # 截断的 c.tar.gz
    r3 = tmp_path / "r3"
    full_tgz = _make_tar(tmp_path / "tmp.tar.gz", {"ok.txt": b"1234567890" * 50}, "w:gz").read_bytes()
    _write_file(r3 / "c.tar.gz", full_tgz[: len(full_tgz) // 2])
    assert run_cli(["manifest", "build", "--job", "job-u3", "--root", str(r3)])[1]["code"] == "MANIFEST_ARCHIVE_UNREADABLE"

    # 内容是文本的 d.tar
    r4 = tmp_path / "r4"
    _write_file(r4 / "d.tar", b"just plain text")
    code4, res4 = run_cli(["manifest", "build", "--job", "job-u4", "--root", str(r4)])
    assert code4 == 1
    assert res4["code"] == "MANIFEST_ARCHIVE_UNREADABLE"
    assert res4["detail"]["hits"] == [{"path": "d.tar"}]

    # 加密标志位 zip
    r5 = tmp_path / "r5"
    _make_zip(r5 / "enc.zip", {"ok.txt": b"hello"}, encrypt_first=True)
    code5, res5 = run_cli(["manifest", "build", "--job", "job-u5", "--root", str(r5)])
    assert code5 == 1
    assert res5["code"] == "MANIFEST_ARCHIVE_UNREADABLE"

    # 不是 tar 的单独 model.gz -> 当普通文件，OK
    r6 = tmp_path / "r6"
    r6.mkdir()
    with gzip.open(r6 / "model.gz", "wb") as gf:
        gf.write(b"raw-weights-not-a-tar")
    code6, res6 = run_cli(["manifest", "build", "--job", "job-u6", "--root", str(r6)])
    assert code6 == 0
    assert res6["code"] == "OK"
    assert res6["detail"]["files"] == 1


# ---------------------------------------------------------------------------
# 5. hits 50 条上限、命中文件不打开内容
# ---------------------------------------------------------------------------


def test_hits_capped_at_50(tmp_path, run_cli):
    root = tmp_path / "proj"
    for i in range(60):
        _write_file(root / "holdout" / f"f_{i:02d}.txt", b"x")

    code, res = run_cli(["manifest", "build", "--job", "job-cap", "--root", str(root)])
    assert code == 1
    assert res["code"] == "MANIFEST_HOLDOUT_BLOCKED"
    hits = res["detail"]["hits"]
    assert len(hits) == 50
    for item in hits:
        assert set(item.keys()) == {"path", "member", "rule"}
        assert item["member"] is None
        assert item["rule"] == "controlled"


def test_matched_file_content_is_never_opened(tmp_path, run_cli, monkeypatch):
    root = tmp_path / "proj"
    forbidden_zip = _make_zip(root / "x_answers.zip", {"a.txt": b"1"})
    holdout_zip = _make_zip(root / "holdout" / "data.zip", {"a.txt": b"1"})
    opened_paths: list[str] = []
    real_open = builtins.open

    def spy_open(file, *args, **kwargs):
        try:
            opened_paths.append(os.fspath(file))
        except TypeError:
            pass
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", spy_open)

    code, res = run_cli(["manifest", "build", "--job", "job-noopen", "--root", str(root)])
    assert code == 1
    assert res["code"] == "MANIFEST_FORBIDDEN"
    assert str(forbidden_zip) not in opened_paths
    assert str(holdout_zip) not in opened_paths


# ---------------------------------------------------------------------------
# 6. 落盘、重建删旧 preflight.json、sha256 与遍历顺序无关
# ---------------------------------------------------------------------------


def test_build_creates_job_deletes_old_preflight_and_deterministic_sha(tmp_path, state_dir, run_cli):
    root = tmp_path / "proj"
    _write_file(root / "b.py", b"b")
    _write_file(root / "a.py", b"a")
    _write_file(root / "sub/c.py", b"c")

    code1, res1 = run_cli(["manifest", "build", "--job", "job-det", "--root", str(root)])
    assert code1 == 0
    job_rec = load_job(state_dir, "job-det")
    assert job_rec["state"] == "NEW"
    assert job_rec["attempt"] == 0
    assert job_rec["fetched"] is False

    # 写入旧的 preflight.json 与 prereg_check.json，重建后应被删除
    job_dir = state_dir / "jobs" / "job-det"
    atomic_write_json(job_dir / "preflight.json", {"stale": True})
    atomic_write_json(job_dir / "prereg_check.json", {"stale": True})

    code2, res2 = run_cli(["manifest", "build", "--job", "job-det", "--root", str(root)])
    assert code2 == 0
    assert res2["detail"]["manifest_sha256"] == res1["detail"]["manifest_sha256"]
    assert not (job_dir / "preflight.json").exists()
    assert not (job_dir / "prereg_check.json").exists()
