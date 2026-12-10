"""exprun.state 原子写与 JSON 读取测试。"""

import hashlib
import os
import re
import threading

import pytest

from exprun import state as state_mod
from exprun.errors import ExprunError
from exprun.state import (
    JOB_STATES,
    atomic_write_bytes,
    atomic_write_json,
    job_lock,
    ledger_lock,
    load_job,
    read_json,
    save_job,
    sha256_file,
)


def test_atomic_write_json_roundtrip_and_surrogate(tmp_path):
    target = tmp_path / "data.json"
    payload = {
        "name": "exp-1",
        "items": [1, 2, 3],
        "zh": "中文",
        "surrogate": "\ud800",
    }

    atomic_write_json(target, payload)

    raw = target.read_bytes()
    assert b"\\ud800" in raw
    assert raw.isascii()
    assert read_json(target) == payload


def test_atomic_write_json_invalid_input(tmp_path):
    target = tmp_path / "bad.json"

    with pytest.raises(ExprunError) as exc_info:
        atomic_write_json(target, {"bad": {1, 2, 3}})

    assert exc_info.value.code == "INPUT_INVALID"
    assert list(tmp_path.iterdir()) == []


def test_atomic_write_json_replace_failure_preserves_old_and_cleans_tmp(tmp_path, monkeypatch):
    target = tmp_path / "state.json"
    atomic_write_json(target, {"version": 1})

    def fail_replace(src, dst):
        raise OSError("simulated replace failure")

    monkeypatch.setattr(os, "replace", fail_replace)

    with pytest.raises(OSError, match="simulated replace failure"):
        atomic_write_json(target, {"version": 2})

    assert read_json(target) == {"version": 1}
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize(
    "data",
    [
        b"\xff\xfe\x00\x80\x99",
        b"",
        b'{"a": 1, "b": "x"}  \n\t ',
    ],
)
def test_atomic_write_bytes_fidelity(tmp_path, data):
    target = tmp_path / "raw.bin"

    atomic_write_bytes(target, data)

    assert target.read_bytes() == data


@pytest.mark.parametrize("bad_data", ["not bytes", 123, None, bytearray(b"abc")])
def test_atomic_write_bytes_invalid_type(tmp_path, bad_data):
    target = tmp_path / "raw.bin"

    with pytest.raises(ExprunError) as exc_info:
        atomic_write_bytes(target, bad_data)

    assert exc_info.value.code == "INPUT_INVALID"
    assert not target.exists()


def test_atomic_write_bytes_replace_failure_preserves_old_and_cleans_tmp(tmp_path, monkeypatch):
    target = tmp_path / "raw.bin"
    atomic_write_bytes(target, b"old-content")

    def fail_replace(src, dst):
        raise RuntimeError("simulated replace error")

    monkeypatch.setattr(os, "replace", fail_replace)

    with pytest.raises(RuntimeError, match="simulated replace error"):
        atomic_write_bytes(target, b"new-content")

    assert target.read_bytes() == b"old-content"
    assert list(tmp_path.iterdir()) == [target]


def test_read_json_missing_returns_default(tmp_path):
    missing = tmp_path / "missing.json"

    assert read_json(missing) is None
    sentinel = {"default": True}
    assert read_json(missing, default=sentinel) == sentinel


@pytest.mark.parametrize(
    ("raw_bytes", "expected_error"),
    [
        (b"{not valid json", "JSONDecodeError"),
        (b"\xff\xfe\x00", "UnicodeDecodeError"),
    ],
)
def test_read_json_invalid_raises_internal(tmp_path, raw_bytes, expected_error):
    target = tmp_path / "corrupt.json"
    target.write_bytes(raw_bytes)

    with pytest.raises(ExprunError) as exc_info:
        read_json(target)

    err = exc_info.value
    assert err.code == "INTERNAL"
    assert err.detail == {"error": expected_error}


ISO_Z_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
JOB_FIELDS = (
    "job",
    "state",
    "attempt",
    "platform",
    "remote_id",
    "self_stop_requested",
    "self_stop",
    "fetched",
    "created",
    "updated",
)


def _job_record(state="NEW", job="job-001", **extra):
    rec = {
        "job": job,
        "state": state,
        "attempt": 0,
        "platform": None,
        "remote_id": None,
        "self_stop_requested": None,
        "self_stop": None,
        "fetched": False,
    }
    rec.update(extra)
    return rec


