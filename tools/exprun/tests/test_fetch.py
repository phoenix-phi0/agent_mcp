"""exprun fetch 与 fetch_job 离线单元测试。"""

from __future__ import annotations

import hashlib
import json
import pathlib
from unittest.mock import patch

import pytest

from exprun import state
from exprun.errors import ExprunError
from exprun.fetch import fetch_job
from exprun.platforms.stub import StubPlatform
from exprun.state import atomic_write_json, load_job


def _seed_job(
    state_dir: pathlib.Path,
    job: str = "exp-001",
    *,
    job_state: str = "DONE",
    attempt: int = 1,
    platform: str | None = "stub",
    remote_id: str | None = "stub-exp-001-1",
    fetched: bool = False,
) -> None:
    record = {
        "job": job,
        "state": job_state,
        "attempt": attempt,
        "platform": platform,
        "remote_id": remote_id,
        "self_stop_requested": True,
        "self_stop": True,
        "fetched": fetched,
        "created": "2026-12-10T01:00:00Z",
        "updated": "2026-12-10T01:00:00Z",
    }
    atomic_write_json(state_dir / "jobs" / job / "job.json", record)


def _seed_stub_run(
    state_dir: pathlib.Path,
    remote_id: str = "stub-exp-001-1",
    *,
    job: str = "exp-001",
    attempt: int = 1,
    phase: str = "DONE",
    outputs: dict[str, bytes] | None = None,
) -> pathlib.Path:
    run_dir = state_dir / "stub_remote" / "runs" / remote_id
    atomic_write_json(
        run_dir / "run.json",
        {
            "job": job,
            "attempt": attempt,
            "phase": phase,
            "instance_alive": False,
            "self_stop": True,
        },
    )
    outputs_dir = run_dir / "outputs"
    outputs_dir.mkdir(parents=True, exist_ok=True)
    if outputs:
        for rel, content in outputs.items():
            target = outputs_dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
    return run_dir


# ---------------------------------------------------------------------------
# 验收 1：一次取完、再 fetch 不调平台、dest 创建与非法 dest
# ---------------------------------------------------------------------------


def test_fetch_complete_once_and_idempotent_refetch(
    tmp_path: pathlib.Path, state_dir: pathlib.Path, run_cli
) -> None:
    big_data = b"A" * (3 * 1024 * 1024 + 123)
    outputs = {
        "metrics.json": b'{"acc": 0.99}\n',
        "sub/nested.bin": b"\x00\x01\x02\x03hello",
        "big.bin": big_data,
    }
    _seed_job(state_dir, job_state="DONE")
    _seed_stub_run(state_dir, outputs=outputs)

    dest = tmp_path / "out_dir"
    code, res = run_cli(["fetch", "--job", "exp-001", "--dest", str(dest)])
    assert code == 0
    assert res["ok"] is True
    assert res["code"] == "OK"
    assert res["detail"]["job"] == "exp-001"
    assert res["detail"]["done_files"] == 3
    assert res["detail"]["total_files"] == 3
    assert res["detail"]["total_bytes"] == sum(len(v) for v in outputs.values())
    assert res["detail"]["done_bytes"] == res["detail"]["total_bytes"]

    for rel, content in outputs.items():
        local_file = dest / rel
        assert local_file.is_file()
        assert local_file.read_bytes() == content
        assert hashlib.sha256(local_file.read_bytes()).hexdigest() == hashlib.sha256(content).hexdigest()

    assert list(dest.rglob("*.part")) == []
    assert load_job(state_dir, "exp-001")["fetched"] is True

    # 再 fetch 不调 read_output / list_outputs
    with (
        patch.object(StubPlatform, "read_output", side_effect=AssertionError("should not read")),
        patch.object(StubPlatform, "list_outputs", side_effect=AssertionError("should not list")),
    ):
        code2, res2 = run_cli(["fetch", "--job", "exp-001", "--dest", str(dest)])
    assert code2 == 0
    assert res2["ok"] is True
    assert res2["code"] == "OK"


