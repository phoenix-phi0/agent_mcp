"""费用兜底（会议 20261210-100858 决议第三节）离线测试：单价、max_seconds、重试扣减、运行中硬闸、账本实际花费。

全部用 stub 平台或纯函数，不调任何真实平台。
"""

from __future__ import annotations

import json
import math
import pathlib

import pytest

from exprun import config, cost, ledger, state
from exprun.errors import ExprunError
from exprun.monitor import watch_job
from exprun.platforms import stub as stub_mod
from exprun.state import load_job
from tests.test_submit_retry import (
    _read_calls,
    _read_ledger,
    _setup_confirmed_job,
    _write_control,
)

L4_PRICE = 3.2 * 0.7  # 2.24 元/小时


@pytest.fixture(autouse=True)
def _clear_stub_hooks():
    stub_mod.HOOKS.clear()
    yield
    stub_mod.HOOKS.clear()


def _spec(platform: str = "colab", *, max_hours: float = 72, resources: dict | None = None) -> dict:
    spec = {
        "job": "exp-cost",
        "platform": platform,
        "entry": "train.py",
        "runs": [{"arm": "a", "seed": 0, "eval_sets": []}],
        "max_hours": max_hours,
        "self_stop": False,
        "resources": {} if resources is None else resources,
    }
    return spec


# ---------------------------------------------------------------------------
# 1. 单价
# ---------------------------------------------------------------------------


def test_price_constants_match_decision():
    assert config.CNY_PER_CU == 0.7
    assert config.COLAB_CU_PER_HOUR == {"L4": 3.2}
    assert config.MIN_RUN_SECONDS == 600


def test_price_colab_table_l4():
    assert cost.price_cny_per_hour(_spec(resources={"gpu": "L4"})) == pytest.approx(L4_PRICE)


def test_price_explicit_overrides_colab_table():
    spec = _spec(resources={"gpu": "L4", "price_cny_per_hour": 5.5})
    assert cost.price_cny_per_hour(spec) == 5.5


def test_price_colab_gpu_not_in_table_without_explicit_is_unknown():
    with pytest.raises(ExprunError) as ei:
        cost.price_cny_per_hour(_spec(resources={"gpu": "A100"}))
    assert ei.value.code == "PRICE_UNKNOWN"
    assert ei.value.detail == {"platform": "colab", "reason": "no_price", "gpu": "A100"}
    # 不在表里的 GPU 显式给价即可
    assert cost.price_cny_per_hour(_spec(resources={"gpu": "A100", "price_cny_per_hour": 9})) == 9.0


def test_price_colab_requires_gpu():
    for resources in ({}, {"gpu": ""}, {"gpu": 3}, {"price_cny_per_hour": 2}):
        with pytest.raises(ExprunError) as ei:
            cost.price_cny_per_hour(_spec(resources=resources))
        assert ei.value.code == "SPEC_INVALID", resources


def test_price_autodl_requires_explicit():
    with pytest.raises(ExprunError) as ei:
        cost.price_cny_per_hour(_spec("autodl"))
    assert ei.value.code == "PRICE_UNKNOWN"
    assert ei.value.action == "fix_input"
    assert cost.price_cny_per_hour(_spec("autodl", resources={"price_cny_per_hour": 1.8})) == 1.8


def test_price_kaggle_and_stub_are_free():
    assert cost.price_cny_per_hour(_spec("kaggle")) == 0.0
    assert cost.price_cny_per_hour(_spec("stub")) == 0.0
    # 免费平台也允许显式写 0
    assert cost.price_cny_per_hour(_spec("kaggle", resources={"price_cny_per_hour": 0})) == 0.0


@pytest.mark.parametrize("bad", [-1, "2", True, None, float("nan")])
def test_price_explicit_invalid_rejected(bad):
    with pytest.raises(ExprunError) as ei:
        cost.price_cny_per_hour(_spec("autodl", resources={"price_cny_per_hour": bad}))
    assert ei.value.code == "SPEC_INVALID"


