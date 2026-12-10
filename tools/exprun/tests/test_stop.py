"""exprun stop 命令的离线单元测试。"""

from __future__ import annotations

import hashlib
import json
import pathlib
import threading
from unittest.mock import patch

import pytest

from exprun import cli, ledger, state
from exprun.platforms import stub as stub_mod
from exprun.state import atomic_write_json, job_lock, load_job


def _write_bytes(path: pathlib.Path, data: bytes) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _write_trace(
    path: pathlib.Path,
    *,
    step: str = "spend_step",
    started: str = "2026-12-10T01:00:00Z",
    decide: str = "同意",
    cost_cap_cny: float | int = 50,
) -> pathlib.Path:
    payload = {
        "events": [
            {
                "type": "task",
                "source": "external",
                "step": step,
                "started": started,
                "role": "HUMAN",
                "format": "exp_spend_v4",
                "result": {
                    "decide": decide,
                    "cost_cap_cny": cost_cap_cny,
                },
            }
        ]
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _setup_preflighted_job(
    tmp_path: pathlib.Path,
    run_cli,
    *,
    job: str = "exp-001",
    platform: str = "stub",
) -> tuple[pathlib.Path, pathlib.Path, pathlib.Path]:
    root = tmp_path / f"proj_{job}"
    _write_bytes(root / "train.py", b"import json\n")

    rc, res = run_cli(["manifest", "build", "--job", job, "--root", str(root)])
    assert rc == 0, res

    spec = {
        "job": job,
        "platform": platform,
        "entry": "train.py",
        "runs": [{"arm": "a", "seed": 1, "eval_sets": []}],
        "max_hours": 2,
        "self_stop": False,
    }
    spec_path = tmp_path / f"spec_{job}.json"
    spec_path.write_text(json.dumps(spec), encoding="utf-8")

    lock_path = tmp_path / f"req_{job}.lock"
    lock_path.write_text("# lock\n", encoding="utf-8")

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
    return root, spec_path, lock_path


def _setup_confirmed_or_running_job(
    tmp_path: pathlib.Path,
    run_cli,
    *,
    job: str = "exp-001",
    platform: str = "stub",
    do_submit: bool = False,
    step: str = "spend_step",
    started: str = "2026-12-10T01:00:00Z",
    cost_cap_cny: float | int = 50,
) -> tuple[pathlib.Path, pathlib.Path, pathlib.Path]:
    root, spec_path, lock_path = _setup_preflighted_job(
        tmp_path, run_cli, job=job, platform=platform
    )
    trace_path = _write_trace(
        tmp_path / f"trace_{job}_{step}.json",
        step=step,
        started=started,
        cost_cap_cny=cost_cap_cny,
    )
    rc, res = run_cli(["confirm", "--job", job, "--trace", str(trace_path)])
    assert rc == 0, res
    if do_submit:
        rc, res = run_cli(["submit", "--job", job])
        assert rc == 0, res
    return root, spec_path, lock_path


_UNSET = object()


def _seed_job(
    state_dir: pathlib.Path,
    job: str = "exp-001",
    *,
    job_state: str = "RUNNING",
    attempt: int = 1,
    platform: str | None = "stub",
    remote_id: str | None | object = _UNSET,
    fetched: bool = False,
) -> None:
    resolved_remote_id = f"stub-{job}-{attempt}" if remote_id is _UNSET else remote_id
    record = {
        "job": job,
        "state": job_state,
        "attempt": attempt,
        "platform": platform,
        "remote_id": resolved_remote_id,
        "self_stop_requested": False,
        "self_stop": False,
        "fetched": fetched,
        "created": "2026-12-10T01:00:00Z",
        "updated": "2026-12-10T01:00:00Z",
    }
    atomic_write_json(state_dir / "jobs" / job / "job.json", record)


def _seed_ledger(state_dir: pathlib.Path, entries: list[dict], seq: int = 1) -> None:
    atomic_write_json(state_dir / "ledger.json", {"seq": seq, "entries": entries})


def _make_entry(
    entry_id: str = "e000001",
    job: str = "exp-001",
    entry_state: str = "RESERVED",
    amount_cny: float | int = 50,
    started: str = "2026-12-10T01:00:00Z",
) -> dict:
    return {
        "entry_id": entry_id,
        "trace_realpath": f"/tmp/{job}_{entry_id}.json",
        "step": "spend_step",
        "started": started,
        "job": job,
        "amount_cny": amount_cny,
        "state": entry_state,
        "settled_cny": None,
        "cost_known": None,
        "created": "2026-12-10T01:00:00Z",
        "updated": "2026-12-10T01:00:00Z",
    }


def _file_sha256(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _read_calls(state_dir: pathlib.Path) -> list[dict]:
    calls_path = state_dir / "stub_remote" / "calls.jsonl"
    if not calls_path.exists():
        return []
    return [
        json.loads(line)
        for line in calls_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


# ---------------------------------------------------------------------------
# RUNNING / DONE / FAILED + 幂等
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "cost_cny,expected_settled,expected_known",
    [
        (12.5, 12.5, True),
        (None, 50, False),
    ],
)
def test_stop_running_settles_cost_and_stops_instance(
    tmp_path: pathlib.Path,
    state_dir: pathlib.Path,
    run_cli,
    cost_cny,
    expected_settled,
    expected_known,
):
    _setup_confirmed_or_running_job(
        tmp_path, run_cli, job="exp-run", do_submit=True, cost_cap_cny=50
    )
    atomic_write_json(
        state_dir / "stub_remote" / "control.json",
        {"cost_cny": cost_cny},
    )

    rc, res = run_cli(["stop", "--job", "exp-run"])
    assert rc == 0
    assert res["ok"] is True
    assert res["code"] == "OK"
    assert res["detail"] == {
        "job": "exp-run",
        "state": "STOPPED",
        "already": False,
        "noop": False,
        "instance_stopped": True,
        "settled_cny": expected_settled,
        "cost_known": expected_known,
        "fetched": False,
    }

    job_rec = load_job(state_dir, "exp-run")
    assert job_rec["state"] == "STOPPED"

    run_rec = json.loads(
        (state_dir / "stub_remote" / "runs" / "stub-exp-run-1" / "run.json").read_text(
            encoding="utf-8"
        )
    )
    assert run_rec["instance_alive"] is False

    assert ledger.active_entry(state_dir, "exp-run") is None
    ledger_data = json.loads((state_dir / "ledger.json").read_text(encoding="utf-8"))
    assert len(ledger_data["entries"]) == 1
    e = ledger_data["entries"][0]
    assert e["state"] == "SETTLED"
    assert e["settled_cny"] == expected_settled
    assert e["cost_known"] is expected_known


@pytest.mark.parametrize("terminal_state", ["DONE", "FAILED"])
def test_stop_done_and_failed_settles_and_preserves_fetched(
    state_dir: pathlib.Path, run_cli, terminal_state: str
):
    _seed_job(
        state_dir,
        "exp-term",
        job_state=terminal_state,
        fetched=(terminal_state == "DONE"),
    )
    atomic_write_json(
        state_dir / "stub_remote" / "runs" / "stub-exp-term-1" / "run.json",
        {
            "job": "exp-term",
            "attempt": 1,
            "phase": terminal_state,
            "instance_alive": True,
            "self_stop": False,
        },
    )
    _seed_ledger(state_dir, [_make_entry(job="exp-term", entry_state="COMMITTED", amount_cny=30)])

    rc, res = run_cli(["stop", "--job", "exp-term"])
    assert rc == 0
    assert res["detail"] == {
        "job": "exp-term",
        "state": "STOPPED",
        "already": False,
        "noop": False,
        "instance_stopped": True,
        "settled_cny": 30,
        "cost_known": False,
        "fetched": (terminal_state == "DONE"),
    }
    assert load_job(state_dir, "exp-term")["state"] == "STOPPED"


def test_stop_idempotent_second_call_already_true(
    tmp_path: pathlib.Path, state_dir: pathlib.Path, run_cli
):
    _setup_confirmed_or_running_job(tmp_path, run_cli, job="exp-idem", do_submit=True)

    rc1, res1 = run_cli(["stop", "--job", "exp-idem"])
    assert rc1 == 0
    assert res1["detail"]["already"] is False
    assert res1["detail"]["instance_stopped"] is True

    ledger_before = _file_sha256(state_dir / "ledger.json")
    rc2, res2 = run_cli(["stop", "--job", "exp-idem"])
    assert rc2 == 0
    assert res2["ok"] is True
    assert res2["code"] == "OK"
    assert res2["detail"] == {
        "job": "exp-idem",
        "state": "STOPPED",
        "already": True,
        "noop": False,
        "instance_stopped": False,
        "settled_cny": None,
        "cost_known": None,
        "fetched": False,
    }
    assert _file_sha256(state_dir / "ledger.json") == ledger_before
    stop_calls = [c for c in _read_calls(state_dir) if c["op"] == "stop"]
    assert len(stop_calls) == 1


# ---------------------------------------------------------------------------
# CONFIRMED / NEW / STOPPED
# ---------------------------------------------------------------------------


def test_stop_confirmed_releases_entry_without_platform_call(
    tmp_path: pathlib.Path, state_dir: pathlib.Path, run_cli
):
    _setup_confirmed_or_running_job(tmp_path, run_cli, job="exp-conf", do_submit=False)

    with patch("exprun.stop.get_platform") as mock_get_plat:
        rc, res = run_cli(["stop", "--job", "exp-conf"])
    mock_get_plat.assert_not_called()

    assert rc == 0
    assert res["detail"] == {
        "job": "exp-conf",
        "state": "STOPPED",
        "already": False,
        "noop": False,
        "instance_stopped": False,
        "settled_cny": None,
        "cost_known": None,
        "fetched": False,
    }
    assert load_job(state_dir, "exp-conf")["state"] == "STOPPED"
    ledger_data = json.loads((state_dir / "ledger.json").read_text(encoding="utf-8"))
    assert ledger_data["entries"][0]["state"] == "RELEASED"


def test_stop_new_without_entry_is_noop(
    tmp_path: pathlib.Path, state_dir: pathlib.Path, run_cli
):
    _setup_preflighted_job(tmp_path, run_cli, job="exp-new")

    with patch("exprun.stop.get_platform") as mock_get_plat:
        rc, res = run_cli(["stop", "--job", "exp-new"])
    mock_get_plat.assert_not_called()

    assert rc == 0
    assert res["detail"] == {
        "job": "exp-new",
        "state": "NEW",
        "already": False,
        "noop": True,
        "instance_stopped": False,
        "settled_cny": None,
        "cost_known": None,
        "fetched": False,
    }
    assert load_job(state_dir, "exp-new")["state"] == "NEW"


# ---------------------------------------------------------------------------
# SUBMITTING / SUBMIT_FAILED（after_create、before_create、认领 remote_id、异常条目）
# ---------------------------------------------------------------------------


def test_stop_submit_failed_after_create_claims_remote_id_and_allows_fetch(
    tmp_path: pathlib.Path, state_dir: pathlib.Path, run_cli
):
    _setup_confirmed_or_running_job(tmp_path, run_cli, job="exp-after", do_submit=False)
    atomic_write_json(
        state_dir / "stub_remote" / "control.json",
        {"submit_error": "after_create", "cost_cny": 7.5},
    )
    rc_sub, res_sub = run_cli(["submit", "--job", "exp-after"])
    assert rc_sub == 1
    assert res_sub["code"] == "PLATFORM_ERROR"
    assert load_job(state_dir, "exp-after")["remote_id"] is None

    rc, res = run_cli(["stop", "--job", "exp-after"])
    assert rc == 0
    assert res["detail"] == {
        "job": "exp-after",
        "state": "STOPPED",
        "already": False,
        "noop": False,
        "instance_stopped": True,
        "settled_cny": 7.5,
        "cost_known": True,
        "fetched": False,
    }
    job_rec = load_job(state_dir, "exp-after")
    assert job_rec["state"] == "STOPPED"
    assert job_rec["remote_id"] == "stub-exp-after-1"

    # 往该远端放产出后可以 fetch
    _write_bytes(
        state_dir / "stub_remote" / "runs" / "stub-exp-after-1" / "outputs" / "res.txt",
        b"recovered",
    )
    dest = tmp_path / "out_after"
    rc_f, res_f = run_cli(["fetch", "--job", "exp-after", "--dest", str(dest)])
    assert rc_f == 0
    assert res_f["code"] == "OK"
    assert (dest / "res.txt").read_bytes() == b"recovered"


def test_stop_submit_failed_before_create_releases_and_keeps_remote_id_null(
    tmp_path: pathlib.Path, state_dir: pathlib.Path, run_cli
):
    _setup_confirmed_or_running_job(tmp_path, run_cli, job="exp-before", do_submit=False)
    atomic_write_json(
        state_dir / "stub_remote" / "control.json",
        {"submit_error": "before_create"},
    )
    rc_sub, _ = run_cli(["submit", "--job", "exp-before"])
    assert rc_sub == 1

    rc, res = run_cli(["stop", "--job", "exp-before"])
    assert rc == 0
    assert res["detail"] == {
        "job": "exp-before",
        "state": "STOPPED",
        "already": False,
        "noop": False,
        "instance_stopped": False,
        "settled_cny": None,
        "cost_known": None,
        "fetched": False,
    }
    job_rec = load_job(state_dir, "exp-before")
    assert job_rec["state"] == "STOPPED"
    assert job_rec["remote_id"] is None
    ledger_data = json.loads((state_dir / "ledger.json").read_text(encoding="utf-8"))
    assert ledger_data["entries"][0]["state"] == "RELEASED"


def test_stop_submitting_committed_without_remote_returns_ask_human(
    state_dir: pathlib.Path, run_cli
):
    _seed_job(
        state_dir,
        "exp-comm",
        job_state="SUBMITTING",
        attempt=1,
        platform="stub",
        remote_id=None,
    )
    _seed_ledger(state_dir, [_make_entry(job="exp-comm", entry_state="COMMITTED")])
    job_sha = _file_sha256(state_dir / "jobs" / "exp-comm" / "job.json")
    ledger_sha = _file_sha256(state_dir / "ledger.json")

    rc, res = run_cli(["stop", "--job", "exp-comm"])
    assert rc == 1
    assert res["code"] == "JOB_STATE_CONFLICT"
    assert res["action"] == "ask_human"
    assert _file_sha256(state_dir / "jobs" / "exp-comm" / "job.json") == job_sha
    assert _file_sha256(state_dir / "ledger.json") == ledger_sha
    assert _read_calls(state_dir) == []


# ---------------------------------------------------------------------------
# 孤立 RESERVED 清理 & NEW/STOPPED 下 COMMITTED 报错
# ---------------------------------------------------------------------------


def test_stop_releases_orphan_reserved_in_new_then_confirm_succeeds(
    tmp_path: pathlib.Path, state_dir: pathlib.Path, run_cli
):
    _setup_preflighted_job(tmp_path, run_cli, job="exp-orphan-new")
    _seed_ledger(
        state_dir,
        [_make_entry(entry_id="e000001", job="exp-orphan-new", entry_state="RESERVED")],
    )

    rc, res = run_cli(["stop", "--job", "exp-orphan-new"])
    assert rc == 0
    assert res["detail"] == {
        "job": "exp-orphan-new",
        "state": "NEW",
        "already": False,
        "noop": False,
        "instance_stopped": False,
        "settled_cny": None,
        "cost_known": None,
        "fetched": False,
    }
    assert load_job(state_dir, "exp-orphan-new")["state"] == "NEW"
    ledger_data = json.loads((state_dir / "ledger.json").read_text(encoding="utf-8"))
    assert ledger_data["entries"][0]["state"] == "RELEASED"

    # 随后用一份新的批准 confirm 成功
    new_trace = _write_trace(
        tmp_path / "new_trace.json",
        step="spend_step_2",
        started="2026-12-10T02:00:00Z",
        cost_cap_cny=40,
    )
    rc_c, res_c = run_cli(["confirm", "--job", "exp-orphan-new", "--trace", str(new_trace)])
    assert rc_c == 0, res_c
    assert res_c["detail"]["state"] == "CONFIRMED"


def test_stop_releases_orphan_reserved_in_stopped_then_already_true(
    state_dir: pathlib.Path, run_cli
):
    _seed_job(
        state_dir,
        "exp-orphan-stop",
        job_state="STOPPED",
        attempt=1,
        platform=None,
        remote_id=None,
    )
    _seed_ledger(
        state_dir,
        [_make_entry(entry_id="e000001", job="exp-orphan-stop", entry_state="RESERVED")],
    )

    rc1, res1 = run_cli(["stop", "--job", "exp-orphan-stop"])
    assert rc1 == 0
    assert res1["detail"]["already"] is False
    assert res1["detail"]["noop"] is False
    assert res1["detail"]["state"] == "STOPPED"
    assert load_job(state_dir, "exp-orphan-stop")["state"] == "STOPPED"
    ledger_data = json.loads((state_dir / "ledger.json").read_text(encoding="utf-8"))
    assert ledger_data["entries"][0]["state"] == "RELEASED"
    assert _read_calls(state_dir) == []

    rc2, res2 = run_cli(["stop", "--job", "exp-orphan-stop"])
    assert rc2 == 0
    assert res2["detail"]["already"] is True


@pytest.mark.parametrize("job_state", ["NEW", "STOPPED"])
def test_stop_new_or_stopped_with_committed_entry_conflicts(
    state_dir: pathlib.Path, run_cli, job_state: str
):
    _seed_job(
        state_dir,
        "exp-bad-comm",
        job_state=job_state,
        attempt=0,
        platform=None,
        remote_id=None,
    )
    _seed_ledger(state_dir, [_make_entry(job="exp-bad-comm", entry_state="COMMITTED")])
    ledger_sha = _file_sha256(state_dir / "ledger.json")
    job_sha = _file_sha256(state_dir / "jobs" / "exp-bad-comm" / "job.json")

    rc, res = run_cli(["stop", "--job", "exp-bad-comm"])
    assert rc == 1
    assert res["code"] == "JOB_STATE_CONFLICT"
    assert res["action"] == "ask_human"
    assert _file_sha256(state_dir / "ledger.json") == ledger_sha
    assert _file_sha256(state_dir / "jobs" / "exp-bad-comm" / "job.json") == job_sha


# ---------------------------------------------------------------------------
# 不依赖 preflight / 未知或未实现平台 / 缺失情况 / 平台失败
# ---------------------------------------------------------------------------


def test_stop_submitting_without_preflight_files_and_unsupported_platforms(
    tmp_path: pathlib.Path, state_dir: pathlib.Path, run_cli
):
    # 1) SUBMITTING 删掉 job_spec.json 与 preflight.json 仍可停
    _setup_confirmed_or_running_job(tmp_path, run_cli, job="exp-nopre", do_submit=False)
    _seed_job(
        state_dir,
        "exp-nopre",
        job_state="SUBMITTING",
        attempt=1,
        platform="stub",
        remote_id=None,
    )
    (state_dir / "jobs" / "exp-nopre" / "job_spec.json").unlink()
    (state_dir / "jobs" / "exp-nopre" / "preflight.json").unlink()

    rc, res = run_cli(["stop", "--job", "exp-nopre"])
    assert rc == 0
    assert res["detail"]["state"] == "STOPPED"

    # 2) autodl 与未知平台 'nosuch' 的 SUBMIT_FAILED 均 OK + RELEASED + STOPPED
    for idx, plat_name in enumerate(("autodl", "nosuch"), start=1):
        jname = f"exp-plat-{idx}"
        _seed_job(
            state_dir,
            jname,
            job_state="SUBMIT_FAILED",
            attempt=1,
            platform=plat_name,
            remote_id=None,
        )
        _seed_ledger(
            state_dir,
            [_make_entry(entry_id=f"e00001{idx}", job=jname, entry_state="RESERVED")],
            seq=10 + idx,
        )
        rc_p, res_p = run_cli(["stop", "--job", jname])
        assert rc_p == 0, res_p
        assert res_p["detail"]["state"] == "STOPPED"
        assert res_p["detail"]["instance_stopped"] is False
        assert load_job(state_dir, jname)["state"] == "STOPPED"
        assert ledger.active_entry(state_dir, jname) is None


def test_stop_submitting_missing_platform_conflicts(state_dir: pathlib.Path, run_cli):
    _seed_job(
        state_dir,
        "exp-noplat",
        job_state="SUBMITTING",
        attempt=1,
        platform=None,
        remote_id=None,
    )
    _seed_ledger(state_dir, [_make_entry(job="exp-noplat", entry_state="RESERVED")])
    job_sha = _file_sha256(state_dir / "jobs" / "exp-noplat" / "job.json")
    ledger_sha = _file_sha256(state_dir / "ledger.json")

    rc, res = run_cli(["stop", "--job", "exp-noplat"])
    assert rc == 1
    assert res["code"] == "JOB_STATE_CONFLICT"
    assert res["action"] == "ask_human"
    assert _file_sha256(state_dir / "jobs" / "exp-noplat" / "job.json") == job_sha
    assert _file_sha256(state_dir / "ledger.json") == ledger_sha


def test_stop_running_without_ledger_entry_still_stops(
    state_dir: pathlib.Path, run_cli
):
    _seed_job(state_dir, "exp-noentry", job_state="RUNNING")
    atomic_write_json(
        state_dir / "stub_remote" / "runs" / "stub-exp-noentry-1" / "run.json",
        {
            "job": "exp-noentry",
            "attempt": 1,
            "phase": "RUNNING",
            "instance_alive": True,
            "self_stop": False,
        },
    )

    rc, res = run_cli(["stop", "--job", "exp-noentry"])
    assert rc == 0
    assert res["detail"] == {
        "job": "exp-noentry",
        "state": "STOPPED",
        "already": False,
        "noop": False,
        "instance_stopped": True,
        "settled_cny": None,
        "cost_known": None,
        "fetched": False,
    }
    assert load_job(state_dir, "exp-noentry")["state"] == "STOPPED"


def test_stop_platform_error_preserves_state_then_succeeds(
    tmp_path: pathlib.Path, state_dir: pathlib.Path, run_cli
):
    _setup_confirmed_or_running_job(tmp_path, run_cli, job="exp-err", do_submit=True)
    atomic_write_json(
        state_dir / "stub_remote" / "control.json",
        {"stop_error": True},
    )
    job_sha = _file_sha256(state_dir / "jobs" / "exp-err" / "job.json")
    ledger_sha = _file_sha256(state_dir / "ledger.json")

    rc1, res1 = run_cli(["stop", "--job", "exp-err"])
    assert rc1 == 1
    assert res1["code"] == "PLATFORM_ERROR"
    assert res1["retryable"] is True
    assert res1["action"] == "stop"
    assert _file_sha256(state_dir / "jobs" / "exp-err" / "job.json") == job_sha
    assert _file_sha256(state_dir / "ledger.json") == ledger_sha

    atomic_write_json(
        state_dir / "stub_remote" / "control.json",
        {"stop_error": False, "cost_cny": 8.0},
    )
    rc2, res2 = run_cli(["stop", "--job", "exp-err"])
    assert rc2 == 0
    assert res2["detail"]["state"] == "STOPPED"
    assert res2["detail"]["settled_cny"] == 8.0


# ---------------------------------------------------------------------------
# 并发 stop & 重跑流程
# ---------------------------------------------------------------------------


def test_stop_concurrent_barrier_stops_and_settles_once(
    tmp_path: pathlib.Path, state_dir: pathlib.Path, run_cli
):
    _setup_confirmed_or_running_job(tmp_path, run_cli, job="exp-conc", do_submit=True)

    entered = threading.Event()
    release = threading.Event()
    hook_calls = 0
    hook_lock = threading.Lock()

    def _before_stop() -> None:
        nonlocal hook_calls
        with hook_lock:
            hook_calls += 1
        entered.set()
        assert release.wait(timeout=5.0)

    stub_mod.HOOKS["before_stop"] = _before_stop
    try:
        barrier = threading.Barrier(2)
        results: list[tuple[int, dict]] = []
        results_lock = threading.Lock()

        def _worker() -> None:
            barrier.wait(timeout=5.0)
            out = cli.run(["--state-dir", str(state_dir), "stop", "--job", "exp-conc"])
            with results_lock:
                results.append(out)

        t1 = threading.Thread(target=_worker)
        t2 = threading.Thread(target=_worker)
        t1.start()
        t2.start()

        assert entered.wait(timeout=5.0)
        release.set()

        t1.join(timeout=5.0)
        t2.join(timeout=5.0)
    finally:
        stub_mod.HOOKS.pop("before_stop", None)

    assert len(results) == 2
    assert all(rc == 0 and res["ok"] is True for rc, res in results)
    already_flags = [res["detail"]["already"] for _, res in results]
    assert sorted(already_flags) == [False, True]
    assert hook_calls == 1

    stop_calls = [c for c in _read_calls(state_dir) if c["op"] == "stop"]
    assert len(stop_calls) == 1

    ledger_data = json.loads((state_dir / "ledger.json").read_text(encoding="utf-8"))
    settled = [e for e in ledger_data["entries"] if e["state"] == "SETTLED"]
    assert len(settled) == 1


@pytest.mark.parametrize("change_dest_on_rerun", [False, True])
def test_stop_then_reconfirm_submit_and_fetch_new_outputs(
    tmp_path: pathlib.Path,
    state_dir: pathlib.Path,
    run_cli,
    change_dest_on_rerun: bool,
):
    job = f"exp-rerun-{int(change_dest_on_rerun)}"
    _setup_confirmed_or_running_job(
        tmp_path,
        run_cli,
        job=job,
        do_submit=True,
        step="s1",
        started="2026-12-10T01:00:00Z",
    )

    # 第一轮 DONE + fetch + stop
    run1_dir = state_dir / "stub_remote" / "runs" / f"stub-{job}-1"
    run1_json = json.loads((run1_dir / "run.json").read_text(encoding="utf-8"))
    run1_json["phase"] = "DONE"
    atomic_write_json(run1_dir / "run.json", run1_json)
    _write_bytes(run1_dir / "outputs" / "a.txt", b"v1")

    rc, res = run_cli(["status", "--job", job])
    assert rc == 0 and res["detail"]["state"] == "DONE"

    dest1 = tmp_path / f"dest1_{job}"
    rc, res = run_cli(["fetch", "--job", job, "--dest", str(dest1)])
    assert rc == 0 and res["code"] == "OK"
    assert load_job(state_dir, job)["fetched"] is True

    rc, res = run_cli(["stop", "--job", job])
    assert rc == 0 and res["detail"]["state"] == "STOPPED"

    # 第二轮新批准 confirm
    trace2 = _write_trace(
        tmp_path / f"trace2_{job}.json",
        step="s2",
        started="2026-12-10T02:00:00Z",
        cost_cap_cny=60,
    )
    rc, res = run_cli(["confirm", "--job", job, "--trace", str(trace2)])
    assert rc == 0, res
    rec_conf = load_job(state_dir, job)
    assert rec_conf["state"] == "CONFIRMED"
    assert rec_conf["fetched"] is False
    assert rec_conf["remote_id"] is None
    assert not (state_dir / "jobs" / job / "fetch.json").exists()

    # 第二轮 submit
    rc, res = run_cli(["submit", "--job", job])
    assert rc == 0, res
    assert res["detail"]["attempt"] == 2
    assert res["detail"]["remote_id"] == f"stub-{job}-2"

    run2_dir = state_dir / "stub_remote" / "runs" / f"stub-{job}-2"
    run2_json = json.loads((run2_dir / "run.json").read_text(encoding="utf-8"))
    run2_json["phase"] = "DONE"
    atomic_write_json(run2_dir / "run.json", run2_json)
    _write_bytes(run2_dir / "outputs" / "a.txt", b"v2")
    _write_bytes(run2_dir / "outputs" / "b.txt", b"new_b")

    rc, res = run_cli(["status", "--job", job])
    assert rc == 0
    assert res["detail"]["state"] == "DONE"
    assert res["action"] == "fetch"

    dest2 = (tmp_path / f"dest2_{job}") if change_dest_on_rerun else dest1
    rc, res = run_cli(["fetch", "--job", job, "--dest", str(dest2)])
    assert rc == 0, res
    assert res["code"] == "OK"
    assert (dest2 / "a.txt").read_bytes() == b"v2"
    assert (dest2 / "b.txt").read_bytes() == b"new_b"

    rc, res = run_cli(["stop", "--job", job])
    assert rc == 0

    ledger_data = json.loads((state_dir / "ledger.json").read_text(encoding="utf-8"))
    settled = [e for e in ledger_data["entries"] if e["job"] == job and e["state"] == "SETTLED"]
    assert len(settled) == 2


# ---------------------------------------------------------------------------
# 输入校验 / 锁 / 不存在
# ---------------------------------------------------------------------------


def test_stop_error_codes_input_not_found_and_lock_busy(
    state_dir: pathlib.Path, run_cli
):
    rc_bad, res_bad = run_cli(["stop", "--job", "BAD!"])
    assert rc_bad == 1 and res_bad["code"] == "INPUT_INVALID"

    rc_sur, res_sur = run_cli(["stop", "--job", "bad\ud800"])
    assert rc_sur == 1 and res_sur["code"] == "INPUT_INVALID"

    rc_nf, res_nf = run_cli(["stop", "--job", "no-such-job"])
    assert rc_nf == 1 and res_nf["code"] == "JOB_NOT_FOUND"

    _seed_job(state_dir, "exp-locked", job_state="NEW", attempt=0, platform=None, remote_id=None)
    with job_lock(state_dir, "exp-locked"):
        with patch.object(state, "LOCK_TIMEOUT_SECONDS", 0.05):
            # job_lock 默认参数在函数定义时绑定，这里直接 patch _file_lock 的默认或 stop 里调用
            with patch("exprun.state.job_lock", side_effect=lambda sd, j: state._file_lock(sd / "jobs" / j / "lock", 0.05, {"lock": "job", "job": j})):
                rc_lock, res_lock = run_cli(["stop", "--job", "exp-locked"])
    assert rc_lock == 1
    assert res_lock["code"] == "LOCK_BUSY"
