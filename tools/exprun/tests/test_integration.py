"""集成测试：参考文本 integration 的每个场景一个测试函数（全部离线）。"""

from __future__ import annotations

import hashlib
import io
import json
import os
import pathlib
import re
import subprocess
import sys
import tarfile
import threading
import zipfile
from unittest.mock import patch

from devtools.cmdtable import build_temp_table, render_command
from exprun import ledger as ledger_mod
from exprun.platforms import stub as stub_mod
from exprun.platforms.stub import StubPlatform
from tests.test_spend_concurrency import _par
from tests.repo_paths import CMD_TABLE, V3_WF, premerge_base_table
from tests.test_submit_retry import (
    _read_calls,
    _setup_confirmed_job,
    _write_control,
)

ROOT = pathlib.Path(__file__).resolve().parent.parent
# 合入后用仓库内命令表；它已含 exprun_* 表项，合并前先用 premerge_base_table 去掉
BASE_TABLE = CMD_TABLE
RESULT_KEYS = {"ok", "code", "retryable", "action", "detail"}


def _remote(state_dir, job, attempt=1):
    return state_dir / "stub_remote" / "runs" / f"stub-{job}-{attempt}"


def _set_phase(state_dir, job, phase, attempt=1, alive=None, outputs=None):
    d = _remote(state_dir, job, attempt)
    rj = d / "run.json"
    data = json.loads(rj.read_text(encoding="utf-8"))
    data["phase"] = phase
    if alive is not None:
        data["instance_alive"] = alive
    rj.write_text(json.dumps(data), encoding="utf-8")
    for name, content in (outputs or {}).items():
        (d / "outputs").mkdir(parents=True, exist_ok=True)
        (d / "outputs" / name).write_bytes(content)


def _job(state_dir, job):
    return json.loads((state_dir / "jobs" / job / "job.json").read_text(encoding="utf-8"))


def _entries(state_dir, job=None):
    p = state_dir / "ledger.json"
    if not p.is_file():
        return []
    es = json.loads(p.read_text(encoding="utf-8"))["entries"]
    return [e for e in es if job is None or e["job"] == job]


def _ok(run_cli, argv):
    rc, res = run_cli(argv)
    assert rc == 0 and res["ok"] is True, (argv, res)
    return res


def _fail(run_cli, argv, code, action=None):
    rc, res = run_cli(argv)
    assert rc == 1 and res["ok"] is False, (argv, res)
    assert res["code"] == code, (argv, res)
    if action is not None:
        assert res["action"] == action, (argv, res)
    return res


def _spec(tmp_path, job, **kw):
    spec = {"job": job, "platform": "stub", "entry": "train.py",
            "runs": [{"arm": "a", "seed": 1, "eval_sets": []}], "max_hours": 2,
            "self_stop": False}
    spec.update(kw)
    p = tmp_path / f"spec_{job}.json"
    p.write_text(json.dumps(spec), encoding="utf-8")
    return p


def _lock(tmp_path, job):
    p = tmp_path / f"req_{job}.lock"
    p.write_text("# lock\n", encoding="utf-8")
    return p


def _preflight_args(job, spec, lock):
    return ["preflight", "--job", job, "--job-spec", str(spec), "--lock", str(lock)]


def _trace(tmp_path, name, started, decides=("同意",), cap=50):
    events = [{"type": "task", "source": "external", "step": "gate", "started": started,
               "role": "HUMAN", "format": "exp_spend_v4",
               "result": {"decide": d, "cost_cap_cny": cap}} for d in decides]
    p = tmp_path / name
    p.write_text(json.dumps({"events": events}), encoding="utf-8")
    return p


