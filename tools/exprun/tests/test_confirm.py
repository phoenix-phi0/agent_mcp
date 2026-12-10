"""exprun confirm 命令的离线单元测试。"""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import threading

import pytest

from exprun import ledger, state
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
    role: str = "HUMAN",
    decide: str = "同意",
    cost_cap_cny: float | int | None = 50,
    omit_cap: bool = False,
) -> pathlib.Path:
    result = {"decide": decide}
    if not omit_cap:
        result["cost_cap_cny"] = cost_cap_cny
    payload = {
        "events": [
            {
                "type": "task",
                "source": "external",
                "step": step,
                "started": started,
                "role": role,
                "format": "exp_spend_v4",
                "result": result,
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
    eval_sets: list[str] | None = None,
    with_prereg_check: bool = True,
) -> tuple[pathlib.Path, pathlib.Path, pathlib.Path]:
    root = tmp_path / f"proj_{job}"
    _write_bytes(root / "train.py", b"import json\n")

    rc, res = run_cli(["manifest", "build", "--job", job, "--root", str(root)])
    assert rc == 0, res

    spec = {
        "job": job,
        "platform": "stub",
        "entry": "train.py",
        "runs": [{"arm": "a", "seed": 1, "eval_sets": eval_sets or []}],
        "max_hours": 2,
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

    if eval_sets and with_prereg_check:
        prereg = {
            "eval_scope": {
                "by_set": {
                    s: ["a@1"] for s in eval_sets
                }
            }
        }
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

    return root, spec_path, lock_path


def _read_ledger(state_dir: pathlib.Path) -> dict:
    return json.loads((state_dir / "ledger.json").read_text(encoding="utf-8"))


# ---- 验收 1：NEW -> CONFIRMED 与同键幂等确认 ----


def test_confirm_new_to_confirmed_and_idempotent(tmp_path, state_dir, run_cli):
    _setup_preflighted_job(tmp_path, run_cli, job="exp-001")
    trace = _write_trace(tmp_path / "trace.json", cost_cap_cny=50)

    rc, res = run_cli(["confirm", "--job", "exp-001", "--trace", str(trace)])
    assert rc == 0
    assert res == {
        "ok": True,
        "code": "OK",
        "retryable": False,
        "action": "none",
        "detail": {
            "job": "exp-001",
            "state": "CONFIRMED",
            "entry_id": "e000001",
            "reserved_cny": 50.0,
            "already": False,
        },
    }

    job_rec = load_job(state_dir, "exp-001")
    assert job_rec["state"] == "CONFIRMED"

    led = _read_ledger(state_dir)
    assert len(led["entries"]) == 1
    assert led["entries"][0]["state"] == "RESERVED"
    assert led["entries"][0]["job"] == "exp-001"
    assert led["entries"][0]["amount_cny"] == 50.0

    # 符号链接指向同一 trace 仍视为同一键，幂等返回 already=True，不写文件
    link_trace = tmp_path / "trace_link.json"
    os.symlink(trace, link_trace)
    before_job_raw = (state_dir / "jobs" / "exp-001" / "job.json").read_bytes()

    rc2, res2 = run_cli(["confirm", "--job", "exp-001", "--trace", str(link_trace)])
    assert rc2 == 0
    assert res2["detail"] == {
        "job": "exp-001",
        "state": "CONFIRMED",
        "entry_id": "e000001",
        "reserved_cny": 50.0,
        "already": True,
    }
    assert len(_read_ledger(state_dir)["entries"]) == 1
    assert (state_dir / "jobs" / "exp-001" / "job.json").read_bytes() == before_job_raw


def test_confirm_recovers_interrupted_reserve_on_new(tmp_path, state_dir, run_cli):
    _setup_preflighted_job(tmp_path, run_cli, job="exp-001")
    trace = _write_trace(tmp_path / "trace.json", cost_cap_cny=30)
    key = (os.path.realpath(trace), "spend_step", "2026-12-10T01:00:00Z")

    # 模拟上次在 ledger.reserve 后、save_job 前中断
    entry, created = ledger.reserve(state_dir, key, "exp-001", 30.0)
    assert created is True
    assert load_job(state_dir, "exp-001")["state"] == "NEW"

    rc, res = run_cli(["confirm", "--job", "exp-001", "--trace", str(trace)])
    assert rc == 0
    assert res["detail"]["entry_id"] == entry["entry_id"]
    assert res["detail"]["already"] is False
    assert load_job(state_dir, "exp-001")["state"] == "CONFIRMED"
    assert len(_read_ledger(state_dir)["entries"]) == 1


# ---- 默认单次花费上限 10 元（人定 2026-12-10） ----


def test_confirm_without_cap_reserves_default_10(tmp_path, state_dir, run_cli):
    _setup_preflighted_job(tmp_path, run_cli, job="exp-001")
    trace = _write_trace(tmp_path / "trace.json", omit_cap=True)

    rc, res = run_cli(["confirm", "--job", "exp-001", "--trace", str(trace)])
    assert rc == 0, res
    assert res["detail"]["reserved_cny"] == 10.0
    assert res["detail"]["already"] is False

    led = _read_ledger(state_dir)
    assert len(led["entries"]) == 1
    assert led["entries"][0]["amount_cny"] == 10.0
    assert led["entries"][0]["state"] == "RESERVED"

    # 幂等重确认仍是 10
    rc2, res2 = run_cli(["confirm", "--job", "exp-001", "--trace", str(trace)])
    assert rc2 == 0
    assert res2["detail"]["reserved_cny"] == 10.0 and res2["detail"]["already"] is True

    # 账本汇总只预留 10 元
    rc3, res3 = run_cli(["ledger"])
    assert rc3 == 0
    assert res3["detail"]["totals"]["reserved_cny"] == 10.0


def test_confirm_null_cap_reserves_default_10(tmp_path, state_dir, run_cli):
    _setup_preflighted_job(tmp_path, run_cli, job="exp-001")
    trace = _write_trace(tmp_path / "trace.json", cost_cap_cny=None)
    rc, res = run_cli(["confirm", "--job", "exp-001", "--trace", str(trace)])
    assert rc == 0, res
    assert res["detail"]["reserved_cny"] == 10.0


def test_confirm_explicit_cap_overrides_default(tmp_path, state_dir, run_cli):
    _setup_preflighted_job(tmp_path, run_cli, job="exp-001")
    trace = _write_trace(tmp_path / "trace.json", cost_cap_cny=25)
    rc, res = run_cli(["confirm", "--job", "exp-001", "--trace", str(trace)])
    assert rc == 0, res
    assert res["detail"]["reserved_cny"] == 25.0
    assert _read_ledger(state_dir)["entries"][0]["amount_cny"] == 25.0


def test_confirm_cap_over_hard_cap_rejected_and_not_reserved(tmp_path, state_dir, run_cli):
    _setup_preflighted_job(tmp_path, run_cli, job="exp-001")
    trace = _write_trace(tmp_path / "trace.json", cost_cap_cny=1000.01)
    rc, res = run_cli(["confirm", "--job", "exp-001", "--trace", str(trace)])
    assert rc == 1
    assert res["code"] == "COST_CAP_INVALID"
    assert not (state_dir / "ledger.json").exists()
    assert load_job(state_dir, "exp-001")["state"] == "NEW"


def test_default_cap_submit_commits_10_cny_with_stub(tmp_path, state_dir, run_cli):
    """默认上限确认后用 stub 平台提交：账本条目 COMMITTED，金额仍是 10 元，不超额。"""
    _setup_preflighted_job(tmp_path, run_cli, job="exp-001")
    trace = _write_trace(tmp_path / "trace.json", omit_cap=True)
    rc, res = run_cli(["confirm", "--job", "exp-001", "--trace", str(trace)])
    assert rc == 0, res

    rc, res = run_cli(["submit", "--job", "exp-001"])
    assert rc == 0, res
    entries = _read_ledger(state_dir)["entries"]
    assert len(entries) == 1
    assert entries[0]["state"] == "COMMITTED"
    assert entries[0]["amount_cny"] == 10.0


def test_default_cap_approval_cannot_be_reused_for_more_budget(tmp_path, state_dir, run_cli):
    """不写上限的批准只预留 10 元；同一批准拿给第二个 job 被拒（SPEND_ALREADY_USED），
    账本上始终只有一条 10 元（不会因为再确认而多出额度）。"""
    _setup_preflighted_job(tmp_path, run_cli, job="exp-001")
    _setup_preflighted_job(tmp_path, run_cli, job="exp-002")
    trace = _write_trace(tmp_path / "trace.json", omit_cap=True)

    rc1, res1 = run_cli(["confirm", "--job", "exp-001", "--trace", str(trace)])
    assert rc1 == 0, res1
    rc2, res2 = run_cli(["confirm", "--job", "exp-002", "--trace", str(trace)])
    assert rc2 == 1 and res2["code"] == "SPEND_ALREADY_USED"
    entries = _read_ledger(state_dir)["entries"]
    assert [e["amount_cny"] for e in entries] == [10.0]


# ---- 验收 2：同一批准给第二个 job -> SPEND_ALREADY_USED ----


def test_confirm_same_approval_for_second_job_fails(tmp_path, state_dir, run_cli):
    _setup_preflighted_job(tmp_path, run_cli, job="exp-001")
    _setup_preflighted_job(tmp_path, run_cli, job="exp-002")
    trace = _write_trace(tmp_path / "trace.json", cost_cap_cny=50)

    rc1, res1 = run_cli(["confirm", "--job", "exp-001", "--trace", str(trace)])
    assert rc1 == 0, res1

    rc2, res2 = run_cli(["confirm", "--job", "exp-002", "--trace", str(trace)])
    assert rc2 == 1
    assert res2["code"] == "SPEND_ALREADY_USED"
    assert load_job(state_dir, "exp-002")["state"] == "NEW"
    assert len(_read_ledger(state_dir)["entries"]) == 1


# ---- 验收 3：绑定失效与 CONFIRMED 无活动条目 ----


def test_confirm_new_binding_failures_keep_original_actions(tmp_path, state_dir, run_cli):
    root, _, _ = _setup_preflighted_job(tmp_path, run_cli, job="exp-001")
    trace = _write_trace(tmp_path / "trace.json")

    # 改 root 文件 -> MANIFEST_MISMATCH (action='manifest_build')
    (root / "train.py").write_bytes(b"import os\n")
    rc, res = run_cli(["confirm", "--job", "exp-001", "--trace", str(trace)])
    assert rc == 1
    assert res["code"] == "MANIFEST_MISMATCH"
    assert res["action"] == "manifest_build"
    assert not (state_dir / "ledger.json").exists()

    # 没做 preflight -> PREFLIGHT_STALE (action='preflight')
    root2 = tmp_path / "proj_2"
    _write_bytes(root2 / "train.py", b"print(1)\n")
    rc, _ = run_cli(["manifest", "build", "--job", "exp-002", "--root", str(root2)])
    assert rc == 0
    rc, res = run_cli(["confirm", "--job", "exp-002", "--trace", str(trace)])
    assert rc == 1
    assert res["code"] == "PREFLIGHT_STALE"
    assert res["action"] == "preflight"
    assert not (state_dir / "ledger.json").exists()

    # 需要 prereg-check 而没做 -> PREREG_REQUIRED (action='prereg_check')
    _setup_preflighted_job(
        tmp_path, run_cli, job="exp-003", eval_sets=["dev"], with_prereg_check=False
    )
    rc, res = run_cli(["confirm", "--job", "exp-003", "--trace", str(trace)])
    assert rc == 1
    assert res["code"] == "PREREG_REQUIRED"
    assert res["action"] == "prereg_check"
    assert not (state_dir / "ledger.json").exists()


def test_confirm_confirmed_binding_failures_override_action_to_stop(tmp_path, state_dir, run_cli):
    root, _, _ = _setup_preflighted_job(
        tmp_path, run_cli, job="exp-001", eval_sets=["dev"], with_prereg_check=True
    )
    trace = _write_trace(tmp_path / "trace.json")
    rc, res = run_cli(["confirm", "--job", "exp-001", "--trace", str(trace)])
    assert rc == 0, res

    # 1) prereg_check.json 被删 -> PREREG_REQUIRED, action='stop'
    prereg_check_path = state_dir / "jobs" / "exp-001" / "prereg_check.json"
    prereg_backup = prereg_check_path.read_bytes()
    prereg_check_path.unlink()
    rc, res = run_cli(["confirm", "--job", "exp-001", "--trace", str(trace)])
    assert rc == 1
    assert res["code"] == "PREREG_REQUIRED"
    assert res["action"] == "stop"
    prereg_check_path.write_bytes(prereg_backup)

    # 2) preflight.json 被删 -> PREFLIGHT_STALE, action='stop'
    preflight_path = state_dir / "jobs" / "exp-001" / "preflight.json"
    preflight_backup = preflight_path.read_bytes()
    preflight_path.unlink()
    rc, res = run_cli(["confirm", "--job", "exp-001", "--trace", str(trace)])
    assert rc == 1
    assert res["code"] == "PREFLIGHT_STALE"
    assert res["action"] == "stop"
    preflight_path.write_bytes(preflight_backup)

    # 3) root 内文件被改 -> MANIFEST_MISMATCH, action='stop'
    (root / "train.py").write_bytes(b"changed()\n")
    rc, res = run_cli(["confirm", "--job", "exp-001", "--trace", str(trace)])
    assert rc == 1
    assert res["code"] == "MANIFEST_MISMATCH"
    assert res["action"] == "stop"
    assert load_job(state_dir, "exp-001")["state"] == "CONFIRMED"


def test_confirm_confirmed_without_active_entry_returns_ask_human(tmp_path, state_dir, run_cli):
    root, _, _ = _setup_preflighted_job(tmp_path, run_cli, job="exp-001")
    trace = _write_trace(tmp_path / "trace.json")
    rc, res = run_cli(["confirm", "--job", "exp-001", "--trace", str(trace)])
    assert rc == 0, res

    # 即使绑定也失效了，仍应先查 active_entry 并返回 JOB_STATE_CONFLICT(action='ask_human')
    (root / "train.py").write_bytes(b"changed()\n")
    led = _read_ledger(state_dir)
    led["entries"][0]["state"] = "RELEASED"
    atomic_write_json(state_dir / "ledger.json", led)

    rc, res = run_cli(["confirm", "--job", "exp-001", "--trace", str(trace)])
    assert rc == 1
    assert res["code"] == "JOB_STATE_CONFLICT"
    assert res["action"] == "ask_human"
    assert load_job(state_dir, "exp-001")["state"] == "CONFIRMED"


def test_confirm_confirmed_with_different_key_returns_conflict(tmp_path, state_dir, run_cli):
    _setup_preflighted_job(tmp_path, run_cli, job="exp-001")
    trace1 = _write_trace(tmp_path / "trace1.json", started="t1")
    trace2 = _write_trace(tmp_path / "trace2.json", started="t2")

    rc, _ = run_cli(["confirm", "--job", "exp-001", "--trace", str(trace1)])
    assert rc == 0

    rc2, res2 = run_cli(["confirm", "--job", "exp-001", "--trace", str(trace2)])
    assert rc2 == 1
    assert res2["code"] == "JOB_STATE_CONFLICT"
    assert load_job(state_dir, "exp-001")["state"] == "CONFIRMED"
    assert len(_read_ledger(state_dir)["entries"]) == 1


# ---- 验收 4：SUBMITTING / SUBMIT_FAILED / RUNNING / DONE / FAILED 拒绝 ----


@pytest.mark.parametrize(
    "bad_state,expected_action",
    [
        ("SUBMITTING", "retry"),
        ("SUBMIT_FAILED", "retry"),
        ("RUNNING", "status"),
        ("DONE", "status"),
        ("FAILED", "status"),
    ],
)
def test_confirm_rejects_non_confirmable_states(
    tmp_path, state_dir, run_cli, bad_state, expected_action
):
    _setup_preflighted_job(tmp_path, run_cli, job="exp-001")
    trace = _write_trace(tmp_path / "trace.json")

    with job_lock(state_dir, "exp-001"):
        rec = load_job(state_dir, "exp-001")
        rec["state"] = bad_state
        state.save_job(state_dir, "exp-001", rec)

    rc, res = run_cli(["confirm", "--job", "exp-001", "--trace", str(trace)])
    assert rc == 1
    assert res["code"] == "JOB_STATE_CONFLICT"
    assert res["action"] == expected_action
    assert load_job(state_dir, "exp-001")["state"] == bad_state


# ---- 验收 5：STOPPED 重跑重置与失败不重置 ----


def test_confirm_stopped_resets_fields_and_deletes_fetch_json(tmp_path, state_dir, run_cli):
    _setup_preflighted_job(tmp_path, run_cli, job="exp-001")
    trace1 = _write_trace(tmp_path / "trace1.json", started="t1", cost_cap_cny=20)
    trace2 = _write_trace(tmp_path / "trace2.json", started="t2", cost_cap_cny=40)

    # 先让 exp-001 确认并把状态改造成 STOPPED（模拟跑过一轮后停机）
    with job_lock(state_dir, "exp-001"):
        rec = load_job(state_dir, "exp-001")
        rec["state"] = "STOPPED"
        rec["fetched"] = True
        rec["platform"] = "stub"
        rec["remote_id"] = "stub-exp-001-1"
        rec["self_stop"] = True
        rec["self_stop_requested"] = True
        rec["attempt"] = 1
        state.save_job(state_dir, "exp-001", rec)

    fetch_path = state_dir / "jobs" / "exp-001" / "fetch.json"
    atomic_write_json(fetch_path, {"complete": True, "files": []})

    # 若新批准已被别的 job 用掉（SPEND_ALREADY_USED），job.json 与 fetch.json 原样不变
    _setup_preflighted_job(tmp_path, run_cli, job="exp-other")
    rc_other, _ = run_cli(["confirm", "--job", "exp-other", "--trace", str(trace1)])
    assert rc_other == 0

    before_job_raw = (state_dir / "jobs" / "exp-001" / "job.json").read_bytes()
    before_fetch_raw = fetch_path.read_bytes()
    rc_fail, res_fail = run_cli(["confirm", "--job", "exp-001", "--trace", str(trace1)])
    assert rc_fail == 1
    assert res_fail["code"] == "SPEND_ALREADY_USED"
    assert (state_dir / "jobs" / "exp-001" / "job.json").read_bytes() == before_job_raw
    assert fetch_path.read_bytes() == before_fetch_raw

    # 用新批准 confirm 成功：删除 fetch.json，重置指定字段，保留 attempt=1
    rc_ok, res_ok = run_cli(["confirm", "--job", "exp-001", "--trace", str(trace2)])
    assert rc_ok == 0
    assert res_ok["detail"]["already"] is False
    assert res_ok["detail"]["reserved_cny"] == 40.0
    assert not fetch_path.exists()

    after = load_job(state_dir, "exp-001")
    assert after["state"] == "CONFIRMED"
    assert after["fetched"] is False
    assert after["platform"] is None
    assert after["remote_id"] is None
    assert after["self_stop"] is None
    assert after["self_stop_requested"] is None
    assert after["attempt"] == 1


# ---- 验收 6：错误先后与边界 ----


def test_confirm_error_order(tmp_path, state_dir, run_cli):
    # 1) job 不存在且 trace 也不存在 -> JOB_NOT_FOUND
    missing_trace = tmp_path / "missing_trace.json"
    rc, res = run_cli(["confirm", "--job", "no-such-job", "--trace", str(missing_trace)])
    assert rc == 1
    assert res["code"] == "JOB_NOT_FOUND"

    # 2) RUNNING 且 trace 无效 -> JOB_STATE_CONFLICT
    _setup_preflighted_job(tmp_path, run_cli, job="exp-001")
    with job_lock(state_dir, "exp-001"):
        rec = load_job(state_dir, "exp-001")
        rec["state"] = "RUNNING"
        state.save_job(state_dir, "exp-001", rec)

    rc, res = run_cli(["confirm", "--job", "exp-001", "--trace", str(missing_trace)])
    assert rc == 1
    assert res["code"] == "JOB_STATE_CONFLICT"
    assert res["action"] == "status"

    # 3) NEW 下：TRACE_INVALID -> SPEND_NOT_APPROVED -> COST_CAP_INVALID
    with job_lock(state_dir, "exp-001"):
        rec = load_job(state_dir, "exp-001")
        rec["state"] = "NEW"
        state.save_job(state_dir, "exp-001", rec)

    rc, res = run_cli(["confirm", "--job", "exp-001", "--trace", str(missing_trace)])
    assert rc == 1
    assert res["code"] == "TRACE_INVALID"

    unapproved = _write_trace(tmp_path / "unapproved.json", decide="不同意")
    rc, res = run_cli(["confirm", "--job", "exp-001", "--trace", str(unapproved)])
    assert rc == 1
    assert res["code"] == "SPEND_NOT_APPROVED"

    bad_cap = _write_trace(tmp_path / "bad_cap.json", cost_cap_cny=0)
    rc, res = run_cli(["confirm", "--job", "exp-001", "--trace", str(bad_cap)])
    assert rc == 1
    assert res["code"] == "COST_CAP_INVALID"


def test_confirm_input_invalid_and_lock_busy(tmp_path, state_dir, run_cli, monkeypatch):
    # 不可编码参数 / 非法 job 号 -> INPUT_INVALID
    rc, res = run_cli(["confirm", "--job", "BAD_JOB", "--trace", "t.json"])
    assert rc == 1
    assert res["code"] == "INPUT_INVALID"

    rc, res = run_cli(["confirm", "--job", "exp-001", "--trace", "bad\ud800.json"])
    assert rc == 1
    assert res["code"] == "INPUT_INVALID"

    # LOCK_BUSY：另一线程持 job_lock 时快速超时
    _setup_preflighted_job(tmp_path, run_cli, job="exp-001")
    trace = _write_trace(tmp_path / "trace.json")

    orig_job_lock = state.job_lock
    monkeypatch.setattr(
        state,
        "job_lock",
        lambda sd, j, timeout=0.05: orig_job_lock(sd, j, timeout=0.05),
    )

    locked = threading.Event()
    release = threading.Event()

    def _holder():
        with orig_job_lock(state_dir, "exp-001", timeout=2.0):
            locked.set()
            release.wait(timeout=2.0)

    t = threading.Thread(target=_holder)
    t.start()
    try:
        assert locked.wait(timeout=2.0)
        rc, res = run_cli(["confirm", "--job", "exp-001", "--trace", str(trace)])
        assert rc == 1
        assert res["code"] == "LOCK_BUSY"
    finally:
        release.set()
        t.join(timeout=2.0)