def test_price_paid_platform_explicit_zero_rejected():
    with pytest.raises(ExprunError) as ei:
        cost.price_cny_per_hour(_spec("autodl", resources={"price_cny_per_hour": 0}))
    assert ei.value.code == "SPEC_INVALID"


def test_preflight_rejects_unknown_price_without_writing(tmp_path, state_dir, run_cli):
    root = tmp_path / "proj"
    root.mkdir()
    (root / "train.py").write_bytes(b"import json\n")
    rc, res = run_cli(["manifest", "build", "--job", "exp-price", "--root", str(root)])
    assert rc == 0, res
    spec = dict(_spec("autodl"), job="exp-price")
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    lock_path = tmp_path / "req.lock"
    lock_path.write_text("# lock\n", encoding="utf-8")

    rc, res = run_cli(
        ["preflight", "--job", "exp-price", "--job-spec", str(spec_path), "--lock", str(lock_path)]
    )
    assert rc == 1
    assert res["code"] == "PRICE_UNKNOWN"
    assert res["action"] == "fix_input"
    assert not (state_dir / "jobs" / "exp-price" / "preflight.json").exists()

    # 补上显式价后 preflight 通过
    spec["resources"] = {"price_cny_per_hour": 2.0}
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    rc, res = run_cli(
        ["preflight", "--job", "exp-price", "--job-spec", str(spec_path), "--lock", str(lock_path)]
    )
    assert rc == 0, res


# ---------------------------------------------------------------------------
# 2. max_seconds
# ---------------------------------------------------------------------------


def test_plan_default_cap_10_l4():
    plan = cost.plan_attempt(_spec(resources={"gpu": "L4"}), 10, 0.0, L4_PRICE)
    expected = 10 / (3.2 * 0.7) * 3600  # ≈ 16071.4 秒 ≈ 4.46 小时
    assert plan["max_seconds"] == math.floor(expected)
    assert plan["budget_seconds"] == plan["max_seconds"]
    assert plan["allowed_cny"] <= 10
    assert plan["allowed_cny"] == pytest.approx(10, abs=1e-3)


def test_plan_limited_by_job_spec_hours():
    plan = cost.plan_attempt(_spec(max_hours=2, resources={"gpu": "L4"}), 10, 0.0, L4_PRICE)
    assert plan["max_seconds"] == 7200
    assert plan["allowed_cny"] == pytest.approx(2 * L4_PRICE)


def test_plan_deducts_spent():
    plan = cost.plan_attempt(_spec(), 10, 6.0, L4_PRICE)
    assert plan["max_seconds"] == math.floor(4.0 / L4_PRICE * 3600)
    assert 6.0 + plan["allowed_cny"] <= 10 + 1e-9


def test_plan_budget_below_minimum_rejected():
    # 剩 0.2 元 → 0.2/2.24 h ≈ 321 秒 < 600
    with pytest.raises(ExprunError) as ei:
        cost.plan_attempt(_spec(), 10, 9.8, L4_PRICE)
    assert ei.value.code == "COST_LIMIT_EXCEEDED"
    assert ei.value.action == "stop"
    assert ei.value.detail["reason"] == "budget_too_low"
    assert ei.value.detail["budget_seconds"] < config.MIN_RUN_SECONDS
    # 刚好够 600 秒的预算可以提交
    just = config.MIN_RUN_SECONDS * L4_PRICE / 3600
    plan = cost.plan_attempt(_spec(), 10, 10 - just - 1e-6, L4_PRICE)
    assert plan["max_seconds"] == config.MIN_RUN_SECONDS


def test_plan_spent_over_cap_rejected():
    with pytest.raises(ExprunError) as ei:
        cost.plan_attempt(_spec(), 10, 12, L4_PRICE)
    assert ei.value.code == "COST_LIMIT_EXCEEDED"