def test_fetch_dest_auto_mkdir_and_invalid_dest(
    tmp_path: pathlib.Path, state_dir: pathlib.Path, run_cli
) -> None:
    _seed_job(state_dir, job_state="DONE")
    _seed_stub_run(state_dir, outputs={"a.txt": b"ok"})

    # 自动创建多级目录 a/b/c
    nested_dest = tmp_path / "a" / "b" / "c"
    code, res = run_cli(["fetch", "--job", "exp-001", "--dest", str(nested_dest)])
    assert code == 0
    assert res["code"] == "OK"
    assert (nested_dest / "a.txt").read_bytes() == b"ok"

    # dest 是已存在的普通文件 -> INPUT_INVALID
    regular_file = tmp_path / "not_a_dir"
    regular_file.write_text("file", encoding="utf-8")
    code_f, res_f = run_cli(["fetch", "--job", "exp-001", "--dest", str(regular_file)])
    assert code_f == 1
    assert res_f["code"] == "INPUT_INVALID"

    # dest 在普通文件之下（不可创建）-> INPUT_INVALID
    under_file = regular_file / "sub"
    code_u, res_u = run_cli(["fetch", "--job", "exp-001", "--dest", str(under_file)])
    assert code_u == 1
    assert res_u["code"] == "INPUT_INVALID"

    # dest 含孤立代理字符 -> INPUT_INVALID
    with pytest.raises(ExprunError) as exc_info:
        fetch_job(state_dir, "exp-001", pathlib.Path("bad_\ud800_dest"))
    assert exc_info.value.code == "INPUT_INVALID"


# ---------------------------------------------------------------------------
# 验收 2：假时钟分段、无重叠读取、.part 截断续传
# ---------------------------------------------------------------------------


def test_fetch_segmented_with_fake_clock_and_no_overlap(
    tmp_path: pathlib.Path, state_dir: pathlib.Path, run_cli
) -> None:
    # 5 MiB + 10 bytes => 6 chunks (1 MiB each, last 10 bytes)
    big_data = bytes((i % 251 for i in range(5 * 1024 * 1024 + 10)))
    _seed_job(state_dir, job_state="DONE")
    _seed_stub_run(state_dir, outputs={"model.bin": big_data})

    dest = tmp_path / "dest_seg"
    now = [0.0]
    read_spans: list[tuple[int, int]] = []
    orig_read = StubPlatform.read_output

    def tracked_read(self, remote_id: str, path: str, offset: int, length: int) -> bytes:
        data = orig_read(self, remote_id, path, offset, length)
        read_spans.append((offset, len(data)))
        now[0] += 40.0
        return data

    with patch.object(StubPlatform, "read_output", tracked_read):
        # 第一次：0->40->80->120 (>=90)，读 3 块后 PARTIAL
        res1 = fetch_job(state_dir, "exp-001", dest, budget_seconds=90.0, clock=lambda: now[0])
        assert res1["ok"] is True
        assert res1["code"] == "PARTIAL"
        assert res1["retryable"] is True
        assert res1["action"] == "fetch"
        assert res1["detail"]["done_bytes"] == 3 * 1024 * 1024
        assert res1["detail"]["done_files"] == 0

        fetch_json = json.loads((state_dir / "jobs" / "exp-001" / "fetch.json").read_text(encoding="utf-8"))
        assert fetch_json["files"][0]["done_bytes"] == 3 * 1024 * 1024
        assert fetch_json["complete"] is False

        # 第二次：读剩余 3 块（或再 PARTIAL 后第三次 OK）
        res2 = fetch_job(state_dir, "exp-001", dest, budget_seconds=90.0, clock=lambda: now[0])
        if res2["code"] == "PARTIAL":
            res2 = fetch_job(state_dir, "exp-001", dest, budget_seconds=90.0, clock=lambda: now[0])
        assert res2["ok"] is True
        assert res2["code"] == "OK"

    # 校验无重叠且覆盖全文件
    cursor = 0
    for offset, length in read_spans:
        assert offset == cursor
        cursor += length
    assert cursor == len(big_data)
    assert (dest / "model.bin").read_bytes() == big_data
    assert list(dest.rglob("*.part")) == []


