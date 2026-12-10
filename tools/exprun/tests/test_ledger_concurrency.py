"""账本并发：Barrier 同键抢占、Event 控制的锁内交错。"""
import json
import threading

from exprun import ledger
from exprun.errors import ExprunError

KEY = ("/tmp/trace.json", "spend", "2026-01-01T00:00:00Z")


def _check_invariants(state_dir):
    data = json.loads((state_dir / "ledger.json").read_text())
    entries = data["entries"]
    keys = [(e["trace_realpath"], e["step"], e["started"]) for e in entries]
    assert len(keys) == len(set(keys))
    active = [e["job"] for e in entries if e["state"] in ("RESERVED", "COMMITTED")]
    assert len(active) == len(set(active))
    return entries


def test_barrier_same_key_exactly_one_wins(tmp_path):
    n = 8
    barrier = threading.Barrier(n)
    results = [None] * n

    def worker(i):
        barrier.wait(timeout=10)
        try:
            results[i] = ("ok", ledger.reserve(tmp_path, KEY, f"job-{i:03d}", 10))
        except ExprunError as exc:
            results[i] = ("err", exc)

    ts = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(30)
    oks = [r for r in results if r and r[0] == "ok"]
    errs = [r for r in results if r and r[0] == "err"]
    assert len(oks) == 1 and oks[0][1][1] is True
    assert len(errs) == 7
    assert all(e[1].code == "SPEND_ALREADY_USED" for e in errs)
    entries = _check_invariants(tmp_path)
    assert len(entries) == 1


def test_interleave_b_blocks_until_a_releases(tmp_path, monkeypatch):
    entered = threading.Event()
    release = threading.Event()
    b_started = threading.Event()
    b_done = threading.Event()
    a_ident = {}
    orig = ledger._load_ledger

    def patched(state_dir):
        data = orig(state_dir)
        if threading.get_ident() == a_ident.get("id"):
            entered.set()
            assert release.wait(timeout=20)
        return data

    monkeypatch.setattr(ledger, "_load_ledger", patched)
    out = {}

    def run_a():
        a_ident["id"] = threading.get_ident()
        out["a"] = ledger.reserve(tmp_path, KEY, "job-aaa", 10)

    def run_b():
        b_started.set()
        try:
            out["b"] = ledger.reserve(tmp_path, KEY, "job-bbb", 10)
        except ExprunError as exc:
            out["b_err"] = exc
        finally:
            b_done.set()

    ta = threading.Thread(target=run_a)
    ta.start()
    assert entered.wait(timeout=10)
    tb = threading.Thread(target=run_b)
    tb.start()
    assert b_started.wait(timeout=10)
    # A 仍在锁内：B 不得返回（有限等待只用于确认「未返回」，不用于判定先后）
    assert not b_done.wait(timeout=0.5)
    assert "b" not in out and "b_err" not in out
    release.set()
    ta.join(20)
    tb.join(20)
    assert out["a"][1] is True
    assert "b" not in out
    assert out["b_err"].code == "SPEND_ALREADY_USED"
    entries = _check_invariants(tmp_path)
    assert len(entries) == 1 and entries[0]["job"] == "job-aaa"
