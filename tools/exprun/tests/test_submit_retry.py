"""exprun submit 与 retry 命令的离线单元测试。"""

from __future__ import annotations

import hashlib
import json
import pathlib
from unittest.mock import patch

import pytest

from exprun import ledger, state
from exprun.platforms import stub as stub_mod
from exprun.platforms.stub import StubPlatform
from exprun.state import atomic_write_json, load_job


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


def _setup_confirmed_job(
    tmp_path: pathlib.Path,
    run_cli,
    *,
    job: str = "exp-001",
    platform: str = "stub",
    self_stop: bool = False,
    eval_sets: list[str] | None = None,
    with_prereg_check: bool = True,
    confirm_job: bool = True,
    resources: dict | None = None,
    max_hours: float = 2,
    cost_cap_cny: float | int = 50,
) -> tuple[pathlib.Path, pathlib.Path, pathlib.Path]:
    root = tmp_path / f"proj_{job}"
    _write_bytes(root / "train.py", b"import json\n")

    rc, res = run_cli(["manifest", "build", "--job", job, "--root", str(root)])
    assert rc == 0, res

    spec = {
        "job": job,
        "platform": platform,
        "entry": "train.py",
        "runs": [{"arm": "a", "seed": 1, "eval_sets": eval_sets or []}],
        "max_hours": max_hours,
        "self_stop": self_stop,
    }
    if resources is not None:
        spec["resources"] = resources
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

    if eval_sets and with_prereg_check:
        prereg = {"eval_scope": {"by_set": {s: ["a@1"] for s in eval_sets}}}
        prereg_bytes = json.dumps(prereg).encode("utf-8")
        prereg_path = _write_bytes(tmp_path / f"prereg_{job}.json", prereg_bytes)
        prereg_sha = hashlib.sha256(prereg_bytes).hexdigest()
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

    trace_path = _write_trace(
        tmp_path / f"trace_{job}.json", step=f"step_{job}", cost_cap_cny=cost_cap_cny
    )
    if confirm_job:
        rc, res = run_cli(["confirm", "--job", job, "--trace", str(trace_path)])
        assert rc == 0, res

    return root, spec_path, trace_path


def _write_control(state_dir: pathlib.Path, control: dict) -> None:
    ctrl_path = state_dir / "stub_remote" / "control.json"
    ctrl_path.parent.mkdir(parents=True, exist_ok=True)
    ctrl_path.write_text(json.dumps(control), encoding="utf-8")