def test_plan_free_platform_only_limited_by_hours():
    plan = cost.plan_attempt(_spec("kaggle", max_hours=9), 10, 10, 0.0)
    assert plan["max_seconds"] == 9 * 3600
    assert plan["allowed_cny"] == 0.0
    # 免费平台不设运行中费用闸
    rec = {"price_cny_per_hour": 0.0, "allowed_cny": 0.0, "max_seconds": 3600}
    assert cost.check_running(rec, 10 * 3600)["est_cny"] == 0.0


# ---------------------------------------------------------------------------
# 3. submit / retry 与账本
# ---------------------------------------------------------------------------


def _priced_job(tmp_path, run_cli, job, *, price=L4_PRICE, cap=10, max_hours=72):
    return _setup_confirmed_job(
        tmp_path,
        run_cli,
        job=job,
        resources={"price_cny_per_hour": price},
        max_hours=max_hours,
        cost_cap_cny=cap,
    )


def test_submit_passes_max_seconds_and_records_job_and_ledger(tmp_path, state_dir, run_cli):
    _priced_job(tmp_path, run_cli, "exp-c01")
    rc, res = run_cli(["submit", "--job", "exp-c01"])
    assert rc == 0, res
    expected = math.floor(10 / L4_PRICE * 3600)
    assert res["detail"]["max_seconds"] == expected
    assert res["detail"]["allowed_cny"] <= 10

    rec = load_job(state_dir, "exp-c01")
    assert rec["max_seconds"] == expected
    assert rec["price_cny_per_hour"] == pytest.approx(L4_PRICE)
    assert rec["cost_cap_cny"] == 10
    assert isinstance(rec["started_ts"], float)

    run_json = json.loads(
        (state_dir / "stub_remote" / "runs" / "stub-exp-c01-1" / "run.json").read_text(encoding="utf-8")
    )
    assert run_json["max_seconds"] == expected

    entry = _read_ledger(state_dir)["entries"][0]
    assert entry["state"] == "COMMITTED"
    assert len(entry["attempts"]) == 1
    att = entry["attempts"][0]
    assert att["attempt"] == 1
    assert att["max_seconds"] == expected
    assert att["actual_cny"] is None


def test_submit_default_cap_10_when_human_omits_cap(tmp_path, state_dir, run_cli):
    """人同意但没写上限 → 默认 10 元 → L4 价下 max_seconds ≈ 10÷2.24 小时。"""
    root, _spec_path, trace_path = _setup_confirmed_job(
        tmp_path, run_cli, job="exp-c02", resources={"price_cny_per_hour": L4_PRICE},
        max_hours=72, confirm_job=False,
    )
    payload = json.loads(trace_path.read_text(encoding="utf-8"))
    payload["events"][0]["result"].pop("cost_cap_cny")
    trace_path.write_text(json.dumps(payload), encoding="utf-8")
    rc, res = run_cli(["confirm", "--job", "exp-c02", "--trace", str(trace_path)])
    assert rc == 0, res
    assert res["detail"]["reserved_cny"] == 10

    rc, res = run_cli(["submit", "--job", "exp-c02"])
    assert rc == 0, res
    assert res["detail"]["max_seconds"] == math.floor(10 / (3.2 * 0.7) * 3600)


def test_submit_rejected_when_budget_below_minimum(tmp_path, state_dir, run_cli):
    _priced_job(tmp_path, run_cli, "exp-c03", cap=0.2)  # 0.2 元只够 ~321 秒
    rc, res = run_cli(["submit", "--job", "exp-c03"])
    assert rc == 1
    assert res["code"] == "COST_LIMIT_EXCEEDED"
    assert res["action"] == "stop"
    assert load_job(state_dir, "exp-c03")["state"] == "CONFIRMED"
    assert _read_calls(state_dir) == []
    entry = _read_ledger(state_dir)["entries"][0]
    assert entry["state"] == "RESERVED"
    assert "attempts" not in entry

    # 照 action=stop 停机：释放预留
    rc, res = run_cli(["stop", "--job", "exp-c03"])
    assert rc == 0, res
    assert _read_ledger(state_dir)["entries"][0]["state"] == "RELEASED"


