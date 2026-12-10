"""spend 并发测试：Barrier + Event 控制交错，不用 sleep 作先后依据。"""

from __future__ import annotations

import json
import threading

from exprun import cli
from exprun.platforms import stub as stub_mod
from tests.test_submit_retry import _read_calls, _setup_confirmed_job, _write_trace


def _par(state_dir, argvs, before=None):
    barrier = threading.Barrier(len(argvs))
    results = [None] * len(argvs)

    def worker(i, argv):
        barrier.wait(timeout=10)
        if before:
            before(i)
        results[i] = cli.run(["--state-dir", str(state_dir), *argv])[1]

    ts = [threading.Thread(target=worker, args=(i, a)) for i, a in enumerate(argvs)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(timeout=30)
        assert not t.is_alive()
    return results


def test_concurrent_submit_only_one_succeeds(tmp_path, state_dir, run_cli):
    _setup_confirmed_job(tmp_path, run_cli, job="exp-001")
    started = [threading.Event(), threading.Event()]
    entered = threading.Event()

    def hook():
        entered.set()
        # 先进入者停在平台调用内，直到两个线程都已越过 Barrier 并开始调用
        assert started[0].wait(10) and started[1].wait(10)

    stub_mod.HOOKS["before_submit"] = hook
    try:
        results = _par(state_dir, [["submit", "--job", "exp-001"]] * 2,
                       before=lambda i: started[i].set())
    finally:
        stub_mod.HOOKS.clear()

    codes = sorted(r["code"] for r in results)
    assert codes == ["JOB_STATE_CONFLICT", "OK"], results
    assert entered.is_set()
    calls = [c for c in _read_calls(state_dir) if c["op"] == "submit"]
    assert len(calls) == 1
    ledger = json.loads((state_dir / "ledger.json").read_text(encoding="utf-8"))
    mine = [e for e in ledger["entries"] if e["job"] == "exp-001"]
    assert [e["state"] for e in mine] == ["COMMITTED"]


def test_concurrent_confirm_same_trace_only_one_succeeds(tmp_path, state_dir, run_cli):
    for job in ("exp-001", "exp-002"):
        _setup_confirmed_job(tmp_path, run_cli, job=job, confirm_job=False)
    trace = _write_trace(tmp_path / "shared_trace.json", step="shared")
    try:
        results = _par(state_dir, [
            ["confirm", "--job", "exp-001", "--trace", str(trace)],
            ["confirm", "--job", "exp-002", "--trace", str(trace)],
        ])
    finally:
        stub_mod.HOOKS.clear()

    assert sorted(r["code"] for r in results) == ["OK", "SPEND_ALREADY_USED"], results
    ledger = json.loads((state_dir / "ledger.json").read_text(encoding="utf-8"))
    assert len(ledger["entries"]) == 1
    loser = "exp-001" if results[0]["code"] != "OK" else "exp-002"
    rec = json.loads((state_dir / "jobs" / loser / "job.json").read_text(encoding="utf-8"))
    assert rec["state"] == "NEW"
