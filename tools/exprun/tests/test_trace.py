"""exprun.trace.load_spend_approval 单元测试（流程记录全部由测试在 tmp_path 造）。"""

from __future__ import annotations

import json
import os

import pytest

from exprun import config
from exprun.errors import ExprunError
from exprun.trace import load_spend_approval


_MISSING = object()


def _spend(step="spend_step", started="2026-12-10T01:00:00Z", role="HUMAN",
           actor=_MISSING, decide="同意", cost=50, fmt="exp_spend_v4",
           ev_type="task", source="external"):
    result = {"decide": decide}
    if cost is not _MISSING:
        result["cost_cap_cny"] = cost
    ev = {
        "type": ev_type,
        "source": source,
        "step": step,
        "started": started,
        "format": fmt,
        "result": result,
    }
    if role is not _MISSING:
        ev["role"] = role
    if actor is not _MISSING:
        ev["actor"] = actor
    return ev


def _other(step="other", started="2026-12-10T00:59:00Z"):
    return {
        "type": "task",
        "step": step,
        "started": started,
        "role": "ROBOT",
        "format": "exp_next_v4",
        "result": {"decide": "同意"},
    }


def _write(path, events):
    path.write_text(json.dumps({"events": events}), encoding="utf-8")
    return str(path)


def _expect(code, reason=None):
    def _check(exc_info):
        err = exc_info.value
        assert err.code == code
        if reason is not None:
            assert err.detail.get("reason") == reason
        return True
    return _check


# ---- 验收 1：正常批准与键 ----

def test_single_human_agreed_returns_key_and_cap(tmp_path):
    path = _write(tmp_path / "trace.json", [_other(), _spend(cost=50)])
    got = load_spend_approval(path)
    assert got == {
        "key": (os.path.realpath(path), "spend_step", "2026-12-10T01:00:00Z"),
        "cost_cap_cny": 50.0,
    }
    assert isinstance(got["cost_cap_cny"], float)


def test_symlink_and_real_path_give_same_key(tmp_path):
    real = _write(tmp_path / "trace.json", [_spend()])
    link = tmp_path / "link.json"
    os.symlink(real, link)
    assert load_spend_approval(str(link))["key"] == load_spend_approval(real)["key"]


def test_step_and_started_are_stringified(tmp_path):
    path = _write(tmp_path / "trace.json", [_spend(step=7, started=1700000000)])
    assert load_spend_approval(path)["key"][1:] == ("7", "1700000000")


# ---- 验收 1 补充：「最后一条」规则的排列 ----

def test_earlier_disagree_then_later_agree_is_approved(tmp_path):
    path = _write(tmp_path / "trace.json", [
        _spend(started="t1", decide="不同意"),
        _spend(started="t2", decide="同意", cost=10),
    ])
    got = load_spend_approval(path)
    assert got["key"][2] == "t2"
    assert got["cost_cap_cny"] == 10.0


def test_non_spend_events_after_approval_are_ignored(tmp_path):
    path = _write(tmp_path / "trace.json", [_spend(started="t1"), _other(), _other(step="x")])
    assert load_spend_approval(path)["key"][2] == "t1"


# ---- 验收 2：SPEND_NOT_APPROVED ----

def test_earlier_agree_then_later_human_disagree_is_not_agreed(tmp_path):
    path = _write(tmp_path / "trace.json", [
        _spend(started="t1", decide="同意"),
        _spend(started="t2", decide="不同意"),
    ])
    with pytest.raises(ExprunError) as exc:
        load_spend_approval(path)
    assert _expect("SPEND_NOT_APPROVED", "not_agreed")(exc)


def test_earlier_human_agree_then_later_non_human_agree_is_not_human(tmp_path):
    path = _write(tmp_path / "trace.json", [
        _spend(started="t1", role="HUMAN", decide="同意"),
        _spend(started="t2", role="ROBOT", decide="同意"),
    ])
    with pytest.raises(ExprunError) as exc:
        load_spend_approval(path)
    assert _expect("SPEND_NOT_APPROVED", "not_human")(exc)


def test_actor_human_external_backfill_accepted(tmp_path):
    path = _write(tmp_path / "trace.json", [
        _spend(started="t1", role=_MISSING, actor="HUMAN", decide="同意", cost=25),
    ])
    got = load_spend_approval(path)
    assert got["key"][2] == "t1"
    assert got["cost_cap_cny"] == 25.0

    path2 = _write(tmp_path / "trace2.json", [
        _spend(started="t2", role="HUMAN", actor="workflow_ctl", decide="同意", cost=30),
    ])
    got2 = load_spend_approval(path2)
    assert got2["key"][2] == "t2"
    assert got2["cost_cap_cny"] == 30.0


