"""第4项补充：manifest build / verify 的边界、优先级与组合测试。"""

from __future__ import annotations

import hashlib
import os
import pathlib

import pytest

from exprun.state import job_lock, load_job, read_json, save_job


def _write_file(path: pathlib.Path, content: bytes = b"hello") -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_manifest_sha_independent_of_directory_iteration_order(tmp_path, run_cli, monkeypatch):
    root = tmp_path / "proj"
    for n in ["b.py", "a.py", "sub/z.py", "sub/y.py", "c/d.py"]:
        _write_file(root / n, n.encode())
    _, r1 = run_cli(["manifest", "build", "--job", "ord-one", "--root", str(root)])

    real_scandir, real_listdir = os.scandir, os.listdir

    class _Rev:
        def __init__(self, it):
            self._items = list(it)[::-1]

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def __iter__(self):
            return iter(self._items)

    monkeypatch.setattr(os, "scandir", lambda *a, **k: _Rev(real_scandir(*a, **k)))
    monkeypatch.setattr(os, "listdir", lambda *a, **k: real_listdir(*a, **k)[::-1])
    code, r2 = run_cli(["manifest", "build", "--job", "ord-two", "--root", str(root)])
    assert code == 0
    assert r2["detail"]["manifest_sha256"] == r1["detail"]["manifest_sha256"]


def test_same_file_via_multiple_dir_symlinks_recorded_under_each_path(tmp_path, state_dir, run_cli):
    root = tmp_path / "proj"
    _write_file(root / "real/code.py", b"print(1)\n")
    os.symlink(root / "real", root / "l1")
    os.symlink(root / "real", root / "l2")
    code, _ = run_cli(["manifest", "build", "--job", "multi-link", "--root", str(root)])
    assert code == 0
    m = read_json(state_dir / "jobs" / "multi-link" / "manifest.json")
    paths = [f["path"] for f in m["files"]]
    assert paths == sorted(paths)
    for p in ["real/code.py", "l1/code.py", "l2/code.py"]:
        assert p in paths


def test_symlink_target_both_forbidden_and_controlled_reports_forbidden(tmp_path, run_cli):
    root = tmp_path / "proj"
    _write_file(root / "holdout/x_answers.jsonl", b"a")
    os.symlink(root / "holdout", root / "d")
    code, res = run_cli(["manifest", "build", "--job", "link-both", "--root", str(root)])
    assert code == 1
    assert res["code"] == "MANIFEST_FORBIDDEN"


def test_scan_input_invalid_dangling_in_root_precedes_controlled(tmp_path, run_cli):
    root = tmp_path / "proj"
    _write_file(root / "holdout/a.txt", b"h")
    os.symlink(root / "nope.txt", root / "dangling_in")
    code, res = run_cli(["manifest", "build", "--job", "scan-first", "--root", str(root)])
    assert code == 1
    assert res["code"] == "INPUT_INVALID"


def test_prereg_required_precedes_job_state_conflict_each_partial_combo(tmp_path, state_dir, run_cli):
    root = tmp_path / "proj"
    _write_file(root / "a.py", b"a")
    prereg = _write_file(tmp_path / "p.md", b"p")
    sha = _sha(b"p")
    assert run_cli(["manifest", "build", "--job", "pr-first", "--root", str(root)])[0] == 0
    rec = load_job(state_dir, "pr-first")
    rec["state"] = "CONFIRMED"
    with job_lock(state_dir, "pr-first"):
        save_job(state_dir, "pr-first", rec)
    base = ["manifest", "build", "--job", "pr-first", "--root", str(root)]
    for extra in (["--allow-holdout"], ["--prereg", str(prereg)], ["--prereg-sha256", sha]):
        code, res = run_cli(base + extra)
        assert code == 1
        assert res["code"] == "PREREG_REQUIRED"
        assert res["action"] == "fix_input"
    code, res = run_cli(base + ["--allow-holdout", "--prereg", str(prereg), "--prereg-sha256", sha])
    assert res["code"] == "JOB_STATE_CONFLICT"


@pytest.mark.parametrize("rel", ["x_answers.jsonl", "holdout/a.txt", "x_answers.zip"])
def test_matched_file_mode_000_still_reports_manifest_code(tmp_path, run_cli, rel):
    root = tmp_path / "proj"
    p = _write_file(root / rel, b"data")
    p.chmod(0)
    try:
        code, res = run_cli(["manifest", "build", "--job", "mode-zero", "--root", str(root)])
    finally:
        p.chmod(0o644)
    assert code == 1
    expected = "MANIFEST_HOLDOUT_BLOCKED" if "holdout" in rel else "MANIFEST_FORBIDDEN"
    assert res["code"] == expected


def test_verify_nonexistent_job_is_job_not_found(run_cli):
    code, res = run_cli(["manifest", "verify", "--job", "ghost-job"])
    assert code == 1
    assert res["code"] == "JOB_NOT_FOUND"


def test_verify_job_without_manifest_is_manifest_mismatch(state_dir, run_cli):
    with job_lock(state_dir, "no-man"):
        save_job(
            state_dir,
            "no-man",
            {
                "job": "no-man",
                "state": "NEW",
                "attempt": 0,
                "platform": None,
                "remote_id": None,
                "self_stop_requested": None,
                "self_stop": None,
                "fetched": False,
            },
        )
    code, res = run_cli(["manifest", "verify", "--job", "no-man"])
    assert code == 1
    assert res["code"] == "MANIFEST_MISMATCH"


def test_verify_rescan_60_controlled_files_hits_capped_at_50(tmp_path, run_cli):
    root = tmp_path / "proj"
    _write_file(root / "base.txt", b"0")
    assert run_cli(["manifest", "build", "--job", "cap-hits", "--root", str(root)])[0] == 0
    for i in range(60):
        _write_file(root / "holdout" / f"f_{i:02d}.txt", b"x")
    code, res = run_cli(["manifest", "verify", "--job", "cap-hits"])
    assert code == 1
    assert res["code"] == "MANIFEST_HOLDOUT_BLOCKED"
    hits = res["detail"]["hits"]
    assert len(hits) == 50
    assert all(set(h) == {"path", "member", "rule"} for h in hits)


def test_verify_diff_removed_and_changed_capped_at_50(tmp_path, run_cli):
    root = tmp_path / "proj"
    for i in range(60):
        _write_file(root / f"r_{i:02d}.txt", b"a")
        _write_file(root / f"c_{i:02d}.txt", b"a")
    assert run_cli(["manifest", "build", "--job", "cap-diff", "--root", str(root)])[0] == 0
    for i in range(60):
        (root / f"r_{i:02d}.txt").unlink()
        _write_file(root / f"c_{i:02d}.txt", b"bb")
    code, res = run_cli(["manifest", "verify", "--job", "cap-diff"])
    assert res["code"] == "MANIFEST_MISMATCH"
    diff = res["detail"]["diff"]
    assert len(diff["removed"]) == 50
    assert len(diff["changed"]) == 50
