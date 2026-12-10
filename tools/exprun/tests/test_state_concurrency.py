"""job_lock / ledger_lock 并发互斥测试（Barrier + Event，不用 sleep 判定先后）。"""

import threading

import pytest

from exprun.errors import ExprunError
from exprun.state import job_lock, ledger_lock

T = 10


def _run_exclusion(make_lock):
    barrier = threading.Barrier(2)
    first_inside = threading.Event()
    release = threading.Event()
    second_in = threading.Event()
    order = []
    errors = []

    def first():
        try:
            with make_lock():
                order.append("first_in")
                first_inside.set()
                barrier.wait(T)  # 与后者同时进入竞争：此时前者持锁
                assert release.wait(T)
                order.append("first_out")
        except BaseException as e:
            errors.append(e)
            first_inside.set()
            barrier.abort()

    def second():
        try:
            assert first_inside.wait(T)
            barrier.wait(T)
            with make_lock():
                order.append("second_in")
                second_in.set()
        except BaseException as e:
            errors.append(e)

    t1 = threading.Thread(target=first)
    t2 = threading.Thread(target=second)
    t1.start()
    t2.start()
    assert first_inside.wait(T)
    # 有界等待：先进入者持锁期间后者不得进入
    assert not second_in.wait(0.3)
    assert order == ["first_in"]
    release.set()
    t1.join(T)
    t2.join(T)
    assert not errors
    assert second_in.is_set()
    assert order == ["first_in", "first_out", "second_in"]


def test_job_lock_mutual_exclusion(tmp_path):
    _run_exclusion(lambda: job_lock(tmp_path, "job-aaa", timeout=T))


def test_ledger_lock_mutual_exclusion(tmp_path):
    _run_exclusion(lambda: ledger_lock(tmp_path, timeout=T))


class _Holder:
    def __init__(self, make_holder):
        self.holding = threading.Event()
        self.release = threading.Event()
        self.make_holder = make_holder

    def __enter__(self):
        def run():
            with self.make_holder():
                self.holding.set()
                self.release.wait(T)

        self.t = threading.Thread(target=run)
        self.t.start()
        assert self.holding.wait(T)
        return self

    def __exit__(self, *a):
        self.release.set()
        self.t.join(T)


def test_job_lock_busy_returns_lock_busy_retryable(tmp_path):
    with _Holder(lambda: job_lock(tmp_path, "job-aaa")):
        with pytest.raises(ExprunError) as ei:
            with job_lock(tmp_path, "job-aaa", timeout=0.2):
                pass
    assert ei.value.code == "LOCK_BUSY"
    assert ei.value.retryable is True


def test_ledger_lock_busy_returns_lock_busy_retryable(tmp_path):
    with _Holder(lambda: ledger_lock(tmp_path)):
        with pytest.raises(ExprunError) as ei:
            with ledger_lock(tmp_path, timeout=0.2):
                pass
    assert ei.value.code == "LOCK_BUSY"
    assert ei.value.retryable is True


def test_different_jobs_do_not_block(tmp_path):
    with _Holder(lambda: job_lock(tmp_path, "job-aaa")):
        with job_lock(tmp_path, "job-bbb", timeout=0.2):
            pass


def test_job_lock_held_does_not_block_ledger_lock(tmp_path):
    with _Holder(lambda: job_lock(tmp_path, "job-aaa")):
        with ledger_lock(tmp_path, timeout=0.2):
            pass


def test_ledger_lock_held_does_not_block_job_lock(tmp_path):
    with _Holder(lambda: ledger_lock(tmp_path)):
        with job_lock(tmp_path, "job-aaa", timeout=0.2):
            pass