def test_retry_after_failed_create_reuses_full_budget(tmp_path, state_dir, run_cli):
    _priced_job(tmp_path, run_cli, "exp-c04")
    _write_control(state_dir, {"submit_error": "before_create"})
    rc, res = run_cli(["submit", "--job", "exp-c04"])
    assert rc == 1 and res["code"] == "PLATFORM_ERROR"

    _write_control(state_dir, {})
    rc, res = run_cli(["retry", "--job", "exp-c04"])
    assert rc == 0, res
    assert res["detail"]["attempt"] == 2
    assert res["detail"]["max_seconds"] == math.floor(10 / L4_PRICE * 3600)

    attempts = _read_ledger(state_dir)["entries"][0]["attempts"]
    assert [a["attempt"] for a in attempts] == [1, 2]
    assert attempts[0]["actual_cny"] == 0.0


def test_retry_deducts_previous_actual_spend(tmp_path, state_dir, run_cli):
    _priced_job(tmp_path, run_cli, "exp-c05")
    _write_control(state_dir, {"submit_error": "before_create"})
    rc, res = run_cli(["submit", "--job", "exp-c05"])
    assert rc == 1 and res["code"] == "PLATFORM_ERROR"

    # 模拟上一次尝试实际花了 6 元（已落定的值 retry 不会改回 0）
    entry = ledger.active_entry(state_dir, "exp-c05")
    ledger.finish_attempt(state_dir, entry["entry_id"], 1, 6.0, 6.0 / L4_PRICE * 3600)

    _write_control(state_dir, {})
    rc, res = run_cli(["retry", "--job", "exp-c05"])
    assert rc == 0, res
    assert res["detail"]["max_seconds"] == math.floor(4.0 / L4_PRICE * 3600)
    run_json = json.loads(
        (state_dir / "stub_remote" / "runs" / "stub-exp-c05-2" / "run.json").read_text(encoding="utf-8")
    )
    assert run_json["max_seconds"] == res["detail"]["max_seconds"]

    entry = _read_ledger(state_dir)["entries"][0]
    assert entry["attempts"][0]["actual_cny"] == 6.0
    assert cost.spent_cny(entry) <= entry["amount_cny"] + 1e-9


def test_retry_rejected_when_remaining_below_minimum(tmp_path, state_dir, run_cli):
    _priced_job(tmp_path, run_cli, "exp-c06")
    _write_control(state_dir, {"submit_error": "before_create"})
    run_cli(["submit", "--job", "exp-c06"])
    entry = ledger.active_entry(state_dir, "exp-c06")
    ledger.finish_attempt(state_dir, entry["entry_id"], 1, 9.9)

    _write_control(state_dir, {})
    rc, res = run_cli(["retry", "--job", "exp-c06"])
    assert rc == 1
    assert res["code"] == "COST_LIMIT_EXCEEDED"
    assert res["action"] == "stop"
    assert load_job(state_dir, "exp-c06")["state"] == "SUBMIT_FAILED"
    assert [c for c in _read_calls(state_dir) if c["op"] == "submit"] == []


def test_record_attempt_enforces_invariant(state_dir):
    entry, _ = ledger.reserve(state_dir, ("/t", "s", "1"), "job-inv", 10)
    ledger.record_attempt(state_dir, entry["entry_id"], {"attempt": 1, "allowed_cny": 6.0})
    ledger.finish_attempt(state_dir, entry["entry_id"], 1, 7.5)  # 不超过预留：落定为 6.0
    with pytest.raises(ExprunError) as ei:
        ledger.record_attempt(state_dir, entry["entry_id"], {"attempt": 2, "allowed_cny": 4.5})
    assert ei.value.code == "COST_LIMIT_EXCEEDED"
    ok = ledger.record_attempt(state_dir, entry["entry_id"], {"attempt": 2, "allowed_cny": 4.0})
    assert cost.spent_cny(ok) == pytest.approx(10.0)
    assert ok["attempts"][0]["actual_cny"] == 6.0
    # 已落定的尝试不能被覆盖
    with pytest.raises(ExprunError) as ei2:
        ledger.record_attempt(state_dir, entry["entry_id"], {"attempt": 1, "allowed_cny": 1.0})
    assert ei2.value.code == "JOB_STATE_CONFLICT"