def test_non_task_or_non_external_spend_events_ignored(tmp_path):
    waiting_ev = {"type": "task", "step": 3, "role": "HUMAN", "format": "exp_spend_v4", "status": "waiting"}
    note_ev = _spend(started="t2", ev_type="note", source="external")
    path_only_ignored = _write(tmp_path / "trace1.json", [waiting_ev, note_ev])
    with pytest.raises(ExprunError) as exc:
        load_spend_approval(path_only_ignored)
    assert _expect("SPEND_NOT_APPROVED", "no_spend_event")(exc)

    path_with_real = _write(tmp_path / "trace2.json", [_spend(started="t1", cost=40), waiting_ev, note_ev])
    got = load_spend_approval(path_with_real)
    assert got["key"][2] == "t1"
    assert got["cost_cap_cny"] == 40.0


def test_no_spend_event_is_no_spend_event(tmp_path):
    path = _write(tmp_path / "trace.json", [_other(), _other(step="y")])
    with pytest.raises(ExprunError) as exc:
        load_spend_approval(path)
    assert _expect("SPEND_NOT_APPROVED", "no_spend_event")(exc)


def test_empty_events_is_no_spend_event(tmp_path):
    path = _write(tmp_path / "trace.json", [])
    with pytest.raises(ExprunError) as exc:
        load_spend_approval(path)
    assert _expect("SPEND_NOT_APPROVED", "no_spend_event")(exc)


# ---- 验收 3：COST_CAP_INVALID ----

@pytest.mark.parametrize("cost", [0, 1001, 1000.01, True, False, -5, "50", float("nan"), float("inf"), [10]])
def test_invalid_cost_cap_rejected(tmp_path, cost):
    path = _write(tmp_path / "trace.json", [_spend(cost=cost)])
    with pytest.raises(ExprunError) as exc:
        load_spend_approval(path)
    assert exc.value.code == "COST_CAP_INVALID"


@pytest.mark.parametrize("cost", [_MISSING, None])
def test_missing_or_null_cost_cap_uses_default_10(tmp_path, cost):
    # 人定 2026-12-10：同意时不写上限（缺失或 null）按默认 10 元
    path = _write(tmp_path / "trace.json", [_spend(cost=cost)])
    got = load_spend_approval(path)
    assert got["cost_cap_cny"] == 10.0
    assert isinstance(got["cost_cap_cny"], float)
    assert got["cost_cap_cny"] == float(config.DEFAULT_COST_CAP_CNY)


def test_explicit_cost_cap_overrides_default(tmp_path):
    path = _write(tmp_path / "trace.json", [_spend(cost=25)])
    assert load_spend_approval(path)["cost_cap_cny"] == 25.0


def test_explicit_cost_cap_over_hard_cap_still_rejected(tmp_path):
    path = _write(tmp_path / "trace.json", [_spend(cost=1000.01)])
    with pytest.raises(ExprunError) as exc:
        load_spend_approval(path)
    assert _expect("COST_CAP_INVALID", "over_cap")(exc)


def test_invalid_explicit_cost_cap_reasons_unchanged(tmp_path):
    for cost, reason in [(True, "not_number"), ("5", "not_number"), (float("nan"), "not_finite"),
                         (0, "not_positive"), (-1, "not_positive")]:
        path = _write(tmp_path / f"t_{reason}_{cost!s}.json", [_spend(cost=cost)])
        with pytest.raises(ExprunError) as exc:
            load_spend_approval(path)
        assert _expect("COST_CAP_INVALID", reason)(exc)


def test_cost_cap_boundaries_accepted(tmp_path):
    path = _write(tmp_path / "trace.json", [_spend(cost=config.HARD_CAP_CNY)])
    assert load_spend_approval(path)["cost_cap_cny"] == float(config.HARD_CAP_CNY)
    path2 = _write(tmp_path / "trace2.json", [_spend(cost=0.5)])
    assert load_spend_approval(path2)["cost_cap_cny"] == 0.5


def test_cost_cap_check_skipped_when_not_agreed(tmp_path):
    # 决定先于金额判断：不同意时即使金额非法也报 SPEND_NOT_APPROVED。
    path = _write(tmp_path / "trace.json", [_spend(decide="不同意", cost=0)])
    with pytest.raises(ExprunError) as exc:
        load_spend_approval(path)
    assert exc.value.code == "SPEND_NOT_APPROVED"


