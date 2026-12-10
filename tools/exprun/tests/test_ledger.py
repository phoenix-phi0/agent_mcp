"""exprun.ledger 核心读写与状态迁移单元测试。"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import math
import pathlib

import pytest

from exprun import config, ledger
from exprun.errors import ExprunError
from exprun.state import ledger_lock, read_json


def _assert_utc_iso(ts: str) -> None:
    assert isinstance(ts, str)
    assert ts.endswith("Z")
    datetime.datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ")


def test_reserve_new_key_and_idempotent_same_job(state_dir):
    key = ("/tmp/trace.json", "spend_step", "2026-12-10T01:00:00Z")
    entry, created = ledger.reserve(state_dir, key, "job-alpha", 50.0)

    assert created is True
    assert entry["entry_id"] == "e000001"
    assert entry["trace_realpath"] == key[0]
    assert entry["step"] == key[1]
    assert entry["started"] == key[2]
    assert entry["job"] == "job-alpha"
    assert entry["amount_cny"] == 50.0
    assert entry["state"] == "RESERVED"
    assert entry["settled_cny"] is None
    assert entry["cost_known"] is None
    _assert_utc_iso(entry["created"])
    _assert_utc_iso(entry["updated"])

    # 同键同 job 再调（RESERVED 状态）-> 返回同一条目, False
    again, created_again = ledger.reserve(state_dir, key, "job-alpha", 50.0)
    assert created_again is False
    assert again == entry

    data = read_json(state_dir / "ledger.json")
    assert data["seq"] == 1
    assert len(data["entries"]) == 1

    # COMMITTED 状态下同键同 job 再调 -> 仍返回已有条目, False
    committed = ledger.transition(state_dir, entry["entry_id"], "COMMITTED")
    again2, created_again2 = ledger.reserve(state_dir, key, "job-alpha", 50.0)
    assert created_again2 is False
    assert again2 == committed

    # 第二个新键 -> e000002
    key2 = ("/tmp/trace.json", "spend_step", "2026-12-10T02:00:00Z")
    entry2, created2 = ledger.reserve(state_dir, key2, "job-beta", 20.0)
    assert created2 is True
    assert entry2["entry_id"] == "e000002"


def test_reserve_same_key_different_job_and_after_terminal(state_dir):
    key1 = ("/tmp/trace.json", "step1", "100")
    e1, _ = ledger.reserve(state_dir, key1, "job-a", 30)

    # 同键不同 job -> SPEND_ALREADY_USED
    with pytest.raises(ExprunError) as exc_info:
        ledger.reserve(state_dir, key1, "job-b", 30)
    assert exc_info.value.code == "SPEND_ALREADY_USED"
    assert exc_info.value.detail["entry_id"] == e1["entry_id"]
    assert exc_info.value.detail["job"] == "job-a"

    # RELEASED 后同键同 job 再调 -> SPEND_ALREADY_USED
    ledger.transition(state_dir, e1["entry_id"], "RELEASED")
    with pytest.raises(ExprunError) as exc_released:
        ledger.reserve(state_dir, key1, "job-a", 30)
    assert exc_released.value.code == "SPEND_ALREADY_USED"
    assert exc_released.value.detail["entry_id"] == e1["entry_id"]
    assert exc_released.value.detail["job"] == "job-a"

    # SETTLED 后同键同 job 再调 -> SPEND_ALREADY_USED
    key2 = ("/tmp/trace.json", "step2", "200")
    e2, _ = ledger.reserve(state_dir, key2, "job-a", 40)
    ledger.transition(state_dir, e2["entry_id"], "COMMITTED")
    ledger.transition(state_dir, e2["entry_id"], "SETTLED", actual_cny=10)
    with pytest.raises(ExprunError) as exc_settled:
        ledger.reserve(state_dir, key2, "job-a", 40)
    assert exc_settled.value.code == "SPEND_ALREADY_USED"
    assert exc_settled.value.detail["entry_id"] == e2["entry_id"]
    assert exc_settled.value.detail["job"] == "job-a"


def test_reserve_job_conflict_and_priority_over_used_key(state_dir):
    k1 = ("/tmp/t.json", "s1", "1")
    k2 = ("/tmp/t.json", "s1", "2")
    k3 = ("/tmp/t.json", "s1", "3")

    ledger.reserve(state_dir, k1, "job-a", 10)
    ledger.reserve(state_dir, k2, "job-b", 20)

    # 同 job 换新键且已有活动条目 -> JOB_STATE_CONFLICT
    with pytest.raises(ExprunError) as exc_new:
        ledger.reserve(state_dir, k3, "job-a", 10)
    assert exc_new.value.code == "JOB_STATE_CONFLICT"

    # 同时撞两条：job-a 有 K1 活动条目、K2 已被 job-b 占用，job-a 用 K2 调 -> JOB_STATE_CONFLICT，账本不变
    before = read_json(state_dir / "ledger.json")
    with pytest.raises(ExprunError) as exc_both:
        ledger.reserve(state_dir, k2, "job-a", 10)
    assert exc_both.value.code == "JOB_STATE_CONFLICT"
    after = read_json(state_dir / "ledger.json")
    assert after == before


@pytest.mark.parametrize(
    "bad_amount",
    [0, 0.0, -1, -0.5, 1000.01, float("nan"), float("inf"), float("-inf"), True, False],
)
def test_reserve_amount_invalid(state_dir, bad_amount):
    key = ("/tmp/t.json", "s1", "1")
    with pytest.raises(ExprunError) as exc_info:
        ledger.reserve(state_dir, key, "job-a", bad_amount)
    assert exc_info.value.code == "COST_CAP_INVALID"
    assert not (state_dir / "ledger.json").exists()


def test_reserve_amount_boundary_and_key_segments(state_dir):
    # 1000 正好等于 HARD_CAP_CNY -> 成功
    e1, created1 = ledger.reserve(state_dir, ("/t1", "s1", "1"), "job-1", 1000)
    assert created1 is True
    assert e1["amount_cny"] == 1000

    # 三段任一不同即不同键
    _, c2 = ledger.reserve(state_dir, ("/t1", "s1", "2"), "job-2", 1)
    _, c3 = ledger.reserve(state_dir, ("/t1", "s2", "1"), "job-3", 1)
    _, c4 = ledger.reserve(state_dir, ("/t2", "s1", "1"), "job-4", 1)
    assert (c2, c3, c4) == (True, True, True)


def test_reserve_validates_amount_before_lock_and_lock_busy(state_dir, monkeypatch):
    monkeypatch.setattr(config, "LOCK_TIMEOUT_SECONDS", 0.05)
    with ledger_lock(state_dir):
        # 金额校验先于取锁
        with pytest.raises(ExprunError) as exc_cap:
            ledger.reserve(state_dir, ("/t", "s", "1"), "job-a", -5)
        assert exc_cap.value.code == "COST_CAP_INVALID"

        # 合法金额取不到锁 -> LOCK_BUSY
        with pytest.raises(ExprunError) as exc_lock:
            ledger.reserve(state_dir, ("/t", "s", "1"), "job-a", 10)
        assert exc_lock.value.code == "LOCK_BUSY"
        assert exc_lock.value.retryable is True


def test_reserve_rejects_surrogate_strings(state_dir):
    with pytest.raises(ExprunError) as exc1:
        ledger.reserve(state_dir, ("/t", "s", "\ud800"), "job-a", 10)
    assert exc1.value.code == "INPUT_INVALID"

    with pytest.raises(ExprunError) as exc2:
        ledger.reserve(state_dir, ("/t", "s", "1"), "job-\ud800", 10)
    assert exc2.value.code == "INPUT_INVALID"


def test_transition_valid_flows_and_idempotency(state_dir):
    # RESERVED -> COMMITTED -> SETTLED (actual=12.5)
    e1, _ = ledger.reserve(state_dir, ("/t", "s", "1"), "job-1", 50)
    c1 = ledger.transition(state_dir, e1["entry_id"], "COMMITTED")
    assert c1["state"] == "COMMITTED"
    # 幂等重复 COMMITTED
    assert ledger.transition(state_dir, e1["entry_id"], "COMMITTED") == c1

    s1 = ledger.transition(state_dir, e1["entry_id"], "SETTLED", actual_cny=12.5)
    assert s1["state"] == "SETTLED"
    assert s1["settled_cny"] == 12.5
    assert s1["cost_known"] is True
    # 幂等重复 SETTLED
    assert ledger.transition(state_dir, e1["entry_id"], "SETTLED", actual_cny=99.0) == s1

    # SETTLED with actual_cny=0 -> 合法, cost_known=True
    e2, _ = ledger.reserve(state_dir, ("/t", "s", "2"), "job-2", 50)
    ledger.transition(state_dir, e2["entry_id"], "COMMITTED")
    s2 = ledger.transition(state_dir, e2["entry_id"], "SETTLED", actual_cny=0)
    assert s2["state"] == "SETTLED"
    assert s2["settled_cny"] == 0
    assert s2["cost_known"] is True

    # SETTLED with actual_cny=None -> settled_cny=amount_cny, cost_known=False
    e3, _ = ledger.reserve(state_dir, ("/t", "s", "3"), "job-3", 75.5)
    ledger.transition(state_dir, e3["entry_id"], "COMMITTED")
    s3 = ledger.transition(state_dir, e3["entry_id"], "SETTLED", actual_cny=None)
    assert s3["state"] == "SETTLED"
    assert s3["settled_cny"] == 75.5
    assert s3["cost_known"] is False

    # RESERVED -> RELEASED 及幂等
    e4, _ = ledger.reserve(state_dir, ("/t", "s", "4"), "job-4", 25)
    r4 = ledger.transition(state_dir, e4["entry_id"], "RELEASED")
    assert r4["state"] == "RELEASED"
    assert r4["settled_cny"] is None
    assert r4["cost_known"] is None
    assert ledger.transition(state_dir, e4["entry_id"], "RELEASED") == r4


def test_transition_illegal_and_missing_entry(state_dir):
    e1, _ = ledger.reserve(state_dir, ("/t", "s", "1"), "job-1", 20)
    # RESERVED -> SETTLED 不允许
    with pytest.raises(ExprunError) as exc1:
        ledger.transition(state_dir, e1["entry_id"], "SETTLED", actual_cny=10)
    assert exc1.value.code == "JOB_STATE_CONFLICT"

    ledger.transition(state_dir, e1["entry_id"], "COMMITTED")
    ledger.transition(state_dir, e1["entry_id"], "SETTLED", actual_cny=10)
    # SETTLED -> RELEASED 不允许
    with pytest.raises(ExprunError) as exc2:
        ledger.transition(state_dir, e1["entry_id"], "RELEASED")
    assert exc2.value.code == "JOB_STATE_CONFLICT"

    e2, _ = ledger.reserve(state_dir, ("/t", "s", "2"), "job-2", 20)
    ledger.transition(state_dir, e2["entry_id"], "RELEASED")
    # RELEASED -> COMMITTED 不允许
    with pytest.raises(ExprunError) as exc3:
        ledger.transition(state_dir, e2["entry_id"], "COMMITTED")
    assert exc3.value.code == "JOB_STATE_CONFLICT"

    # 不存在的 entry_id
    with pytest.raises(ExprunError) as exc4:
        ledger.transition(state_dir, "e999999", "COMMITTED")
    assert exc4.value.code == "JOB_STATE_CONFLICT"


@pytest.mark.parametrize(
    "bad_actual",
    [-1, -0.01, float("nan"), float("inf"), float("-inf"), True, False],
)
def test_transition_invalid_actual_cny(state_dir, bad_actual):
    e1, _ = ledger.reserve(state_dir, ("/t", "s", "1"), "job-1", 20)
    ledger.transition(state_dir, e1["entry_id"], "COMMITTED")
    before = read_json(state_dir / "ledger.json")

    with pytest.raises(ExprunError) as exc_info:
        ledger.transition(state_dir, e1["entry_id"], "SETTLED", actual_cny=bad_actual)
    assert exc_info.value.code == "INPUT_INVALID"
    assert exc_info.value.detail["field"] == "actual_cny"
    assert read_json(state_dir / "ledger.json") == before


def test_transition_validates_actual_before_lock_and_lock_busy(state_dir, monkeypatch):
    e1, _ = ledger.reserve(state_dir, ("/t", "s", "1"), "job-1", 20)
    monkeypatch.setattr(config, "LOCK_TIMEOUT_SECONDS", 0.05)

    with ledger_lock(state_dir):
        with pytest.raises(ExprunError) as exc_in:
            ledger.transition(state_dir, e1["entry_id"], "SETTLED", actual_cny=-1)
        assert exc_in.value.code == "INPUT_INVALID"

        with pytest.raises(ExprunError) as exc_lock:
            ledger.transition(state_dir, e1["entry_id"], "COMMITTED")
        assert exc_lock.value.code == "LOCK_BUSY"


def test_active_entry(state_dir):
    # 账本不存在 -> None
    assert ledger.active_entry(state_dir, "job-1") is None

    e1, _ = ledger.reserve(state_dir, ("/t", "s", "1"), "job-1", 20)
    assert ledger.active_entry(state_dir, "job-1") == e1
    assert ledger.active_entry(state_dir, "job-other") is None

    c1 = ledger.transition(state_dir, e1["entry_id"], "COMMITTED")
    assert ledger.active_entry(state_dir, "job-1") == c1

    ledger.transition(state_dir, e1["entry_id"], "SETTLED", actual_cny=5)
    assert ledger.active_entry(state_dir, "job-1") is None

    e2, _ = ledger.reserve(state_dir, ("/t", "s", "2"), "job-1", 30)
    assert ledger.active_entry(state_dir, "job-1") == e2
    ledger.transition(state_dir, e2["entry_id"], "RELEASED")
    assert ledger.active_entry(state_dir, "job-1") is None

    with pytest.raises(ExprunError) as exc_bad:
        ledger.active_entry(state_dir, "job-\ud800")
    assert exc_bad.value.code == "INPUT_INVALID"


# ---------------------------------------------------------------------------
# ledger 只读命令
# ---------------------------------------------------------------------------


def _tree_digest(root: pathlib.Path) -> str:
    """state-dir 内容哈希：相对路径 + 文件字节，按路径排序。"""
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        h.update(p.relative_to(root).as_posix().encode("utf-8"))
        if p.is_file():
            h.update(p.read_bytes())
    return h.hexdigest()


def _ledger_handler_result(state_dir: pathlib.Path, job: str | None = None) -> dict:
    """直接调用 handler（绕过 cli 的结果行裁剪），用于检查列表本身。"""
    args = argparse.Namespace(state_dir=state_dir, job=job)
    return ledger._handle_ledger(args)


def test_ledger_cmd_empty_when_file_missing(run_cli, state_dir):
    code, res = run_cli(["ledger"])
    assert code == 0
    assert res["ok"] is True
    assert res["code"] == "OK"
    assert res["detail"] == {
        "entries": [],
        "totals": {"reserved_cny": 0, "committed_cny": 0, "settled_cny": 0},
        "truncated": False,
    }
    # 只读：空账本时不创建账本文件
    assert not (state_dir / "ledger.json").exists()


def test_ledger_cmd_job_filter_and_invalid_job(run_cli, state_dir):
    ledger.reserve(state_dir, ("/t", "s", "1"), "job-alpha", 10)
    beta, _ = ledger.reserve(state_dir, ("/t", "s", "2"), "job-beta", 20)
    ledger.transition(state_dir, beta["entry_id"], "COMMITTED")

    code, res = run_cli(["ledger", "--job", "job-alpha"])
    assert code == 0
    assert res["ok"] is True
    assert [e["job"] for e in res["detail"]["entries"]] == ["job-alpha"]
    assert res["detail"]["totals"] == {"reserved_cny": 10, "committed_cny": 0, "settled_cny": 0}
    assert res["detail"]["truncated"] is False

    # 没有条目的 job：空列表、零汇总
    code_none, res_none = run_cli(["ledger", "--job", "job-nobody"])
    assert code_none == 0
    assert res_none["detail"]["entries"] == []
    assert res_none["detail"]["totals"] == {"reserved_cny": 0, "committed_cny": 0, "settled_cny": 0}

    # 非法 job 号 -> INPUT_INVALID（cli.run 统一校验）
    code_bad, res_bad = run_cli(["ledger", "--job=Bad Job"])
    assert code_bad == 1
    assert res_bad["ok"] is False
    assert res_bad["code"] == "INPUT_INVALID"
    assert res_bad["detail"] == {"field": "job"}


def test_ledger_cmd_totals_semantics(run_cli, state_dir):
    ledger.reserve(state_dir, ("/t", "s", "r"), "job-res", 10)

    committed, _ = ledger.reserve(state_dir, ("/t", "s", "c"), "job-com", 20)
    ledger.transition(state_dir, committed["entry_id"], "COMMITTED")

    settled, _ = ledger.reserve(state_dir, ("/t", "s", "st"), "job-set", 50)
    ledger.transition(state_dir, settled["entry_id"], "COMMITTED")
    ledger.transition(state_dir, settled["entry_id"], "SETTLED", actual_cny=12.5)

    released, _ = ledger.reserve(state_dir, ("/t", "s", "rel"), "job-rel", 30)
    ledger.transition(state_dir, released["entry_id"], "RELEASED")

    code, res = run_cli(["ledger"])
    assert code == 0
    assert res["detail"]["totals"] == {
        "reserved_cny": 10,
        "committed_cny": 20,
        "settled_cny": 12.5,
    }
    assert len(res["detail"]["entries"]) == 4
    assert res["detail"]["truncated"] is False


def test_ledger_handler_truncates_to_last_50_with_totals_over_all(state_dir):
    total = 55
    for i in range(1, total + 1):
        ledger.reserve(state_dir, ("/t", "s", str(i)), f"job-{i:03d}", 1)

    res = _ledger_handler_result(state_dir)
    detail = res["detail"]
    assert res["ok"] is True
    assert res["code"] == "OK"
    assert detail["truncated"] is True
    assert len(detail["entries"]) == 50
    # 保留的是列表末尾（最近）的 50 条：e000006 .. e000055
    assert [e["entry_id"] for e in detail["entries"]] == [f"e{i:06d}" for i in range(6, 56)]
    # totals 按全部 55 条计算
    assert detail["totals"] == {"reserved_cny": 55, "committed_cny": 0, "settled_cny": 0}


def test_ledger_handler_truncation_respects_job_filter(state_dir):
    # 同一 job 的 55 条：过滤后仍需截断；其它 job 的条目不计入
    for i in range(1, 56):
        ledger.reserve(state_dir, ("/t", "s", str(i)), "job-many", 1)
        ledger.transition(state_dir, f"e{i:06d}", "RELEASED")
    ledger.reserve(state_dir, ("/t", "other", "1"), "job-other", 7)

    res = _ledger_handler_result(state_dir, job="job-many")
    assert res["detail"]["truncated"] is True
    assert len(res["detail"]["entries"]) == 50
    assert res["detail"]["totals"] == {"reserved_cny": 0, "committed_cny": 0, "settled_cny": 0}


def test_ledger_cmd_is_read_only(run_cli, state_dir):
    ledger.reserve(state_dir, ("/t", "s", "1"), "job-a", 10)
    before = _tree_digest(state_dir)

    code1, _ = run_cli(["ledger"])
    code2, _ = run_cli(["ledger", "--job", "job-a"])
    assert code1 == 0 and code2 == 0
    assert _tree_digest(state_dir) == before


def test_ledger_cmd_does_not_take_ledger_lock(run_cli, state_dir, monkeypatch):
    ledger.reserve(state_dir, ("/t", "s", "1"), "job-a", 10)
    monkeypatch.setattr(config, "LOCK_TIMEOUT_SECONDS", 0.05)
    with ledger_lock(state_dir):
        # 账本锁被占用时仍能只读汇报，不会 LOCK_BUSY
        code, res = run_cli(["ledger"])
    assert code == 0
    assert res["code"] == "OK"
    assert len(res["detail"]["entries"]) == 1


def test_ledger_cli_truncates_from_head_when_over_8000_chars_under_50(run_cli, state_dir, capsys):
    total = 35
    long_trace = "/trace/" + "x" * 150
    for i in range(1, total + 1):
        ledger.reserve(state_dir, (long_trace, "s", str(i)), f"job-{i:03d}", 1)

    # 先确认 handler 本身未做 50 条截断
    handler_res = _ledger_handler_result(state_dir)
    assert len(handler_res["detail"]["entries"]) == total
    assert handler_res["detail"]["truncated"] is False

    code, res = run_cli(["ledger"])
    out_line = capsys.readouterr().out.strip().splitlines()[-1]
    assert code == 0
    assert len(out_line) <= 8000
    assert json.loads(out_line) == res
    assert set(res.keys()) == {"ok", "code", "retryable", "action", "detail"}
    assert res["detail"]["truncated"] is True

    kept = res["detail"]["entries"]
    assert 0 < len(kept) < total
    expected_ids = [f"e{i:06d}" for i in range(total + 1 - len(kept), total + 1)]
    assert [e["entry_id"] for e in kept] == expected_ids
    assert kept[-1]["entry_id"] == f"e{total:06d}"
    assert res["detail"]["totals"] == {"reserved_cny": total, "committed_cny": 0, "settled_cny": 0}


def test_ledger_cli_truncates_from_head_when_over_50_and_over_8000_chars(run_cli, state_dir, capsys):
    total = 55
    long_trace = "/trace/" + "y" * 150
    for i in range(1, total + 1):
        ledger.reserve(state_dir, (long_trace, "s", str(i)), f"job-{i:03d}", 1)

    code, res = run_cli(["ledger"])
    out_line = capsys.readouterr().out.strip().splitlines()[-1]
    assert code == 0
    assert len(out_line) <= 8000
    assert json.loads(out_line) == res
    assert set(res.keys()) == {"ok", "code", "retryable", "action", "detail"}
    assert res["detail"]["truncated"] is True

    kept = res["detail"]["entries"]
    assert 0 < len(kept) < 50
    expected_ids = [f"e{i:06d}" for i in range(total + 1 - len(kept), total + 1)]
    assert [e["entry_id"] for e in kept] == expected_ids
    assert kept[-1]["entry_id"] == f"e{total:06d}"
    assert res["detail"]["totals"] == {"reserved_cny": total, "committed_cny": 0, "settled_cny": 0}