def test_job_states_exact_values():
    assert JOB_STATES == (
        "NEW",
        "CONFIRMED",
        "SUBMITTING",
        "SUBMIT_FAILED",
        "RUNNING",
        "DONE",
        "FAILED",
        "STOPPED",
    )


def test_load_job_missing_raises_job_not_found(state_dir):
    with pytest.raises(ExprunError) as exc_info:
        load_job(state_dir, "job-404")

    err = exc_info.value
    assert err.code == "JOB_NOT_FOUND"
    assert err.retryable is False
    assert err.action == "fix_input"


def test_save_job_first_write_fills_created_and_updated_utc_z(state_dir):
    save_job(state_dir, "job-001", _job_record())

    rec = load_job(state_dir, "job-001")
    assert set(rec) == set(JOB_FIELDS)
    assert ISO_Z_RE.match(rec["created"])
    assert ISO_Z_RE.match(rec["updated"])
    assert rec["state"] == "NEW"
    assert rec["job"] == "job-001"


def test_save_job_first_write_timestamps_use_clock(state_dir, monkeypatch):
    monkeypatch.setattr(state_mod, "_now_iso", lambda: "2026-12-10T08:00:00Z")

    save_job(state_dir, "job-001", _job_record())

    rec = load_job(state_dir, "job-001")
    assert rec["created"] == "2026-12-10T08:00:00Z"
    assert rec["updated"] == "2026-12-10T08:00:00Z"


def test_save_job_resave_keeps_created_and_refreshes_updated(state_dir, monkeypatch):
    monkeypatch.setattr(state_mod, "_now_iso", lambda: "2026-12-10T08:00:00Z")
    save_job(state_dir, "job-001", _job_record())
    first = load_job(state_dir, "job-001")

    monkeypatch.setattr(state_mod, "_now_iso", lambda: "2026-12-10T09:30:15Z")
    save_job(state_dir, "job-001", dict(first, state="CONFIRMED"))
    second = load_job(state_dir, "job-001")

    assert second["created"] == first["created"] == "2026-12-10T08:00:00Z"
    assert second["updated"] == "2026-12-10T09:30:15Z"
    assert second["state"] == "CONFIRMED"


def test_save_job_resave_without_created_in_record_keeps_stored_created(state_dir, monkeypatch):
    monkeypatch.setattr(state_mod, "_now_iso", lambda: "2026-12-10T08:00:00Z")
    save_job(state_dir, "job-001", _job_record())

    monkeypatch.setattr(state_mod, "_now_iso", lambda: "2026-12-10T10:00:00Z")
    save_job(state_dir, "job-001", _job_record(state="CONFIRMED"))

    rec = load_job(state_dir, "job-001")
    assert rec["created"] == "2026-12-10T08:00:00Z"
    assert rec["updated"] == "2026-12-10T10:00:00Z"


def test_save_job_load_job_full_roundtrip(state_dir):
    record = _job_record(
        state="RUNNING",
        attempt=2,
        platform="stub",
        remote_id="r-42",
        self_stop_requested=True,
        self_stop=False,
        fetched=True,
    )
    save_job(state_dir, "job-001", record)

    rec = load_job(state_dir, "job-001")
    for key, value in record.items():
        assert rec[key] == value
    assert ISO_Z_RE.match(rec["created"])
    assert ISO_Z_RE.match(rec["updated"])


@pytest.mark.parametrize("bad_state", ["new", "DONEE", "", None, 1])
def test_save_job_invalid_state_raises_internal(state_dir, bad_state):
    with pytest.raises(ExprunError) as exc_info:
        save_job(state_dir, "job-001", _job_record(state=bad_state))

    assert exc_info.value.code == "INTERNAL"
    assert not (state_dir / "jobs" / "job-001" / "job.json").exists()


def test_save_job_missing_state_raises_internal(state_dir):
    record = _job_record()
    del record["state"]

    with pytest.raises(ExprunError) as exc_info:
        save_job(state_dir, "job-001", record)

    assert exc_info.value.code == "INTERNAL"


def test_job_lock_creates_dir_and_releases(tmp_path):
    fresh_state_dir = tmp_path / "fresh_state"
    assert not fresh_state_dir.exists()

    with job_lock(fresh_state_dir, "job-001"):
        assert (fresh_state_dir / "jobs" / "job-001" / "lock").exists()

    with job_lock(fresh_state_dir, "job-001", timeout=0.2):
        pass