# ---------------------------------------------------------------------------
# 4. 运行中的费用硬闸与终态实际花费
# ---------------------------------------------------------------------------


def _running_priced(tmp_path, state_dir, run_cli, job, **kw):
    _priced_job(tmp_path, run_cli, job, **kw)
    rc, res = run_cli(["submit", "--job", job])
    assert rc == 0, res
    return load_job(state_dir, job)


def test_status_and_watch_report_cost_limit_when_stub_runtime_exceeds(tmp_path, state_dir, run_cli):
    rec = _running_priced(tmp_path, state_dir, run_cli, "exp-c07", max_hours=1)
    assert rec["max_seconds"] == 3600

    # 未超额：status OK，带费用快照
    _write_control(state_dir, {"elapsed_seconds": 1800})
    rc, res = run_cli(["status", "--job", "exp-c07"])
    assert rc == 0, res
    assert res["action"] == "watch"
    assert res["detail"]["cost"]["est_cny"] == pytest.approx(0.5 * L4_PRICE)

    # 平台报告已跑满 max_seconds：status / watch 都报 COST_LIMIT_EXCEEDED、action=stop
    _write_control(state_dir, {"elapsed_seconds": 3600})
    rc, res = run_cli(["status", "--job", "exp-c07"])
    assert rc == 1
    assert res["code"] == "COST_LIMIT_EXCEEDED"
    assert res["action"] == "stop"
    assert "state" not in res["detail"]  # 流程按 detail.state == RUNNING 绕圈，这里不能带
    assert res["detail"]["job_state"] == "RUNNING"
    assert res["detail"]["est_cny"] >= res["detail"]["allowed_cny"]
    # status 本身不停机
    assert load_job(state_dir, "exp-c07")["state"] == "RUNNING"
    assert [c["op"] for c in _read_calls(state_dir)] == ["submit"]

    with pytest.raises(ExprunError) as ei:
        watch_job(state_dir, "exp-c07", max_seconds=5, interval=1, sleep=lambda s: None)
    assert ei.value.code == "COST_LIMIT_EXCEEDED"
    assert ei.value.action == "stop"
    rc, res = run_cli(["watch", "--job", "exp-c07", "--max-seconds", "1", "--interval", "1"])
    assert rc == 1 and res["code"] == "COST_LIMIT_EXCEEDED"

    # 流程照 action=stop 调 exprun_stop：停机，账本记实际花费（不超过预留）
    rc, res = run_cli(["stop", "--job", "exp-c07"])
    assert rc == 0, res
    assert res["detail"]["state"] == "STOPPED"
    entry = _read_ledger(state_dir)["entries"][0]
    att = entry["attempts"][0]
    assert att["actual_cny"] <= att["allowed_cny"] + 1e-9
    assert att["actual_cny"] == pytest.approx(att["allowed_cny"])


def test_status_cost_limit_by_local_clock(tmp_path, state_dir, run_cli, monkeypatch):
    rec = _running_priced(tmp_path, state_dir, run_cli, "exp-c08", max_hours=1)
    monkeypatch.setattr(cost, "now", lambda: rec["started_ts"] + 3599)
    rc, res = run_cli(["status", "--job", "exp-c08"])
    assert rc == 0, res
    monkeypatch.setattr(cost, "now", lambda: rec["started_ts"] + 3600)
    rc, res = run_cli(["status", "--job", "exp-c08"])
    assert rc == 1 and res["code"] == "COST_LIMIT_EXCEEDED"


