"""exprun status 与 watch（含 watch_job）离线单元测试。"""

from __future__ import annotations

import hashlib
import json
import pathlib
import threading
from unittest.mock import patch

import pytest

from exprun import state
from exprun.errors import ExprunError
from exprun.monitor import watch_job
from exprun.platforms.stub import StubPlatform
from exprun.state import atomic_write_json, load_job


def _seed_job(
    state_dir: pathlib.Path,
    job: str = "exp-001",
    *,
    job_state: str = "RUNNING",
    attempt: int = 1,
    platform: str | None = "stub",
    remote_id: str | None = "stub-exp-001-1",
    fetched: bool = False,
    self_stop: bool | None = True,
) -> None:
    record = {
        "job": job,
        "state": job_state,
        "attempt": attempt,
        "platform": platform,
        "remote_id": remote_id,
        "self_stop_requested": self_stop,
        "self_stop": self_stop,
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
    phase: str = "RUNNING",
    instance_alive: bool = True,
    self_stop: bool = True,
) -> pathlib.Path:
    run_path = state_dir / "stub_remote" / "runs" / remote_id / "run.json"
    atomic_write_json(
        run_path,
        {
            "job": job,
            "attempt": attempt,
            "phase": phase,
            "instance_alive": instance_alive,
            "self_stop": self_stop,
        },
    )
    return run_path


def _tree_content_hash(root: pathlib.Path) -> tuple[list[str], str]:
    files: list[str] = []
    h = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if path.is_file():
            rel = path.relative_to(root).as_posix()
            files.append(rel)
            h.update(rel.encode("utf-8"))
            h.update(b"\x00")
            h.update(path.read_bytes())
            h.update(b"\x00")
    return files, h.hexdigest()


# ---------------------------------------------------------------------------
# status
# ---------------------------------------------------------------------------


def test_status_running_and_transitions_to_done_and_fetched(
    tmp_path: pathlib.Path, run_cli
) -> None:
    state_dir = tmp_path / "state"
    _seed_job(state_dir, job_state="RUNNING")
    run_path = _seed_stub_run(state_dir, phase="RUNNING", instance_alive=True)

    code, res = run_cli(["--state-dir", str(state_dir), "status", "--job", "exp-001"])
    assert code == 0
    assert res["ok"] is True
    assert res["code"] == "OK"
    assert res["action"] == "watch"
    assert res["detail"] == {
        "job": "exp-001",
        "state": "RUNNING",
        "phase": "RUNNING",
        "instance_alive": True,
        "attempt": 1,
        "remote_id": "stub-exp-001-1",
        "fetched": False,
        "self_stop": True,
    }

    # 远端变为 DONE 后，status 落盘 state=DONE 并建议 fetch
    run_data = json.loads(run_path.read_text(encoding="utf-8"))
    run_data["phase"] = "DONE"
    run_data["instance_alive"] = False
    atomic_write_json(run_path, run_data)

    code2, res2 = run_cli(["--state-dir", str(state_dir), "status", "--job", "exp-001"])
    assert code2 == 0
    assert res2["ok"] is True
    assert res2["action"] == "fetch"
    assert res2["detail"]["state"] == "DONE"
    assert res2["detail"]["phase"] == "DONE"
    assert res2["detail"]["instance_alive"] is False
    assert load_job(state_dir, "exp-001")["state"] == "DONE"

    # 标记 fetched=True 后，DONE 不再调平台且 action='stop'
    job_rec = load_job(state_dir, "exp-001")
    job_rec["fetched"] = True
    atomic_write_json(state_dir / "jobs" / "exp-001" / "job.json", job_rec)

    with patch.object(StubPlatform, "poll", side_effect=AssertionError("should not poll")):
        code3, res3 = run_cli(["--state-dir", str(state_dir), "status", "--job", "exp-001"])
    assert code3 == 0
    assert res3["action"] == "stop"
    assert res3["detail"]["phase"] is None
    assert res3["detail"]["instance_alive"] is None
    assert res3["detail"]["fetched"] is True