# ---------------------------------------------------------------- 1
def test_scenario_full_flow_via_temp_cmd_table(tmp_path):
    """场景：全流程正例（经临时命令表，stub 平台）"""
    assert BASE_TABLE.is_file() and os.access(BASE_TABLE, os.R_OK)
    sd = tmp_path / "st"
    sd.mkdir()
    table = build_temp_table(premerge_base_table(tmp_path / "premerge.json"),
                             ROOT / "exprun_cmd_table.fragment.json", sd,
                             ROOT / "exprun.py", tmp_path / "t.json")
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "helper.py").write_text("X = 1\n", encoding="utf-8")
    (proj / "train.py").write_text("import helper\n", encoding="utf-8")
    job = "full-001"
    spec = _spec(tmp_path, job, self_stop=True,
                 runs=[{"arm": "base", "seed": 7, "eval_sets": ["dev"]}])
    lock = _lock(tmp_path, job)
    prereg = tmp_path / "prereg.json"
    prereg.write_text(json.dumps({"eval_scope": {"by_set": {"dev": ["base@7"]}}}), encoding="utf-8")
    psha = hashlib.sha256(prereg.read_bytes()).hexdigest()
    trace = _trace(tmp_path, "tr.json", "2026-12-10T01:00:00Z")

    def run(name, params):
        argv = render_command(table, name, params)
        p = subprocess.run([sys.executable, *argv], capture_output=True, text=True, timeout=60)
        res = json.loads(p.stdout.splitlines()[-1])
        assert set(res) == RESULT_KEYS, res
        assert res["ok"] is True and p.returncode == 0, (name, res, p.stderr)
        return res

    run("exprun_manifest_build", {"job": job, "root": str(proj)})
    run("exprun_manifest_verify", {"job": job})
    run("exprun_preflight", {"job": job, "job_spec": str(spec), "lock": str(lock)})
    run("exprun_prereg_check", {"job": job, "job_spec": str(spec), "prereg": str(prereg),
                                "prereg_sha256": psha})
    run("exprun_confirm", {"job": job, "trace": str(trace)})
    res = run("exprun_submit", {"job": job})
    assert res["detail"]["self_stop"] is True
    _set_phase(sd, job, "DONE", outputs={"a.bin": b"\x00\x01abc", "b.txt": b"hello\n"})
    run("exprun_watch", {"job": job, "max_seconds": 1, "interval": 1})
    run("exprun_status", {"job": job})
    dest = tmp_path / "out"
    run("exprun_fetch", {"job": job, "dest": str(dest)})
    for n in ("a.bin", "b.txt"):
        assert (dest / n).read_bytes() == (_remote(sd, job) / "outputs" / n).read_bytes()
    res = run("exprun_stop", {"job": job})
    assert res["detail"]["fetched"] is True
    assert _job(sd, job)["state"] == "STOPPED" and _job(sd, job)["fetched"] is True
    res = run("exprun_ledger", {})
    es = res["detail"]["entries"]
    assert len(es) == 1 and es[0]["state"] == "SETTLED"
    assert es[0]["settled_cny"] == 50 and es[0]["cost_known"] is False
    assert res["detail"]["totals"]["settled_cny"] == es[0]["settled_cny"]
    ops = [c["op"] for c in _read_calls(sd)]
    assert ops.count("submit") == 1 and ops.count("stop") == 1