def test_ledger_lock_creates_dir_and_releases(tmp_path):
    fresh_state_dir = tmp_path / "fresh_state"
    assert not fresh_state_dir.exists()

    with ledger_lock(fresh_state_dir):
        assert (fresh_state_dir / "ledger.lock").exists()

    with ledger_lock(fresh_state_dir, timeout=0.2):
        pass


def test_job_lock_busy_raises_lock_busy_retryable(state_dir):
    entered = threading.Event()
    release = threading.Event()
    errors: list[ExprunError] = []

    def holder():
        with job_lock(state_dir, "job-001"):
            entered.set()
            release.wait(timeout=5.0)

    t = threading.Thread(target=holder)
    t.start()
    try:
        assert entered.wait(timeout=2.0)
        with pytest.raises(ExprunError) as exc_info:
            with job_lock(state_dir, "job-001", timeout=0.2):
                pass
        errors.append(exc_info.value)
    finally:
        release.set()
        t.join(timeout=2.0)

    assert len(errors) == 1
    assert errors[0].code == "LOCK_BUSY"
    assert errors[0].retryable is True


def test_ledger_lock_busy_raises_lock_busy_retryable(state_dir):
    entered = threading.Event()
    release = threading.Event()

    def holder():
        with ledger_lock(state_dir):
            entered.set()
            release.wait(timeout=5.0)

    t = threading.Thread(target=holder)
    t.start()
    try:
        assert entered.wait(timeout=2.0)
        with pytest.raises(ExprunError) as exc_info:
            with ledger_lock(state_dir, timeout=0.2):
                pass
    finally:
        release.set()
        t.join(timeout=2.0)

    assert exc_info.value.code == "LOCK_BUSY"
    assert exc_info.value.retryable is True


def test_different_jobs_and_ledger_locks_do_not_block(state_dir):
    with job_lock(state_dir, "job-001", timeout=0.2):
        with job_lock(state_dir, "job-002", timeout=0.2):
            with ledger_lock(state_dir, timeout=0.2):
                pass


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"hello exprun\n",
        os.urandom(200 * 1024),
    ],
)
def test_sha256_file_matches_hashlib(tmp_path, data):
    target = tmp_path / "sample.bin"
    target.write_bytes(data)

    digest = sha256_file(target)

    assert digest == hashlib.sha256(data).hexdigest()
    assert len(digest) == 64
    assert digest == digest.lower()


def test_sha256_file_missing_raises_input_invalid(tmp_path):
    missing = tmp_path / "does_not_exist.bin"

    with pytest.raises(ExprunError) as exc_info:
        sha256_file(missing)

    err = exc_info.value
    assert err.code == "INPUT_INVALID"
    assert err.detail == {"path": str(missing)}


def test_sha256_file_directory_and_surrogate_raise_input_invalid(tmp_path):
    with pytest.raises(ExprunError) as dir_exc:
        sha256_file(tmp_path)
    assert dir_exc.value.code == "INPUT_INVALID"
    assert dir_exc.value.detail == {"path": str(tmp_path)}

    surrogate_path = tmp_path / "bad_\ud800_name.bin"
    with pytest.raises(ExprunError) as surr_exc:
        sha256_file(surrogate_path)
    assert surr_exc.value.code == "INPUT_INVALID"
    assert surr_exc.value.detail == {"path": str(surrogate_path)}


@pytest.mark.parametrize("data", [b"\xff\xfe\x00", b"", b'{"a":1}  \n', os.urandom(100000)])
def test_atomic_write_bytes_sha256_matches_hashlib(tmp_path, data):
    target = tmp_path / "x.bin"
    atomic_write_bytes(target, data)
    assert sha256_file(target) == hashlib.sha256(data).hexdigest()


def test_sha256_file_unreadable_raises_input_invalid_with_path(tmp_path, monkeypatch):
    import builtins

    target = tmp_path / "locked.bin"
    target.write_bytes(b"abc")
    real_open = builtins.open

    def deny(file, *a, **k):
        if str(file) == str(target):
            raise PermissionError(13, "denied")
        return real_open(file, *a, **k)

    monkeypatch.setattr(builtins, "open", deny)
    with pytest.raises(ExprunError) as exc_info:
        sha256_file(target)
    assert exc_info.value.code == "INPUT_INVALID"
    assert exc_info.value.detail["path"] == str(target)