def test_status_failed_returns_ok_zero_and_action_stop(
    tmp_path: pathlib.Path, run_cli
) -> None:
    state_dir = tmp_path / "state"
    _seed_job(state_dir, job_state="RUNNING")
    _seed_stub_run(state_dir, phase="FAILED", instance_alive=False)

    code, res = run_cli(["--state-dir", str(state_dir), "status", "--job", "exp-001"])
    assert code == 0
    assert res["ok"] is True
    assert res["code"] == "OK"
    assert res["action"] == "stop"
    assert res["detail"]["state"] == "FAILED"
    assert res["detail"]["phase"] == "FAILED"
    assert load_job(state_dir, "exp-001")["state"] == "FAILED"


@pytest.mark.parametrize(
    ("job_state", "expected_action"),
    [
        ("NEW", "none"),
        ("CONFIRMED", "submit"),
        ("SUBMITTING", "retry"),
        ("SUBMIT_FAILED", "retry"),
        ("STOPPED", "none"),
        ("FAILED", "stop"),
    ],
)
def test_status_non_running_states_do_not_poll_platform(
    tmp_path: pathlib.Path,
    run_cli,
    job_state: str,
    expected_action: str,
) -> None:
    state_dir = tmp_path / "state"
    _seed_job(state_dir, job_state=job_state, attempt=0, platform=None, remote_id=None)

    with patch.object(StubPlatform, "poll", side_effect=AssertionError("should not poll")):
        code, res = run_cli(["--state-dir", str(state_dir), "status", "--job", "exp-001"])

    assert code == 0
    assert res["ok"] is True
    assert res["action"] == expected_action
    assert res["detail"]["state"] == job_state
    assert res["detail"]["phase"] is None
    assert res["detail"]["instance_alive"] is None


def test_status_poll_failure_returns_platform_error_and_keeps_state(
    tmp_path: pathlib.Path, run_cli
) -> None:
    state_dir = tmp_path / "state"
    _seed_job(state_dir, job_state="RUNNING", remote_id="stub-exp-001-missing")

    code, res = run_cli(["--state-dir", str(state_dir), "status", "--job", "exp-001"])
    assert code == 1
    assert res["ok"] is False
    assert res["code"] == "PLATFORM_ERROR"
    assert res["retryable"] is True
    assert load_job(state_dir, "exp-001")["state"] == "RUNNING"


def test_status_errors_input_invalid_not_found_and_lock_busy(
    tmp_path: pathlib.Path, run_cli
) -> None:
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)

    # 非法 job / 孤立代理字符 -> INPUT_INVALID
    code_bad, res_bad = run_cli(["--state-dir", str(state_dir), "status", "--job", "bad\ud800"])
    assert code_bad == 1
    assert res_bad["code"] == "INPUT_INVALID"

    # job 不存在 -> JOB_NOT_FOUND
    code_nf, res_nf = run_cli(["--state-dir", str(state_dir), "status", "--job", "exp-404"])
    assert code_nf == 1
    assert res_nf["code"] == "JOB_NOT_FOUND"

    # 锁被占用 -> LOCK_BUSY
    _seed_job(state_dir, job_state="CONFIRMED")
    with state.job_lock(state_dir, "exp-001"):
        with patch("exprun.state.LOCK_TIMEOUT_SECONDS", 0.05):
            # job_lock 默认参数在定义时绑定，这里直接 patch _file_lock 的默认或传入即可
            orig_job_lock = state.job_lock

            def short_lock(sd, j):
                return orig_job_lock(sd, j, timeout=0.05)

            with patch("exprun.state.job_lock", side_effect=short_lock):
                code_busy, res_busy = run_cli(
                    ["--state-dir", str(state_dir), "status", "--job", "exp-001"]
                )
    assert code_busy == 1
    assert res_busy["code"] == "LOCK_BUSY"
    assert res_busy["retryable"] is True


# ---------------------------------------------------------------------------
# watch & watch_job
# ---------------------------------------------------------------------------