# ---------------------------------------------------------------- 2
def test_scenario_two_level_forbidden_and_holdout(tmp_path, state_dir, run_cli):
    """场景：两级禁传与 holdout 放行"""
    job = "hold-001"
    root = tmp_path / "p1"
    (root / "data").mkdir(parents=True)
    (root / "train.py").write_text("import json\n", encoding="utf-8")
    (root / "data" / "x_answers.jsonl").write_text("{}\n", encoding="utf-8")
    build = ["manifest", "build", "--job", job, "--root", str(root)]
    _fail(run_cli, build, "MANIFEST_FORBIDDEN")
    (root / "data" / "x_answers.jsonl").unlink()
    (root / "holdout2").mkdir()
    (root / "holdout2" / "a.jsonl").write_text("{}\n", encoding="utf-8")
    (root / "H800_eval.jsonl").write_text("{}\n", encoding="utf-8")
    _fail(run_cli, build, "MANIFEST_HOLDOUT_BLOCKED")
    prereg = tmp_path / "prereg.json"
    prereg.write_text(json.dumps({"eval_scope": {"by_set": {}}}), encoding="utf-8")
    sha = hashlib.sha256(prereg.read_bytes()).hexdigest()
    _fail(run_cli, build + ["--allow-holdout", "--prereg", str(prereg), "--prereg-sha256", "0" * 64],
          "PREREG_SHA_MISMATCH")
    res = _ok(run_cli, build + ["--allow-holdout", "--prereg", str(prereg), "--prereg-sha256", sha])
    assert res["detail"]["allow_holdout"] is True
    spec = _spec(tmp_path, job)
    lock = _lock(tmp_path, job)
    _ok(run_cli, _preflight_args(job, spec, lock))
    trace = _trace(tmp_path, "tr.json", "2026-12-10T01:00:00Z")
    _fail(run_cli, ["confirm", "--job", job, "--trace", str(trace)], "PREREG_REQUIRED", "prereg_check")
    _fail(run_cli, ["prereg-check", "--job", job, "--job-spec", str(spec), "--prereg",
                    str(tmp_path / "nope.json"), "--prereg-sha256", sha], "PREREG_SHA_MISMATCH")
    _ok(run_cli, ["prereg-check", "--job", job, "--job-spec", str(spec), "--prereg", str(prereg),
                  "--prereg-sha256", sha])
    _ok(run_cli, ["confirm", "--job", job, "--trace", str(trace)])
    assert len(_entries(state_dir, job)) == 1

    # 归档（新 job）
    job2 = "arch-001"
    root2 = tmp_path / "p2"
    root2.mkdir()
    (root2 / "train.py").write_text("import json\n", encoding="utf-8")
    tgz = root2 / "pack.tar.gz"
    with tarfile.open(tgz, "w:gz") as t:
        data = b"{}\n"
        ti = tarfile.TarInfo("inner/x_answers.jsonl")
        ti.size = len(data)
        t.addfile(ti, io.BytesIO(data))
    allow = ["--allow-holdout", "--prereg", str(prereg), "--prereg-sha256", sha]
    b2 = ["manifest", "build", "--job", job2, "--root", str(root2)] + allow
    res = _fail(run_cli, b2, "MANIFEST_FORBIDDEN")
    assert any("x_answers" in (h.get("member") or "") for h in res["detail"]["hits"]), res
    tgz.unlink()
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w") as z:
        z.writestr("a.txt", "x" * 2000)
    (root2 / "bad.zip").write_bytes(zbuf.getvalue()[: len(zbuf.getvalue()) // 2])
    _fail(run_cli, b2, "MANIFEST_ARCHIVE_UNREADABLE")

    # 符号链接（新 job）
    job3 = "link-001"
    root3 = tmp_path / "p3"
    root3.mkdir()
    (root3 / "train.py").write_text("import json\n", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "f.txt").write_text("x", encoding="utf-8")
    os.symlink(outside, root3 / "ext")
    b3 = ["manifest", "build", "--job", job3, "--root", str(root3)]
    _fail(run_cli, b3, "MANIFEST_PATH_ESCAPE")
    (root3 / "ext").unlink()
    (root3 / "holdout2").mkdir()
    (root3 / "holdout2" / "a.jsonl").write_text("{}\n", encoding="utf-8")
    os.symlink(root3 / "holdout2", root3 / "d")
    _fail(run_cli, b3, "MANIFEST_HOLDOUT_BLOCKED")
    assert _entries(state_dir, job2) == [] and _entries(state_dir, job3) == []


# ---------------------------------------------------------------- 3
def test_scenario_approval_single_use_last_only(tmp_path, state_dir, run_cli):
    """场景：批准只能用一次、只认最后一条"""
    ja, jb = "j_a001", "j_b001"
    for j in (ja, jb):
        _setup_confirmed_job(tmp_path, run_cli, job=j, confirm_job=False)
    t_bad = _trace(tmp_path, "bad.json", "2026-12-10T01:00:00Z", decides=("同意", "不同意"))
    _fail(run_cli, ["confirm", "--job", ja, "--trace", str(t_bad)], "SPEND_NOT_APPROVED")
    t_ok = _trace(tmp_path, "ok.json", "2026-12-10T02:00:00Z")
    res = _par(state_dir, [["confirm", "--job", ja, "--trace", str(t_ok)],
                           ["confirm", "--job", jb, "--trace", str(t_ok)]])
    assert sorted(r["code"] for r in res) == ["OK", "SPEND_ALREADY_USED"], res
    winner, loser = (ja, jb) if res[0]["code"] == "OK" else (jb, ja)
    es = _entries(state_dir)
    assert len(es) == 1 and es[0]["state"] == "RESERVED" and es[0]["job"] == winner
    again = _ok(run_cli, ["confirm", "--job", winner, "--trace", str(t_ok)])
    assert again["detail"]["already"] is True
    assert len(_entries(state_dir)) == 1
    _fail(run_cli, ["submit", "--job", loser], "JOB_STATE_CONFLICT", "confirm")
    assert [c for c in _read_calls(state_dir) if c["op"] == "submit"] == []


# ---------------------------------------------------------------- 4
def test_scenario_submit_failure_and_retry_no_double_spend(tmp_path, state_dir, run_cli):
    """场景：提交失败与重试不重复花钱"""
    j1, j2 = "fail-001", "race-001"
    _, _, trace1 = _setup_confirmed_job(tmp_path, run_cli, job=j1)
    _write_control(state_dir, {"submit_error": "after_create"})
    r = _fail(run_cli, ["submit", "--job", j1], "PLATFORM_ERROR", "retry")
    assert r["retryable"] is False
    assert _job(state_dir, j1)["state"] == "SUBMIT_FAILED"
    assert _ok(run_cli, ["status", "--job", j1])["action"] == "retry"
    _fail(run_cli, ["confirm", "--job", j1, "--trace", str(trace1)], "JOB_STATE_CONFLICT", "retry")
    assert _job(state_dir, j1)["state"] == "SUBMIT_FAILED"
    r = _ok(run_cli, ["retry", "--job", j1])
    assert r["detail"]["adopted"] is True
    subs = [c for c in _read_calls(state_dir) if c["op"] == "submit" and c["job"] == j1]
    assert len(subs) == 1
    assert [e["state"] for e in _entries(state_dir, j1)] == ["COMMITTED"]

    _write_control(state_dir, {"submit_error": "none"})
    _setup_confirmed_job(tmp_path, run_cli, job=j2)
    started = [threading.Event(), threading.Event()]

    def hook():
        assert started[0].wait(10) and started[1].wait(10)

    stub_mod.HOOKS["before_submit"] = hook
    try:
        res = _par(state_dir, [["submit", "--job", j2]] * 2, before=lambda i: started[i].set())
    finally:
        stub_mod.HOOKS.clear()
    assert sorted(x["code"] for x in res) == ["JOB_STATE_CONFLICT", "OK"], res
    assert len([c for c in _read_calls(state_dir) if c["op"] == "submit" and c["job"] == j2]) == 1

    s1 = _ok(run_cli, ["stop", "--job", j1])
    assert s1["detail"]["instance_stopped"] is True and s1["detail"]["settled_cny"] is not None
    s2 = _ok(run_cli, ["stop", "--job", j1])
    assert s2["detail"]["already"] is True and s2["detail"]["instance_stopped"] is False
    assert s2["detail"]["settled_cny"] is None
    assert len([c for c in _read_calls(state_dir) if c["op"] == "stop" and c["job"] == j1]) == 1
    assert [e["state"] for e in _entries(state_dir, j1)] == ["SETTLED"]


# ---------------------------------------------------------------- 5
def test_scenario_changed_after_confirm_action_path(tmp_path, state_dir, run_cli):
    """场景：确认后文件变了：按 action 走得通"""
    ja, jb = "chg-001", "chg-002"
    root, spec, trace_old = _setup_confirmed_job(tmp_path, run_cli, job=ja)
    with open(root / "train.py", "a", encoding="utf-8") as f:
        f.write("Y = 2\n")
    _fail(run_cli, ["submit", "--job", ja], "MANIFEST_MISMATCH", "stop")
    assert _job(state_dir, ja)["state"] == "CONFIRMED"
    assert _read_calls(state_dir) == []
    _ok(run_cli, ["stop", "--job", ja])
    assert _job(state_dir, ja)["state"] == "STOPPED"
    assert [e["state"] for e in _entries(state_dir, ja)] == ["RELEASED"]
    _ok(run_cli, ["manifest", "build", "--job", ja, "--root", str(root)])
    _ok(run_cli, _preflight_args(ja, spec, tmp_path / f"req_{ja}.lock"))
    _fail(run_cli, ["confirm", "--job", ja, "--trace", str(trace_old)], "SPEND_ALREADY_USED")
    t_new = _trace(tmp_path, "new.json", "2026-12-10T09:00:00Z")
    _ok(run_cli, ["confirm", "--job", ja, "--trace", str(t_new)])
    _ok(run_cli, ["submit", "--job", ja])
    assert sorted(e["state"] for e in _entries(state_dir, ja)) == ["COMMITTED", "RELEASED"]

    _setup_confirmed_job(tmp_path, run_cli, job=jb)
    _write_control(state_dir, {"submit_error": "after_create"})
    _fail(run_cli, ["submit", "--job", jb], "PLATFORM_ERROR")
    assert _job(state_dir, jb)["state"] == "SUBMIT_FAILED"
    _set_phase(state_dir, jb, "RUNNING", outputs={"o.txt": b"data"})
    s = _ok(run_cli, ["stop", "--job", jb])
    assert s["detail"]["instance_stopped"] is True
    assert [e["state"] for e in _entries(state_dir, jb)] == ["SETTLED"]
    assert _job(state_dir, jb)["remote_id"] == f"stub-{jb}-1"
    dest = tmp_path / "d5"
    _ok(run_cli, ["fetch", "--job", jb, "--dest", str(dest)])
    assert (dest / "o.txt").read_bytes() == b"data"


# ---------------------------------------------------------------- 6
def test_scenario_orphan_reservation_released(tmp_path, state_dir, run_cli):
    """场景：confirm 中断留下的孤立预留可被释放"""
    job = "orph-001"
    _setup_confirmed_job(tmp_path, run_cli, job=job, confirm_job=False)
    ledger_mod.reserve(state_dir, ("/old/trace.json", "gate", "2026-01-01T00:00:00Z"), job, 50)
    t_new = _trace(tmp_path, "new.json", "2026-12-10T05:00:00Z")
    _fail(run_cli, ["confirm", "--job", job, "--trace", str(t_new)], "JOB_STATE_CONFLICT")
    s = _ok(run_cli, ["stop", "--job", job])["detail"]
    assert s["noop"] is False and s["state"] == "NEW"
    assert s["instance_stopped"] is False and s["settled_cny"] is None
    led = _ok(run_cli, ["ledger", "--job", job])["detail"]
    assert [e["state"] for e in led["entries"]] == ["RELEASED"]
    assert led["totals"] == {"reserved_cny": 0, "committed_cny": 0, "settled_cny": 0}
    c = _ok(run_cli, ["confirm", "--job", job, "--trace", str(t_new)])
    assert c["detail"]["state"] == "CONFIRMED"
    assert sorted(e["state"] for e in _entries(state_dir, job)) == ["RELEASED", "RESERVED"]


# ---------------------------------------------------------------- 7
def _tree_hash(d):
    h = hashlib.sha256()
    for p in sorted(pathlib.Path(d).rglob("*")):
        h.update(str(p.relative_to(d)).encode())
        if p.is_file():
            h.update(p.read_bytes())
    return h.hexdigest()


def test_scenario_fetch_segments_resume_watch_readonly(tmp_path, state_dir, run_cli):
    """场景：取回分段、续传与 watch 只读"""
    from exprun.fetch import fetch_job
    job = "seg-001"
    _setup_confirmed_job(tmp_path, run_cli, job=job)
    _ok(run_cli, ["submit", "--job", job])
    before = _tree_hash(state_dir)
    w = _ok(run_cli, ["watch", "--job", job, "--max-seconds", "1", "--interval", "1"])
    assert _tree_hash(state_dir) == before
    assert _job(state_dir, job)["state"] == "RUNNING" and w["detail"]["waited_seconds"] <= 1
    big = bytes(i % 251 for i in range(3 * 1024 * 1024))
    _set_phase(state_dir, job, "DONE", outputs={"m.bin": big})
    st = _ok(run_cli, ["status", "--job", job])
    assert st["detail"]["state"] == "DONE" and st["action"] == "fetch"

    spans = []
    orig = StubPlatform.read_output
    now = [0.0]

    def tracked(self, rid, path, offset, length):
        data = orig(self, rid, path, offset, length)
        spans.append((offset, len(data)))
        now[0] += 100.0
        return data

    dest = tmp_path / "new" / "dest"
    with patch.object(StubPlatform, "read_output", tracked):
        r1 = fetch_job(state_dir, job, dest, budget_seconds=90.0, clock=lambda: now[0])
        assert r1["ok"] and r1["code"] == "PARTIAL" and r1["retryable"] and r1["action"] == "fetch"
        assert dest.is_dir()
        assert [p.name for p in dest.rglob("*") if p.is_file()] == ["m.bin.part"]
        fj = json.loads((state_dir / "jobs" / job / "fetch.json").read_text(encoding="utf-8"))
        assert fj["files"][0]["done_bytes"] == 1024 * 1024
        for _ in range(5):
            rc, r = run_cli(["fetch", "--job", job, "--dest", str(dest)])
            assert rc == 0
            if r["code"] == "OK":
                break
        assert r["code"] == "OK"
    cursor = 0
    for off, ln in spans:
        assert off == cursor
        cursor += ln
    assert cursor == len(big)
    assert hashlib.sha256((dest / "m.bin").read_bytes()).hexdigest() == hashlib.sha256(big).hexdigest()
    assert list(dest.rglob("*.part")) == []

    def boom(*a, **k):
        raise AssertionError("不应再调平台")

    with patch.object(StubPlatform, "read_output", boom), patch.object(StubPlatform, "list_outputs", boom):
        assert _ok(run_cli, ["fetch", "--job", job, "--dest", str(dest)])["code"] == "OK"
    other = tmp_path / "other"
    _fail(run_cli, ["fetch", "--job", job, "--dest", str(other)], "JOB_STATE_CONFLICT")
    assert not [p for p in other.rglob("*") if p.is_file()]
    assert _ok(run_cli, ["stop", "--job", job])["detail"]["fetched"] is True


# ---------------------------------------------------------------- 8
def test_scenario_rerun_after_stopped_new_approval(tmp_path, state_dir, run_cli):
    """场景：STOPPED 后新批准重跑并取回新产出"""
    job, j2 = "rerun-001", "rerun-002"
    _setup_confirmed_job(tmp_path, run_cli, job=job, self_stop=True)
    r1 = _ok(run_cli, ["submit", "--job", job])["detail"]["remote_id"]
    _set_phase(state_dir, job, "DONE", outputs={"a.txt": b"v1"})
    _ok(run_cli, ["status", "--job", job])
    dest = tmp_path / "dest"
    _ok(run_cli, ["fetch", "--job", job, "--dest", str(dest)])
    _ok(run_cli, ["stop", "--job", job])
    t2 = _trace(tmp_path, "t2.json", "2026-12-10T08:00:00Z")
    _ok(run_cli, ["confirm", "--job", job, "--trace", str(t2)])
    jr = _job(state_dir, job)
    assert jr["state"] == "CONFIRMED" and jr["fetched"] is False and jr["attempt"] == 1
    for k in ("platform", "remote_id", "self_stop", "self_stop_requested"):
        assert jr[k] is None, k
    assert not (state_dir / "jobs" / job / "fetch.json").exists()
    s = _ok(run_cli, ["submit", "--job", job])["detail"]
    assert s["remote_id"] != r1 and s["attempt"] == 2
    _set_phase(state_dir, job, "DONE", attempt=2, outputs={"a.txt": b"v2", "b.txt": b"b"})
    assert _ok(run_cli, ["status", "--job", job])["action"] == "fetch"
    assert _ok(run_cli, ["fetch", "--job", job, "--dest", str(dest)])["code"] == "OK"
    assert (dest / "a.txt").read_bytes() == b"v2" and (dest / "b.txt").exists()
    _ok(run_cli, ["stop", "--job", job])
    led = _ok(run_cli, ["ledger", "--job", job])["detail"]
    assert [e["state"] for e in led["entries"]] == ["SETTLED", "SETTLED"]
    ops = [c["op"] for c in _read_calls(state_dir) if c["job"] == job]
    assert ops.count("submit") == 2 and ops.count("stop") == 2

    _setup_confirmed_job(tmp_path, run_cli, job=j2)
    _ok(run_cli, ["stop", "--job", j2])
    n = len(_read_calls(state_dir))
    _fail(run_cli, ["fetch", "--job", j2, "--dest", str(tmp_path / "d2")], "JOB_STATE_CONFLICT")
    assert len(_read_calls(state_dir)) == n


# ---------------------------------------------------------------- 9
def test_scenario_static_deliverables():
    """场景：静态交付物核对"""
    p = subprocess.run([sys.executable, "-m", "pytest", "-q", "tests/test_cmd_table_fragment.py",
                        "tests/test_formats.py", "tests/test_workflow_static.py"],
                       cwd=ROOT, capture_output=True, text=True, timeout=300)
    assert p.returncode == 0, p.stdout[-2000:]
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for h in ("实现前核对", "与决议的差异", "决议第五节对照表"):
        assert f"## {h}" in readme, h


# ---------------------------------------------------------------- 10
def test_scenario_whole_suite_and_safety_boundary():
    """场景：整体测试与安全边界（整套 pytest 由外层运行，这里查边界，避免递归）"""
    import socket
    try:
        socket.socket()
        raise AssertionError("socket 应被禁用")
    except RuntimeError:
        pass
    refs = [BASE_TABLE, V3_WF]
    refs = [r for r in refs if r.exists()]
    before = {r: hashlib.sha256(r.read_bytes()).hexdigest() for r in refs}
    p = subprocess.run([sys.executable, "-m", "pytest", "-q", "tests/e2e",
                        "tests/test_cmd_table_fragment.py"],
                       cwd=ROOT, capture_output=True, text=True, timeout=300)
    assert p.returncode == 0, p.stdout[-2000:]
    after = {r: hashlib.sha256(r.read_bytes()).hexdigest() for r in refs}
    assert before == after
    bad = []
    for d in ("tests", "exprun", "devtools"):
        for f in (ROOT / d).rglob("*.py"):
            if f.name == "test_integration.py":
                continue
            for i, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
                if "/workspace/agent_mcp" in line and re.search(
                        r"write_|open\(.*['\"][wa]|shutil|unlink|rmtree|mkdir", line):
                    bad.append(f"{f}:{i}")
    assert bad == []