def test_terminal_status_records_actual_cost_and_ledger_report(tmp_path, state_dir, run_cli, monkeypatch):
    rec = _running_priced(tmp_path, state_dir, run_cli, "exp-c09")
    run_dir = state_dir / "stub_remote" / "runs" / "stub-exp-c09-1"
    run_json = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    run_json["phase"] = "DONE"
    state.atomic_write_json(run_dir / "run.json", run_json)

    monkeypatch.setattr(cost, "now", lambda: rec["started_ts"] + 1.5 * 3600)
    rc, res = run_cli(["status", "--job", "exp-c09"])
    assert rc == 0, res
    assert res["detail"]["state"] == "DONE"

    entry = _read_ledger(state_dir)["entries"][0]
    att = entry["attempts"][0]
    assert att["actual_cny"] == pytest.approx(1.5 * L4_PRICE)
    assert att["elapsed_seconds"] == pytest.approx(1.5 * 3600)

    rc, res = run_cli(["ledger", "--job", "exp-c09"])
    assert rc == 0, res
    shown = res["detail"]["entries"][0]
    assert shown["attempts"][0]["actual_cny"] == pytest.approx(1.5 * L4_PRICE)
    assert shown["spent_cny"] == pytest.approx(1.5 * L4_PRICE)
    assert shown["remaining_cny"] == pytest.approx(10 - 1.5 * L4_PRICE)

    # 之后 stop 再算一遍时长也不改已落定的实际花费
    monkeypatch.setattr(cost, "now", lambda: rec["started_ts"] + 3 * 3600)
    rc, res = run_cli(["stop", "--job", "exp-c09"])
    assert rc == 0, res
    att = _read_ledger(state_dir)["entries"][0]["attempts"][0]
    assert att["actual_cny"] == pytest.approx(1.5 * L4_PRICE)


def test_actual_cost_capped_at_allowance(tmp_path, state_dir, run_cli, monkeypatch):
    rec = _running_priced(tmp_path, state_dir, run_cli, "exp-c10", max_hours=1)
    run_dir = state_dir / "stub_remote" / "runs" / "stub-exp-c10-1"
    run_json = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    run_json["phase"] = "FAILED"
    state.atomic_write_json(run_dir / "run.json", run_json)
    monkeypatch.setattr(cost, "now", lambda: rec["started_ts"] + 5 * 3600)
    rc, res = run_cli(["status", "--job", "exp-c10"])
    assert rc == 0 and res["detail"]["state"] == "FAILED"
    entry = _read_ledger(state_dir)["entries"][0]
    att = entry["attempts"][0]
    assert att["actual_cny"] == pytest.approx(att["allowed_cny"])
    assert cost.spent_cny(entry) <= entry["amount_cny"]
    # 未封顶的实测值和超支标记留在账本里，便于人核查
    assert att["measured_cny"] == pytest.approx(5 * L4_PRICE)
    assert att["overrun"] is True


def test_actual_cost_within_allowance_not_overrun(state_dir):
    entry, _ = ledger.reserve(state_dir, ("/t", "s", "ov"), "job-ov", 10)
    ledger.record_attempt(state_dir, entry["entry_id"], {"attempt": 1, "allowed_cny": 5.0})
    after = ledger.finish_attempt(state_dir, entry["entry_id"], 1, 3.0, 100.0)
    att = after["attempts"][0]
    assert (att["actual_cny"], att["measured_cny"], att["overrun"]) == (3.0, 3.0, False)
    # 幂等：再落定不改第一次的值
    again = ledger.finish_attempt(state_dir, entry["entry_id"], 1, 9.0)
    assert again["attempts"][0]["actual_cny"] == 3.0


def test_free_platform_stub_has_no_cost_gate(tmp_path, state_dir, run_cli):
    _setup_confirmed_job(tmp_path, run_cli, job="exp-c11")  # stub 无显式价 → 0 元/小时
    rc, res = run_cli(["submit", "--job", "exp-c11"])
    assert rc == 0, res
    assert res["detail"]["price_cny_per_hour"] == 0.0
    assert res["detail"]["max_seconds"] == 7200
    _write_control(state_dir, {"elapsed_seconds": 10 * 3600})
    rc, res = run_cli(["status", "--job", "exp-c11"])
    assert rc == 0, res
    assert res["detail"]["cost"]["est_cny"] == 0.0