def test_watch_is_strictly_readonly_even_when_remote_done(
    tmp_path: pathlib.Path, run_cli
) -> None:
    state_dir = tmp_path / "state"
    _seed_job(state_dir, job_state="RUNNING")
    _seed_stub_run(state_dir, phase="DONE", instance_alive=False)

    lock_path = state_dir / "jobs" / "exp-001" / "lock"
    assert not lock_path.exists()

    files_before, hash_before = _tree_content_hash(state_dir)
    code, res = run_cli(
        [
            "--state-dir",
            str(state_dir),
            "watch",
            "--job",
            "exp-001",
            "--max-seconds",
            "1",
            "--interval",
            "1",
        ]
    )
    files_after, hash_after = _tree_content_hash(state_dir)

    assert code == 0
    assert res["ok"] is True
    assert res["code"] == "OK"
    assert res["action"] == "status"
    assert res["detail"]["phase"] == "DONE"
    assert res["detail"]["timed_out"] is False
    assert res["detail"]["waited_seconds"] == 0
    assert files_after == files_before
    assert hash_after == hash_before
    assert not lock_path.exists()
    assert load_job(state_dir, "exp-001")["state"] == "RUNNING"


def test_watch_not_blocked_by_job_lock(tmp_path: pathlib.Path, run_cli) -> None:
    state_dir = tmp_path / "state"
    _seed_job(state_dir, job_state="RUNNING")
    _seed_stub_run(state_dir, phase="DONE", instance_alive=False)

    locked = threading.Event()
    release = threading.Event()
    holder_err: list[BaseException] = []

    def hold_lock() -> None:
        try:
            with state.job_lock(state_dir, "exp-001"):
                locked.set()
                release.wait(timeout=5.0)
        except BaseException as exc:  # pragma: no cover
            holder_err.append(exc)

    t = threading.Thread(target=hold_lock)
    t.start()
    try:
        assert locked.wait(timeout=2.0)
        code, res = run_cli(["--state-dir", str(state_dir), "watch", "--job", "exp-001"])
        assert code == 0
        assert res["ok"] is True
        assert res["detail"]["phase"] == "DONE"
    finally:
        release.set()
        t.join(timeout=2.0)
    assert holder_err == []


@pytest.mark.parametrize("job_state", ["CONFIRMED", "DONE", "STOPPED"])
def test_watch_non_running_returns_immediately_without_poll(
    tmp_path: pathlib.Path, run_cli, job_state: str
) -> None:
    state_dir = tmp_path / "state"
    _seed_job(state_dir, job_state=job_state)

    with patch.object(StubPlatform, "poll", side_effect=AssertionError("should not poll")):
        code, res = run_cli(["--state-dir", str(state_dir), "watch", "--job", "exp-001"])

    assert code == 0
    assert res["ok"] is True
    assert res["code"] == "OK"
    assert res["action"] == "status"
    assert res["detail"] == {
        "job": "exp-001",
        "state": job_state,
        "phase": None,
        "instance_alive": None,
        "waited_seconds": 0,
        "timed_out": False,
    }


def test_watch_times_out_when_still_running_cli(tmp_path: pathlib.Path, run_cli) -> None:
    state_dir = tmp_path / "state"
    _seed_job(state_dir, job_state="RUNNING")
    _seed_stub_run(state_dir, phase="RUNNING", instance_alive=True)

    code, res = run_cli(
        [
            "--state-dir",
            str(state_dir),
            "watch",
            "--job",
            "exp-001",
            "--max-seconds",
            "1",
            "--interval",
            "1",
        ]
    )
    assert code == 0
    assert res["ok"] is True
    assert res["code"] == "OK"
    assert res["action"] == "watch"
    assert res["detail"]["timed_out"] is True
    assert res["detail"]["phase"] == "RUNNING"
    assert 0 <= res["detail"]["waited_seconds"] <= 1


@pytest.mark.parametrize(
    "extra_args",
    [
        ["--max-seconds", "151"],
        ["--max-seconds", "0"],
        ["--interval", "0"],
        ["--interval", "61"],
    ],
)
def test_watch_out_of_range_returns_usage(
    tmp_path: pathlib.Path, run_cli, extra_args: list[str]
) -> None:
    state_dir = tmp_path / "state"
    _seed_job(state_dir, job_state="CONFIRMED")

    code, res = run_cli(["--state-dir", str(state_dir), "watch", "--job", "exp-001", *extra_args])
    assert code == 1
    assert res["ok"] is False
    assert res["code"] == "USAGE"