def test_fetch_partial_cli_exit_code_zero_and_part_truncation(
    tmp_path: pathlib.Path, state_dir: pathlib.Path, run_cli
) -> None:
    data = b"X" * (2 * 1024 * 1024 + 500)
    _seed_job(state_dir, job_state="DONE")
    _seed_stub_run(state_dir, outputs={"data.bin": data})

    dest = tmp_path / "dest_trunc"
    now = [0.0]
    orig_read = StubPlatform.read_output

    def slow_read(self, remote_id: str, path: str, offset: int, length: int) -> bytes:
        now[0] += 50.0
        return orig_read(self, remote_id, path, offset, length)

    # budget 40 -> 读完第 1 块后 clock=50>=40 -> CLI 返回退出码 0 且 code=PARTIAL
    with (
        patch("exprun.fetch.time.monotonic", side_effect=lambda: now[0]),
        patch.object(StubPlatform, "read_output", slow_read),
    ):
        code, res = run_cli(["fetch", "--job", "exp-001", "--dest", str(dest), "--budget-seconds", "40"])
    assert code == 0
    assert res["ok"] is True
    assert res["code"] == "PARTIAL"
    assert res["retryable"] is True
    assert res["action"] == "fetch"

    # 人为往 .part 多写几个字节
    part_file = dest / "data.bin.part"
    assert part_file.is_file()
    with open(part_file, "ab") as f:
        f.write(b"GARBAGE_BYTES")

    # 续传：截断到 done_bytes 后继续取完
    code2, res2 = run_cli(["fetch", "--job", "exp-001", "--dest", str(dest)])
    assert code2 == 0
    assert res2["code"] == "OK"
    assert (dest / "data.bin").read_bytes() == data
    assert not part_file.exists()


# ---------------------------------------------------------------------------
# 验收 3：0 字节文件、短读、sha256 不符、不安全路径
# ---------------------------------------------------------------------------


def test_fetch_zero_byte_file_and_only_empty_files(
    tmp_path: pathlib.Path, state_dir: pathlib.Path, run_cli
) -> None:
    _seed_job(state_dir, job="exp-empty1", job_state="DONE", remote_id="stub-exp-empty1-1")
    _seed_stub_run(
        state_dir,
        remote_id="stub-exp-empty1-1",
        job="exp-empty1",
        outputs={"empty.log": b"", "data.txt": b"hello"},
    )

    read_paths: list[str] = []
    orig_read = StubPlatform.read_output

    def spy_read(self, remote_id: str, path: str, offset: int, length: int) -> bytes:
        read_paths.append(path)
        return orig_read(self, remote_id, path, offset, length)

    dest1 = tmp_path / "dest1"
    with patch.object(StubPlatform, "read_output", spy_read):
        code, res = run_cli(["fetch", "--job", "exp-empty1", "--dest", str(dest1)])
    assert code == 0
    assert res["code"] == "OK"
    assert res["detail"]["done_files"] == 2
    assert (dest1 / "empty.log").is_file()
    assert (dest1 / "empty.log").stat().st_size == 0
    assert (dest1 / "data.txt").read_bytes() == b"hello"
    assert "empty.log" not in read_paths

    # 只有空文件时也返回 OK
    _seed_job(state_dir, job="exp-empty2", job_state="DONE", remote_id="stub-exp-empty2-1")
    _seed_stub_run(
        state_dir,
        remote_id="stub-exp-empty2-1",
        job="exp-empty2",
        outputs={"only_empty.log": b""},
    )
    dest2 = tmp_path / "dest2"
    code2, res2 = run_cli(["fetch", "--job", "exp-empty2", "--dest", str(dest2)])
    assert code2 == 0
    assert res2["code"] == "OK"
    assert res2["detail"]["done_files"] == 1
    assert (dest2 / "only_empty.log").stat().st_size == 0


def test_fetch_short_read_fails_with_bounded_calls_and_preserves_other_files(
    tmp_path: pathlib.Path, state_dir: pathlib.Path, run_cli
) -> None:
    _seed_job(state_dir, job_state="DONE")
    _seed_stub_run(state_dir, outputs={"a_ok.txt": b"good", "b_short.txt": b"1234"})

    orig_list = StubPlatform.list_outputs
    read_calls = [0]
    orig_read = StubPlatform.read_output

    def fake_list(self, remote_id: str) -> list[dict]:
        items = orig_list(self, remote_id)
        for item in items:
            if item["path"] == "b_short.txt":
                item["size"] = 10
        return items

    def counting_read(self, remote_id: str, path: str, offset: int, length: int) -> bytes:
        read_calls[0] += 1
        return orig_read(self, remote_id, path, offset, length)

    dest = tmp_path / "dest_short"
    with (
        patch.object(StubPlatform, "list_outputs", fake_list),
        patch.object(StubPlatform, "read_output", counting_read),
    ):
        code, res = run_cli(["fetch", "--job", "exp-001", "--dest", str(dest)])

    assert code == 1
    assert res["code"] == "FETCH_FAILED"
    assert res["retryable"] is True
    assert read_calls[0] <= 5  # 有限次返回，不死循环
    assert (dest / "a_ok.txt").read_bytes() == b"good"
    assert not (dest / "b_short.txt.part").exists()

    fetch_json = json.loads((state_dir / "jobs" / "exp-001" / "fetch.json").read_text(encoding="utf-8"))
    by_path = {f["path"]: f for f in fetch_json["files"]}
    assert by_path["a_ok.txt"]["complete"] is True
    assert by_path["b_short.txt"]["done_bytes"] == 0
    assert by_path["b_short.txt"]["complete"] is False