# ---- 验收 4：TRACE_INVALID ----

def test_missing_file_is_trace_invalid(tmp_path):
    with pytest.raises(ExprunError) as exc:
        load_spend_approval(str(tmp_path / "nope.json"))
    assert exc.value.code == "TRACE_INVALID"


def test_directory_is_trace_invalid(tmp_path):
    with pytest.raises(ExprunError) as exc:
        load_spend_approval(str(tmp_path))
    assert exc.value.code == "TRACE_INVALID"


def test_non_json_is_trace_invalid(tmp_path):
    path = tmp_path / "trace.json"
    path.write_text("not json {", encoding="utf-8")
    with pytest.raises(ExprunError) as exc:
        load_spend_approval(str(path))
    assert exc.value.code == "TRACE_INVALID"


def test_invalid_utf8_bytes_is_trace_invalid(tmp_path):
    path = tmp_path / "trace.json"
    path.write_bytes(b"\xff\xfe\x00bad")
    with pytest.raises(ExprunError) as exc:
        load_spend_approval(str(path))
    assert exc.value.code == "TRACE_INVALID"


def test_lone_surrogate_in_step_is_trace_invalid(tmp_path):
    # json.dumps 默认 ensure_ascii=True，写入的是 \ud800 转义，读回成孤立代理。
    path = _write(tmp_path / "trace.json", [_spend(step="\ud800")])
    with pytest.raises(ExprunError) as exc:
        load_spend_approval(path)
    assert exc.value.code == "TRACE_INVALID"


def test_missing_events_key_is_trace_invalid(tmp_path):
    path = tmp_path / "trace.json"
    path.write_text(json.dumps({"other": []}), encoding="utf-8")
    with pytest.raises(ExprunError) as exc:
        load_spend_approval(str(path))
    assert exc.value.code == "TRACE_INVALID"


def test_other_events_missing_step_or_started_still_approved(tmp_path):
    no_step = {"type": "meta", "started": "t0"}
    no_started = {"type": "task", "step": 1, "role": "ROBOT", "format": "exp_next_v4"}
    both_missing = {"type": "note", "text": "hello"}
    path = _write(tmp_path / "trace.json", [
        no_step,
        no_started,
        _spend(step=5, started="t5", cost=88),
        both_missing,
    ])
    got = load_spend_approval(path)
    assert got == {
        "key": (os.path.realpath(path), "5", "t5"),
        "cost_cap_cny": 88.0,
    }


def test_event_missing_step_is_trace_invalid(tmp_path):
    ev = _spend()
    del ev["step"]
    path = _write(tmp_path / "trace.json", [ev])
    with pytest.raises(ExprunError) as exc:
        load_spend_approval(path)
    assert exc.value.code == "TRACE_INVALID"


def test_event_missing_started_is_trace_invalid(tmp_path):
    ev = _spend()
    del ev["started"]
    path = _write(tmp_path / "trace.json", [ev])
    with pytest.raises(ExprunError) as exc:
        load_spend_approval(path)
    assert exc.value.code == "TRACE_INVALID"


@pytest.mark.parametrize("bad_val", [None, True, False, [], {}])
def test_selected_event_invalid_step_or_started_type_is_trace_invalid(tmp_path, bad_val):
    p1 = _write(tmp_path / "t1.json", [_spend(step=bad_val)])
    with pytest.raises(ExprunError) as exc1:
        load_spend_approval(p1)
    assert exc1.value.code == "TRACE_INVALID"

    p2 = _write(tmp_path / "t2.json", [_spend(started=bad_val)])
    with pytest.raises(ExprunError) as exc2:
        load_spend_approval(p2)
    assert exc2.value.code == "TRACE_INVALID"


def test_selected_event_missing_step_or_started_precedes_not_human_and_not_agreed(tmp_path):
    ev_no_step = _spend(role="ROBOT", decide="不同意", cost=0)
    del ev_no_step["step"]
    p1 = _write(tmp_path / "t1.json", [ev_no_step])
    with pytest.raises(ExprunError) as exc1:
        load_spend_approval(p1)
    assert exc1.value.code == "TRACE_INVALID"

    ev_no_started = _spend(role="ROBOT", decide="不同意", cost=0)
    del ev_no_started["started"]
    p2 = _write(tmp_path / "t2.json", [ev_no_started])
    with pytest.raises(ExprunError) as exc2:
        load_spend_approval(p2)
    assert exc2.value.code == "TRACE_INVALID"