def test_watch_job_fake_clock_truncates_last_sleep_and_stops_on_done(
    tmp_path: pathlib.Path,
) -> None:
    state_dir = tmp_path / "state"
    _seed_job(state_dir, job_state="RUNNING")
    run_path = _seed_stub_run(state_dir, phase="RUNNING", instance_alive=True)

    # 1) 一直 RUNNING：max_seconds=150, interval=60 -> sleep 60, 60, 30，poll 4 次
    now = [0.0]
    sleeps: list[float] = []
    poll_count = [0]
    orig_poll = StubPlatform.poll

    def fake_clock() -> float:
        return now[0]

    def fake_sleep(sec: float) -> None:
        sleeps.append(sec)
        now[0] += sec

    def counting_poll(self: StubPlatform, remote_id: str) -> dict:
        poll_count[0] += 1
        return orig_poll(self, remote_id)

    with patch.object(StubPlatform, "poll", counting_poll):
        res = watch_job(
            state_dir,
            "exp-001",
            max_seconds=150.0,
            interval=60.0,
            clock=fake_clock,
            sleep=fake_sleep,
        )

    assert sleeps == [60.0, 60.0, 30.0]
    assert poll_count[0] == 4
    assert res["ok"] is True
    assert res["action"] == "watch"
    assert res["detail"]["timed_out"] is True
    assert res["detail"]["waited_seconds"] == 150.0

    # 2) 第 2 次 sleep 后把远端改成 DONE -> 第 3 次 poll 即返回 timed_out=False
    now2 = [0.0]
    sleeps2: list[float] = []
    poll_count2 = [0]

    def fake_clock2() -> float:
        return now2[0]

    def fake_sleep2(sec: float) -> None:
        sleeps2.append(sec)
        now2[0] += sec
        if len(sleeps2) == 2:
            run_data = json.loads(run_path.read_text(encoding="utf-8"))
            run_data["phase"] = "DONE"
            run_data["instance_alive"] = False
            atomic_write_json(run_path, run_data)

    def counting_poll2(self: StubPlatform, remote_id: str) -> dict:
        poll_count2[0] += 1
        return orig_poll(self, remote_id)

    with patch.object(StubPlatform, "poll", counting_poll2):
        res2 = watch_job(
            state_dir,
            "exp-001",
            max_seconds=150.0,
            interval=60.0,
            clock=fake_clock2,
            sleep=fake_sleep2,
        )

    assert sleeps2 == [60.0, 60.0]
    assert poll_count2[0] == 3
    assert res2["ok"] is True
    assert res2["action"] == "status"
    assert res2["detail"]["timed_out"] is False
    assert res2["detail"]["phase"] == "DONE"
    assert res2["detail"]["waited_seconds"] == 120.0


def test_watch_errors_input_invalid_not_found_and_platform_error(
    tmp_path: pathlib.Path, run_cli
) -> None:
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)

    # CLI 孤立代理字符
    code_bad, res_bad = run_cli(["--state-dir", str(state_dir), "watch", "--job", "bad\ud800"])
    assert code_bad == 1
    assert res_bad["code"] == "INPUT_INVALID"

    # watch_job 直接调用也校验 job
    with pytest.raises(ExprunError) as exc_info:
        watch_job(state_dir, "bad\ud800")
    assert exc_info.value.code == "INPUT_INVALID"

    # JOB_NOT_FOUND
    code_nf, res_nf = run_cli(["--state-dir", str(state_dir), "watch", "--job", "exp-404"])
    assert code_nf == 1
    assert res_nf["code"] == "JOB_NOT_FOUND"

    # PLATFORM_ERROR (retryable=True)
    _seed_job(state_dir, job_state="RUNNING", remote_id="stub-exp-001-missing")
    code_pe, res_pe = run_cli(["--state-dir", str(state_dir), "watch", "--job", "exp-001"])
    assert code_pe == 1
    assert res_pe["code"] == "PLATFORM_ERROR"
    assert res_pe["retryable"] is True