def test_fetch_sha256_mismatch_clears_file_progress(
    tmp_path: pathlib.Path, state_dir: pathlib.Path, run_cli
) -> None:
    _seed_job(state_dir, job_state="DONE")
    _seed_stub_run(state_dir, outputs={"bad.bin": b"hello"})

    orig_list = StubPlatform.list_outputs

    def bad_sha_list(self, remote_id: str) -> list[dict]:
        items = orig_list(self, remote_id)
        items[0]["sha256"] = "0" * 64
        return items

    dest = tmp_path / "dest_sha"
    with patch.object(StubPlatform, "list_outputs", bad_sha_list):
        code, res = run_cli(["fetch", "--job", "exp-001", "--dest", str(dest)])

    assert code == 1
    assert res["code"] == "FETCH_FAILED"
    assert res["retryable"] is True
    assert not (dest / "bad.bin.part").exists()
    assert not (dest / "bad.bin").exists()
    fetch_json = json.loads((state_dir / "jobs" / "exp-001" / "fetch.json").read_text(encoding="utf-8"))
    assert fetch_json["files"][0]["done_bytes"] == 0


@pytest.mark.parametrize("bad_path", ["../escape.txt", "/etc/passwd", "sub\\win.txt"])
def test_fetch_unsafe_remote_path_rejected(
    tmp_path: pathlib.Path, state_dir: pathlib.Path, run_cli, bad_path: str
) -> None:
    _seed_job(state_dir, job_state="DONE")
    _seed_stub_run(state_dir, outputs={})

    dest = tmp_path / "sandbox" / "dest"
    with patch.object(
        StubPlatform,
        "list_outputs",
        return_value=[{"path": bad_path, "size": 3, "sha256": None}],
    ):
        code, res = run_cli(["fetch", "--job", "exp-001", "--dest", str(dest)])

    assert code == 1
    assert res["code"] == "FETCH_FAILED"
    assert res["retryable"] is False
    assert res["action"] == "ask_human"
    assert not (tmp_path / "sandbox" / "escape.txt").exists()


# ---------------------------------------------------------------------------
# 验收 4：状态限制、remote_id 为空、换 dest、budget 范围、读失败保留进度
# ---------------------------------------------------------------------------


def test_fetch_state_and_remote_id_conflicts(
    tmp_path: pathlib.Path, state_dir: pathlib.Path, run_cli
) -> None:
    dest = tmp_path / "dest"

    # RUNNING -> JOB_STATE_CONFLICT
    _seed_job(state_dir, job="exp-run", job_state="RUNNING", remote_id="stub-exp-run-1")
    code, res = run_cli(["fetch", "--job", "exp-run", "--dest", str(dest)])
    assert code == 1
    assert res["code"] == "JOB_STATE_CONFLICT"

    # STOPPED 且 remote_id 为 null -> JOB_STATE_CONFLICT 且不调 list_outputs
    _seed_job(state_dir, job="exp-stop", job_state="STOPPED", remote_id=None)
    with patch.object(StubPlatform, "list_outputs", side_effect=AssertionError("should not list")):
        code2, res2 = run_cli(["fetch", "--job", "exp-stop", "--dest", str(dest)])
    assert code2 == 1
    assert res2["code"] == "JOB_STATE_CONFLICT"