def _read_calls(state_dir: pathlib.Path) -> list[dict]:
    calls_path = state_dir / "stub_remote" / "calls.jsonl"
    if not calls_path.is_file():
        return []
    return [
        json.loads(line)
        for line in calls_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _read_ledger(state_dir: pathlib.Path) -> dict:
    return json.loads((state_dir / "ledger.json").read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def _clear_stub_hooks():
    stub_mod.HOOKS.clear()
    yield
    stub_mod.HOOKS.clear()


def test_submit_normal_and_self_stop_reporting(tmp_path, state_dir, run_cli):
    _setup_confirmed_job(tmp_path, run_cli, job="exp-001", self_stop=True)
    _write_control(state_dir, {"self_stop": True})

    rc, res = run_cli(["submit", "--job", "exp-001"])
    assert rc == 0, res
    assert res["ok"] is True
    assert res["code"] == "OK"
    detail = res["detail"]
    assert detail["job"] == "exp-001"
    assert detail["state"] == "RUNNING"
    assert detail["attempt"] == 1
    assert detail["platform"] == "stub"
    assert detail["remote_id"] == "stub-exp-001-1"
    assert detail["self_stop"] is True
    assert detail["entry_id"].startswith("e")

    rec = load_job(state_dir, "exp-001")
    assert rec["state"] == "RUNNING"
    assert rec["remote_id"] == "stub-exp-001-1"
    assert rec["self_stop"] is True
    assert rec["self_stop_requested"] is True

    calls = _read_calls(state_dir)
    assert [c["op"] for c in calls] == ["submit"]
    entry = ledger.active_entry(state_dir, "exp-001")
    assert entry is not None and entry["state"] == "COMMITTED"


def test_submit_self_stop_unsupported_by_control_still_ok(tmp_path, state_dir, run_cli):
    _setup_confirmed_job(tmp_path, run_cli, job="exp-002", self_stop=True)
    _write_control(state_dir, {"self_stop": False})

    rc, res = run_cli(["submit", "--job", "exp-002"])
    assert rc == 0, res
    assert res["ok"] is True
    assert res["detail"]["self_stop"] is False
    rec = load_job(state_dir, "exp-002")
    assert rec["self_stop"] is False
    assert rec["self_stop_requested"] is True


def test_submit_persists_submitting_before_platform_call(tmp_path, state_dir, run_cli):
    _setup_confirmed_job(tmp_path, run_cli, job="exp-003", self_stop=True)
    observed: dict = {}

    def _before_submit() -> None:
        observed.update(load_job(state_dir, "exp-003"))

    stub_mod.HOOKS["before_submit"] = _before_submit
    rc, res = run_cli(["submit", "--job", "exp-003"])
    assert rc == 0, res
    assert observed["state"] == "SUBMITTING"
    assert observed["platform"] == "stub"
    assert observed["self_stop_requested"] is True
    assert observed["attempt"] == 1


def test_submit_and_retry_autodl_unsupported(tmp_path, state_dir, run_cli):
    # AutoDL 必须显式给价（费用兜底）；给了价才走到占位适配器的 PLATFORM_UNSUPPORTED。
    _setup_confirmed_job(
        tmp_path, run_cli, job="exp-004", platform="autodl",
        resources={"price_cny_per_hour": 2.5},
    )

    rc, res = run_cli(["submit", "--job", "exp-004"])
    assert rc == 1
    assert res["code"] == "PLATFORM_UNSUPPORTED"
    assert res["retryable"] is False
    assert res["action"] == "stop"

    rec = load_job(state_dir, "exp-004")
    assert rec["state"] == "SUBMIT_FAILED"
    assert rec["platform"] == "autodl"
    assert rec["attempt"] == 1
    entry = ledger.active_entry(state_dir, "exp-004")
    assert entry is not None and entry["state"] == "RESERVED"

    rc2, res2 = run_cli(["retry", "--job", "exp-004"])
    assert rc2 == 1
    assert res2["code"] == "PLATFORM_UNSUPPORTED"
    assert res2["retryable"] is False
    assert res2["action"] == "stop"


def test_submit_before_create_then_retry_flow(tmp_path, state_dir, run_cli):
    _setup_confirmed_job(tmp_path, run_cli, job="exp-005", self_stop=True)
    _write_control(state_dir, {"submit_error": "before_create"})

    rc, res = run_cli(["submit", "--job", "exp-005"])
    assert rc == 1
    assert res["code"] == "PLATFORM_ERROR"
    assert res["retryable"] is False
    assert res["action"] == "retry"
    assert load_job(state_dir, "exp-005")["state"] == "SUBMIT_FAILED"

    # control 未改回时 retry 仍失败，retryable=True
    rc2, res2 = run_cli(["retry", "--job", "exp-005"])
    assert rc2 == 1
    assert res2["code"] == "PLATFORM_ERROR"
    assert res2["retryable"] is True
    assert res2["action"] == "retry"
    assert load_job(state_dir, "exp-005")["state"] == "SUBMIT_FAILED"

    # control 改回 none 后 retry 重新提交成功
    _write_control(state_dir, {"submit_error": "none"})
    rc3, res3 = run_cli(["retry", "--job", "exp-005"])
    assert rc3 == 0, res3
    assert res3["code"] == "OK"
    assert res3["detail"]["state"] == "RUNNING"
    assert res3["detail"]["adopted"] is False
    assert res3["detail"]["attempt"] == 3
    entry = ledger.active_entry(state_dir, "exp-005")
    assert entry is not None and entry["state"] == "COMMITTED"
    assert len(_read_ledger(state_dir)["entries"]) == 1


def test_submit_after_create_then_retry_adopts_without_job_spec(tmp_path, state_dir, run_cli):
    _setup_confirmed_job(tmp_path, run_cli, job="exp-006", self_stop=True)
    _write_control(state_dir, {"submit_error": "after_create", "self_stop": False})

    rc, res = run_cli(["submit", "--job", "exp-006"])
    assert rc == 1
    assert res["code"] == "PLATFORM_ERROR"
    assert load_job(state_dir, "exp-006")["state"] == "SUBMIT_FAILED"

    # 删掉 job_spec.json 仍可认领，且 self_stop = self_stop_requested & control.self_stop
    (state_dir / "jobs" / "exp-006" / "job_spec.json").unlink()
    rc2, res2 = run_cli(["retry", "--job", "exp-006"])
    assert rc2 == 0, res2
    assert res2["code"] == "OK"
    assert res2["detail"]["adopted"] is True
    assert res2["detail"]["attempt"] == 1
    assert res2["detail"]["remote_id"] == "stub-exp-006-1"
    assert res2["detail"]["self_stop"] is False
    calls = _read_calls(state_dir)
    assert [c["op"] for c in calls] == ["submit"]


def test_retry_crash_recovery_from_submitting(tmp_path, state_dir, run_cli):
    # 场景 A：SUBMITTING 且远端不存在 -> 重新提交
    _setup_confirmed_job(tmp_path, run_cli, job="exp-007a", self_stop=False)
    job_path_a = state_dir / "jobs" / "exp-007a" / "job.json"
    rec_a = load_job(state_dir, "exp-007a")
    rec_a["state"] = "SUBMITTING"
    rec_a["platform"] = "stub"
    rec_a["attempt"] = 1
    rec_a["self_stop_requested"] = False
    atomic_write_json(job_path_a, rec_a)

    rc, res = run_cli(["retry", "--job", "exp-007a"])
    assert rc == 0, res
    assert res["detail"]["adopted"] is False
    assert res["detail"]["attempt"] == 2
    assert res["detail"]["state"] == "RUNNING"

    # 场景 B：SUBMITTING 且远端已存在 -> 认领
    _setup_confirmed_job(tmp_path, run_cli, job="exp-007b", self_stop=True)
    run_dir = state_dir / "stub_remote" / "runs" / "stub-exp-007b-1"
    run_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_json(
        run_dir / "run.json",
        {
            "job": "exp-007b",
            "attempt": 1,
            "phase": "RUNNING",
            "instance_alive": True,
            "self_stop": True,
        },
    )
    job_path_b = state_dir / "jobs" / "exp-007b" / "job.json"
    rec_b = load_job(state_dir, "exp-007b")
    rec_b["state"] = "SUBMITTING"
    rec_b["platform"] = "stub"
    rec_b["attempt"] = 1
    rec_b["self_stop_requested"] = True
    atomic_write_json(job_path_b, rec_b)

    rc_b, res_b = run_cli(["retry", "--job", "exp-007b"])
    assert rc_b == 0, res_b
    assert res_b["detail"]["adopted"] is True
    assert res_b["detail"]["attempt"] == 1
    assert res_b["detail"]["self_stop"] is True

    # 场景 C：SUBMITTING 但 platform 为 null -> JOB_STATE_CONFLICT(ask_human)
    _setup_confirmed_job(tmp_path, run_cli, job="exp-007c")
    job_path_c = state_dir / "jobs" / "exp-007c" / "job.json"
    rec_c = load_job(state_dir, "exp-007c")
    rec_c["state"] = "SUBMITTING"
    rec_c["platform"] = None
    atomic_write_json(job_path_c, rec_c)

    rc_c, res_c = run_cli(["retry", "--job", "exp-007c"])
    assert rc_c == 1
    assert res_c["code"] == "JOB_STATE_CONFLICT"
    assert res_c["action"] == "ask_human"


def test_submit_and_retry_invalid_states_and_actions(tmp_path, state_dir, run_cli):
    # NEW 状态
    _setup_confirmed_job(tmp_path, run_cli, job="exp-008", confirm_job=False)
    for cmd in ("submit", "retry"):
        rc, res = run_cli([cmd, "--job", "exp-008"])
        assert rc == 1
        assert res["code"] == "JOB_STATE_CONFLICT"
        assert res["action"] == "confirm"
    assert _read_calls(state_dir) == []

    # CONFIRMED 下 retry -> action='submit'
    trace_path = _write_trace(tmp_path / "trace_008.json", step="s008")
    rc, res = run_cli(["confirm", "--job", "exp-008", "--trace", str(trace_path)])
    assert rc == 0, res
    rc, res = run_cli(["retry", "--job", "exp-008"])
    assert rc == 1
    assert res["code"] == "JOB_STATE_CONFLICT"
    assert res["action"] == "submit"

    # RUNNING 下 submit 与 retry -> action='status'
    rc, res = run_cli(["submit", "--job", "exp-008"])
    assert rc == 0, res
    for cmd in ("submit", "retry"):
        rc, res = run_cli([cmd, "--job", "exp-008"])
        assert rc == 1
        assert res["code"] == "JOB_STATE_CONFLICT"
        assert res["action"] == "status"
    assert len(_read_calls(state_dir)) == 1

    # STOPPED/DONE/FAILED 覆盖
    job_path = state_dir / "jobs" / "exp-008" / "job.json"
    for st, expected_action in [("STOPPED", "confirm"), ("DONE", "status"), ("FAILED", "status")]:
        rec = load_job(state_dir, "exp-008")
        rec["state"] = st
        atomic_write_json(job_path, rec)
        for cmd in ("submit", "retry"):
            rc, res = run_cli([cmd, "--job", "exp-008"])
            assert rc == 1
            assert res["code"] == "JOB_STATE_CONFLICT"
            assert res["action"] == expected_action


def test_missing_active_entry_errors_and_retry_does_not_call_find(tmp_path, state_dir, run_cli):
    _setup_confirmed_job(tmp_path, run_cli, job="exp-009")

    # 篡改账本把条目改成 RELEASED
    ledger_path = state_dir / "ledger.json"
    data = _read_ledger(state_dir)
    data["entries"][0]["state"] = "RELEASED"
    atomic_write_json(ledger_path, data)

    rc, res = run_cli(["submit", "--job", "exp-009"])
    assert rc == 1
    assert res["code"] == "SPEND_NOT_APPROVED"
    assert res["action"] == "ask_human"
    assert load_job(state_dir, "exp-009")["state"] == "CONFIRMED"
    assert _read_calls(state_dir) == []

    # 置为 SUBMIT_FAILED 后调 retry，验证不调 platform.find
    job_path = state_dir / "jobs" / "exp-009" / "job.json"
    rec = load_job(state_dir, "exp-009")
    rec["state"] = "SUBMIT_FAILED"
    rec["platform"] = "stub"
    rec["attempt"] = 1
    atomic_write_json(job_path, rec)

    with patch.object(StubPlatform, "find", side_effect=AssertionError("find must not be called")):
        rc2, res2 = run_cli(["retry", "--job", "exp-009"])
    assert rc2 == 1
    assert res2["code"] == "SPEND_NOT_APPROVED"
    assert res2["action"] == "ask_human"
    assert load_job(state_dir, "exp-009")["state"] == "SUBMIT_FAILED"


def test_stale_bindings_after_confirm_override_action_to_stop(tmp_path, state_dir, run_cli):
    root, _, _ = _setup_confirmed_job(
        tmp_path,
        run_cli,
        job="exp-010",
        eval_sets=["dev"],
        with_prereg_check=True,
    )

    # 1. 删 prereg_check.json -> PREREG_REQUIRED(action='stop')
    prereg_check_path = state_dir / "jobs" / "exp-010" / "prereg_check.json"
    prereg_check_backup = prereg_check_path.read_bytes()
    prereg_check_path.unlink()
    rc, res = run_cli(["submit", "--job", "exp-010"])
    assert rc == 1
    assert res["code"] == "PREREG_REQUIRED"
    assert res["action"] == "stop"
    assert load_job(state_dir, "exp-010")["state"] == "CONFIRMED"
    prereg_check_path.write_bytes(prereg_check_backup)

    # 2. 改 root 里文件 -> MANIFEST_MISMATCH(action='stop')
    (root / "train.py").write_text("print('modified')\n", encoding="utf-8")
    rc, res = run_cli(["submit", "--job", "exp-010"])
    assert rc == 1
    assert res["code"] == "MANIFEST_MISMATCH"
    assert res["action"] == "stop"
    assert load_job(state_dir, "exp-010")["state"] == "CONFIRMED"
    assert _read_calls(state_dir) == []
    _write_bytes(root / "train.py", b"import json\n")

    # 3. 删 preflight.json -> PREFLIGHT_STALE(action='stop')
    (state_dir / "jobs" / "exp-010" / "preflight.json").unlink()
    rc, res = run_cli(["submit", "--job", "exp-010"])
    assert rc == 1
    assert res["code"] == "PREFLIGHT_STALE"
    assert res["action"] == "stop"

    # 4. SUBMIT_FAILED(before_create) 后删 job_spec.json 再 retry -> PREFLIGHT_STALE(action='stop')
    _setup_confirmed_job(tmp_path, run_cli, job="exp-011")
    _write_control(state_dir, {"submit_error": "before_create"})
    rc, res = run_cli(["submit", "--job", "exp-011"])
    assert rc == 1 and res["code"] == "PLATFORM_ERROR"
    _write_control(state_dir, {"submit_error": "none"})
    (state_dir / "jobs" / "exp-011" / "job_spec.json").unlink()

    rc2, res2 = run_cli(["retry", "--job", "exp-011"])
    assert rc2 == 1
    assert res2["code"] == "PREFLIGHT_STALE"
    assert res2["action"] == "stop"
    assert load_job(state_dir, "exp-011")["state"] == "SUBMIT_FAILED"
    assert _read_calls(state_dir) == []


def test_submit_and_retry_job_not_found_and_input_invalid(run_cli):
    for cmd in ("submit", "retry"):
        rc, res = run_cli([cmd, "--job", "no-such-job"])
        assert rc == 1
        assert res["code"] == "JOB_NOT_FOUND"

        rc_bad, res_bad = run_cli([cmd, "--job", "bad\ud800job"])
        assert rc_bad == 1
        assert res_bad["code"] == "INPUT_INVALID"


def test_retry_committed_without_remote_raises_conflict(tmp_path, state_dir, run_cli):
    _setup_confirmed_job(tmp_path, run_cli, job="exp-012")
    entry = ledger.active_entry(state_dir, "exp-012")
    assert entry is not None
    ledger.transition(state_dir, entry["entry_id"], "COMMITTED")

    job_path = state_dir / "jobs" / "exp-012" / "job.json"
    rec = load_job(state_dir, "exp-012")
    rec["state"] = "SUBMIT_FAILED"
    rec["platform"] = "stub"
    rec["attempt"] = 1
    atomic_write_json(job_path, rec)

    rc, res = run_cli(["retry", "--job", "exp-012"])
    assert rc == 1
    assert res["code"] == "JOB_STATE_CONFLICT"
    assert res["action"] == "ask_human"
    assert load_job(state_dir, "exp-012")["state"] == "SUBMIT_FAILED"


def test_confirm_cannot_bypass_adopt_and_cause_double_create(tmp_path, state_dir, run_cli):
    _, _, trace_path = _setup_confirmed_job(
        tmp_path, run_cli, job="exp-013", confirm_job=False
    )
    _write_control(state_dir, {"submit_error": "after_create"})

    # 1. 先 confirm 再 submit -> PLATFORM_ERROR 且 state=SUBMIT_FAILED
    rc_conf1, res_conf1 = run_cli(["confirm", "--job", "exp-013", "--trace", str(trace_path)])
    assert rc_conf1 == 0, res_conf1
    assert res_conf1["code"] == "OK"

    rc_sub1, res_sub1 = run_cli(["submit", "--job", "exp-013"])
    assert rc_sub1 == 1
    assert res_sub1["code"] == "PLATFORM_ERROR"
    assert load_job(state_dir, "exp-013")["state"] == "SUBMIT_FAILED"

    # 2. 用同一份流程记录 confirm -> JOB_STATE_CONFLICT, action='retry', state 仍为 SUBMIT_FAILED
    rc_conf2, res_conf2 = run_cli(["confirm", "--job", "exp-013", "--trace", str(trace_path)])
    assert rc_conf2 == 1
    assert res_conf2["code"] == "JOB_STATE_CONFLICT"
    assert res_conf2["action"] == "retry"
    assert load_job(state_dir, "exp-013")["state"] == "SUBMIT_FAILED"

    # 3. 紧接着 submit -> JOB_STATE_CONFLICT
    rc_sub2, res_sub2 = run_cli(["submit", "--job", "exp-013"])
    assert rc_sub2 == 1
    assert res_sub2["code"] == "JOB_STATE_CONFLICT"
    assert res_sub2["action"] == "retry"

    # 4. calls.jsonl 中 op=='submit' 的行恰 1 条
    submit_calls = [c for c in _read_calls(state_dir) if c.get("op") == "submit"]
    assert len(submit_calls) == 1


def test_confirm_while_submitting_returns_conflict_retry(tmp_path, state_dir, run_cli):
    _, _, trace_path = _setup_confirmed_job(
        tmp_path, run_cli, job="exp-014", confirm_job=False
    )
    job_path = state_dir / "jobs" / "exp-014" / "job.json"
    rec = load_job(state_dir, "exp-014")
    rec["state"] = "SUBMITTING"
    atomic_write_json(job_path, rec)

    rc, res = run_cli(["confirm", "--job", "exp-014", "--trace", str(trace_path)])
    assert rc == 1
    assert res["code"] == "JOB_STATE_CONFLICT"
    assert res["action"] == "retry"
    assert load_job(state_dir, "exp-014")["state"] == "SUBMITTING"