def test_fetch_dest_conflict_during_partial_and_after_fetched(
    tmp_path: pathlib.Path, state_dir: pathlib.Path, run_cli
) -> None:
    data = b"Z" * (2 * 1024 * 1024 + 10)
    _seed_job(state_dir, job_state="DONE")
    _seed_stub_run(state_dir, outputs={"out.bin": data})

    d1 = tmp_path / "d1"
    d2 = tmp_path / "d2"
    now = [0.0]
    orig_read = StubPlatform.read_output

    def slow_read(self, remote_id: str, path: str, offset: int, length: int) -> bytes:
        now[0] += 50.0
        return orig_read(self, remote_id, path, offset, length)

    # PARTIAL 到 d1
    with (
        patch("exprun.fetch.time.monotonic", side_effect=lambda: now[0]),
        patch.object(StubPlatform, "read_output", slow_read),
    ):
        code, res = run_cli(["fetch", "--job", "exp-001", "--dest", str(d1), "--budget-seconds", "40"])
    assert code == 0
    assert res["code"] == "PARTIAL"

    # 换 d2 续传 -> JOB_STATE_CONFLICT
    code_c, res_c = run_cli(["fetch", "--job", "exp-001", "--dest", str(d2)])
    assert code_c == 1
    assert res_c["code"] == "JOB_STATE_CONFLICT"

    # 用 d1 取完 -> OK
    code_ok, res_ok = run_cli(["fetch", "--job", "exp-001", "--dest", str(d1)])
    assert code_ok == 0
    assert res_ok["code"] == "OK"
    assert load_job(state_dir, "exp-001")["fetched"] is True

    # fetched=True 后换 d2 -> JOB_STATE_CONFLICT（不调平台，d2 无产出文件）
    with (
        patch.object(StubPlatform, "list_outputs", side_effect=AssertionError("should not list")),
        patch.object(StubPlatform, "read_output", side_effect=AssertionError("should not read")),
    ):
        code_c2, res_c2 = run_cli(["fetch", "--job", "exp-001", "--dest", str(d2)])
    assert code_c2 == 1
    assert res_c2["code"] == "JOB_STATE_CONFLICT"
    assert not (d2 / "out.bin").exists()

    # 再 fetch 到 d1 -> OK
    code_ok2, res_ok2 = run_cli(["fetch", "--job", "exp-001", "--dest", str(d1)])
    assert code_ok2 == 0
    assert res_ok2["code"] == "OK"


@pytest.mark.parametrize("bad_budget", ["0", "-1", "91", "nan", "inf"])
def test_fetch_budget_out_of_range_returns_usage(
    tmp_path: pathlib.Path, state_dir: pathlib.Path, run_cli, bad_budget: str
) -> None:
    _seed_job(state_dir, job_state="DONE")
    code, res = run_cli(
        ["fetch", "--job", "exp-001", "--dest", str(tmp_path / "d"), "--budget-seconds", bad_budget]
    )
    assert code == 1
    assert res["code"] == "USAGE"


def test_fetch_platform_error_preserves_progress(
    tmp_path: pathlib.Path, state_dir: pathlib.Path, run_cli
) -> None:
    data = b"P" * (2 * 1024 * 1024 + 100)
    _seed_job(state_dir, job_state="DONE")
    _seed_stub_run(state_dir, outputs={"p.bin": data})

    dest = tmp_path / "dest_err"
    orig_read = StubPlatform.read_output
    calls = [0]

    def fail_second_read(self, remote_id: str, path: str, offset: int, length: int) -> bytes:
        calls[0] += 1
        if calls[0] == 2:
            raise ExprunError("PLATFORM_ERROR", detail={"op": "read_output"})
        return orig_read(self, remote_id, path, offset, length)

    with patch.object(StubPlatform, "read_output", fail_second_read):
        code, res = run_cli(["fetch", "--job", "exp-001", "--dest", str(dest)])

    assert code == 1
    assert res["code"] == "PLATFORM_ERROR"
    assert res["retryable"] is True

    fetch_json = json.loads((state_dir / "jobs" / "exp-001" / "fetch.json").read_text(encoding="utf-8"))
    assert fetch_json["files"][0]["done_bytes"] == 1024 * 1024
    assert (dest / "p.bin.part").stat().st_size == 1024 * 1024

    # 恢复后继续取完，且只读剩余部分
    code2, res2 = run_cli(["fetch", "--job", "exp-001", "--dest", str(dest)])
    assert code2 == 0
    assert res2["code"] == "OK"
    assert (dest / "p.bin").read_bytes() == data


def test_fetch_job_not_found_and_lock_busy(
    tmp_path: pathlib.Path, state_dir: pathlib.Path, run_cli
) -> None:
    dest = tmp_path / "dest_err2"
    code, res = run_cli(["fetch", "--job", "no-such-job", "--dest", str(dest)])
    assert code == 1
    assert res["code"] == "JOB_NOT_FOUND"

    _seed_job(state_dir, job_state="DONE")
    with state.job_lock(state_dir, "exp-001"):
        with pytest.raises(ExprunError) as exc_info:
            with patch("exprun.fetch.state.job_lock", side_effect=ExprunError("LOCK_BUSY", retryable=True)):
                fetch_job(state_dir, "exp-001", dest)
        assert exc_info.value.code == "LOCK_BUSY"
