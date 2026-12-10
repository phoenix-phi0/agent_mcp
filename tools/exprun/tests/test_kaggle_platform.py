"""Kaggle 真实适配器离线测试：用假的工具脚本代替 rig/probe/kaggle_tool.py，绝不调用真实 Kaggle。

假工具只模拟 kaggle_tool.py 的本地行为与输出格式：
- budget：打印「== kaggle quota（rc N）：」+ FAKE_KAGGLE_QUOTA 文本；
- submit [--timeout 秒] <文件...>：建 <任务号>/spec.json、打印 push 行（含 flags）和「已提交，任务号 kMMDD_HHMMSS」；
- wait <任务号> <分钟>：按 FAKE_KAGGLE_STATUS 写 progress.log「status <st>」，终态时建 output/out/ 并写 DONE。
每次调用记下 argv / 工作目录 / KAGGLE_ACC / KAGGLE_SLUG / KAGGLE_TIMEOUT。
"""

from __future__ import annotations

import json
import os
import pathlib
import sys
import tarfile
import textwrap
import time

import pytest

from exprun import config
from exprun.errors import ExprunError
from exprun.platforms import get_platform
from exprun.platforms.kaggle import KagglePlatform, parse_gpu_remaining_seconds

FAKE_TOOL = textwrap.dedent(
    r'''
    import json, os, sys, time
    OUT = os.environ["FAKE_KAGGLE_OUT"]
    LOG = os.environ["FAKE_KAGGLE_LOG"]
    MODE = os.environ.get("FAKE_KAGGLE_MODE", "")
    os.makedirs(OUT, exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps({
            "argv": sys.argv[1:],
            "cwd": os.getcwd(),
            "KAGGLE_ACC": os.environ.get("KAGGLE_ACC"),
            "KAGGLE_SLUG": os.environ.get("KAGGLE_SLUG"),
            "KAGGLE_TIMEOUT": os.environ.get("KAGGLE_TIMEOUT"),
        }) + "\n")
    a = sys.argv[1:]
    if a[:1] == ["budget"]:
        rc = os.environ.get("FAKE_KAGGLE_QUOTA_RC", "0")
        print("== kaggle quota（rc %s）：\n%s" % (rc, os.environ.get("FAKE_KAGGLE_QUOTA", "")))
        print("== 本工具没结束的任务： 无")
        sys.exit(0)
    if a[:1] == ["submit"]:
        if MODE == "slow":
            time.sleep(5)
        files = a[1:]
        flags = ["--accelerator", os.environ.get("KAGGLE_ACC", "NvidiaTeslaT4")]
        if files[:1] == ["--timeout"]:
            if MODE != "no_t":
                flags += ["-t", str(int(files[1]))]
            files = files[2:]
        n = len(os.listdir(OUT))
        jid = "k1211_%06d" % (100000 + n)
        d = os.path.join(OUT, jid)
        os.makedirs(d)
        if MODE == "slow_mid":
            # 模拟卡在 push：工具已建任务目录、还没写 spec.json；kaggle CLI 子进程 2 秒后才「推完」。
            import subprocess
            open(os.path.join(d, "progress.log"), "w").write("12-11 10:00:00 嵌入模式\n")
            subprocess.Popen([sys.executable, "-c", "import sys,time; time.sleep(2); open(sys.argv[1],'w').write('pushed')",
                              os.environ["FAKE_KAGGLE_PUSHED"]])
            time.sleep(5)
        json.dump({"jid": jid, "files": files, "slug": os.environ.get("KAGGLE_SLUG")}, open(os.path.join(d, "spec.json"), "w"))
        print("12-11 10:00:00 嵌入模式：2 个文件 100 字节")
        if MODE == "refuse":
            open(os.path.join(d, "DONE"), "w").write("push 失败：403 Forbidden")
            print("push 失败： 403 Forbidden"); sys.exit(1)
        print("12-11 10:00:01 push u/%s flags %s rc 0 Kernel version 1 successfully pushed" % (os.environ.get("KAGGLE_SLUG"), flags))
        print(f"已提交，任务号 {jid}，kernel u/x（私有，T4）。用 python kaggle_tool.py wait {jid} 9 等结果。")
        sys.exit(0)
    if a[:1] == ["wait"]:
        jid = a[1]
        d = os.path.join(OUT, jid)
        st = os.environ.get("FAKE_KAGGLE_STATUS", "running")
        open(os.path.join(d, "progress.log"), "a").write("12-11 10:05:00 status %s\n" % st)
        if st in ("complete", "error", "cancel_acknowledged"):
            od = os.path.join(d, "output", "out")
            os.makedirs(od, exist_ok=True)
            code = os.environ.get("FAKE_KAGGLE_EXIT", "0")
            open(os.path.join(od, "exit_code.txt"), "w").write(code + "\n")
            open(os.path.join(od, "metrics.json"), "w").write('{"acc": 0.9}')
            open(os.path.join(od, "run.log"), "w").write("EXPRUN_EXIT=%s\n" % code)
            msg = "kernel 状态 %s；脚本退出码 %s；取回 3 个文件" % (st, code)
            open(os.path.join(d, "DONE"), "w").write(msg)
            print("\n== 任务结束：", msg)
        else:
            print("\n还没跑完（%s），再调一次 python kaggle_tool.py wait %s 9" % (st, jid))
        sys.exit(0)
    print("unexpected", a); sys.exit(2)
    '''
)

QUOTA_OK = "GPU: 1.53h used / 30h total, 28.47h remaining, refreshes in 3 days\nTPU: 0h used / 20h total, 20h remaining"


@pytest.fixture
def fake_kaggle(tmp_path, monkeypatch):
    rig = tmp_path / "rig"
    probe = rig / "probe"
    probe.mkdir(parents=True)
    tool = probe / "kaggle_tool.py"
    tool.write_text(FAKE_TOOL, encoding="utf-8")
    out = rig / "kaggle_out"
    log = tmp_path / "fake_kaggle_calls.jsonl"
    monkeypatch.setattr(config, "KAGGLE_TOOL_DIR", probe)
    monkeypatch.setattr(config, "KAGGLE_TOOL_PATH", tool)
    monkeypatch.setattr(config, "KAGGLE_OUT_DIR", out)
    monkeypatch.setattr(config, "KAGGLE_PYTHON", sys.executable)
    monkeypatch.setenv("FAKE_KAGGLE_OUT", str(out))
    monkeypatch.setenv("FAKE_KAGGLE_LOG", str(log))
    monkeypatch.setenv("FAKE_KAGGLE_QUOTA", QUOTA_OK)
    for name in ("FAKE_KAGGLE_MODE", "FAKE_KAGGLE_STATUS", "FAKE_KAGGLE_EXIT", "FAKE_KAGGLE_QUOTA_RC", "KAGGLE_TIMEOUT"):
        monkeypatch.delenv(name, raising=False)
    spawned: list[tuple] = []
    monkeypatch.setattr(
        KagglePlatform, "_spawn_watcher", lambda self, jid, max_seconds, work: spawned.append((jid, max_seconds, work))
    )

    class Fake:
        pass

    f = Fake()
    f.probe, f.tool, f.out, f.log, f.spawned = probe, tool, out, log, spawned

    def calls():
        if not log.is_file():
            return []
        return [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines() if x.strip()]

    f.calls = calls
    return f


def _manifest(tmp_path: pathlib.Path) -> dict:
    root = tmp_path / "proj"
    (root / "pkg").mkdir(parents=True, exist_ok=True)
    (root / "train.py").write_text("print('hi')\n", encoding="utf-8")
    (root / "pkg" / "util.py").write_text("X = 1\n", encoding="utf-8")
    return {"root_realpath": str(root), "files": [{"path": "train.py"}, {"path": "pkg/util.py"}]}


def _job_spec(**res) -> dict:
    return {
        "job": "exp-kaggle",
        "platform": "kaggle",
        "entry": "train.py",
        "args": ["--seed", "0", "a b"],
        "runs": [{"arm": "a", "seed": 0, "eval_sets": []}],
        "max_hours": 1,
        "self_stop": True,
        "resources": res,
    }


def _submit(plat, tmp_path, spec=None, max_seconds=3600, attempt=1):
    return plat.submit("exp-kaggle", attempt, spec or _job_spec(), _manifest(tmp_path), True, max_seconds=max_seconds)


# ---------------------------------------------------------------------------
# capabilities / submit
# ---------------------------------------------------------------------------


def test_capabilities_self_stop(state_dir):
    assert KagglePlatform(state_dir).capabilities() == {"self_stop": True}


def test_get_platform_kaggle(state_dir):
    assert isinstance(get_platform("kaggle", state_dir), KagglePlatform)


def test_tool_path_constants_point_to_project_tool():
    assert str(config.KAGGLE_TOOL_PATH) == "/workspace/agent_mcp/workflow_demo/work/rig/probe/kaggle_tool.py"
    assert str(config.KAGGLE_TOOL_DIR) == "/workspace/agent_mcp/workflow_demo/work/rig/probe"
    assert str(config.KAGGLE_OUT_DIR) == "/workspace/agent_mcp/workflow_demo/work/rig/kaggle_out"


def test_submit_checks_quota_then_passes_timeout_gpu_slug(tmp_path, state_dir, fake_kaggle, monkeypatch):
    monkeypatch.setenv("KAGGLE_TIMEOUT", "99999")  # 外部残留的环境变量不得传下去
    plat = KagglePlatform(state_dir)
    res = _submit(plat, tmp_path)
    assert res == {"remote_id": "k1211_100000", "self_stop": True}

    budget, sub = fake_kaggle.calls()
    work = state_dir / "kaggle" / "exp-kaggle-1"
    assert budget["argv"] == ["budget"]
    assert sub["argv"] == ["submit", "--timeout", "3600", str(work / "exprun_run.sh"), str(work / "exprun_bundle.tar.gz")]
    assert sub["cwd"] == str(fake_kaggle.probe)
    assert sub["KAGGLE_ACC"] == "NvidiaTeslaT4"  # 不写 resources.gpu 按 T4
    assert sub["KAGGLE_SLUG"] == KagglePlatform.slug_for("exp-kaggle", 1)
    assert sub["KAGGLE_TIMEOUT"] is None

    script = (work / "exprun_run.sh").read_text(encoding="utf-8")
    assert script.splitlines()[0] == "#!/bin/bash"
    assert "tar -xzf ../exprun_bundle.tar.gz" in script
    assert "python3 train.py --seed 0 'a b'" in script
    assert 'EXPRUN_OUT_DIR="$OUT"' in script and "exit $rc" in script
    with tarfile.open(work / "exprun_bundle.tar.gz") as tar:
        assert sorted(tar.getnames()) == ["exprun_job_spec.json", "pkg/util.py", "train.py"]

    marker = json.loads((work / "submit.json").read_text(encoding="utf-8"))
    assert marker["state"] == "submitted" and marker["timeout_applied"] is True
    assert marker["gpu_quota_remaining_seconds"] == int(28.47 * 3600)
    # 提交成功后起后台 watcher；分钟数 = ceil((max_seconds + 3600) / 60)
    assert fake_kaggle.spawned == [("k1211_100000", 3600, work)]
    assert KagglePlatform.watch_minutes(3600) == 120

    # 幂等：同 (job, attempt) 再调不再调工具
    assert _submit(plat, tmp_path) == res
    assert len(fake_kaggle.calls()) == 2
    assert plat.find("exp-kaggle", 1) == "k1211_100000"
    assert plat.find("exp-kaggle", 2) is None


def test_slug_is_per_attempt_and_tool_safe():
    s1 = KagglePlatform.slug_for("Exp_R1/Seed 0-very-long-job-name", 1)
    s2 = KagglePlatform.slug_for("Exp_R1/Seed 0-very-long-job-name", 2)
    assert s1 != s2 and len(s1) <= 40
    assert all(c.isdigit() or c.islower() or c == "-" for c in s1)
    assert KagglePlatform.slug_for("a", 1) != KagglePlatform.slug_for("A", 1)  # 哈希区分大小写不同的 job


@pytest.mark.parametrize(
    ("gpu", "acc"), [("T4", "NvidiaTeslaT4"), ("P100", "NvidiaTeslaP100"), ("NvidiaTeslaP100", "NvidiaTeslaP100")]
)
def test_submit_gpu_from_resources(tmp_path, state_dir, fake_kaggle, gpu, acc):
    _submit(KagglePlatform(state_dir), tmp_path, spec=_job_spec(gpu=gpu))
    assert fake_kaggle.calls()[-1]["KAGGLE_ACC"] == acc


@pytest.mark.parametrize("gpu", ["TPU", "TpuV38", "A100", "L4"])
def test_submit_unsupported_gpu_rejected_before_tool(tmp_path, state_dir, fake_kaggle, gpu):
    with pytest.raises(ExprunError) as ei:
        _submit(KagglePlatform(state_dir), tmp_path, spec=_job_spec(gpu=gpu))
    assert ei.value.code == "PLATFORM_UNSUPPORTED"
    assert ei.value.detail["reason"] == "unknown_gpu"
    assert fake_kaggle.calls() == []


def test_submit_invalid_gpu_and_max_seconds(tmp_path, state_dir, fake_kaggle):
    plat = KagglePlatform(state_dir)
    with pytest.raises(ExprunError) as ei:
        _submit(plat, tmp_path, spec=_job_spec(gpu=""))
    assert ei.value.code == "SPEC_INVALID"
    for bad in (None, 0, -5, True, 3600.0):
        with pytest.raises(ExprunError) as ei2:
            _submit(plat, tmp_path, max_seconds=bad)
        assert ei2.value.code == "INPUT_INVALID"
    assert fake_kaggle.calls() == []


def test_submit_over_session_limit_unsupported(tmp_path, state_dir, fake_kaggle):
    plat = KagglePlatform(state_dir)
    with pytest.raises(ExprunError) as ei:
        _submit(plat, tmp_path, max_seconds=12 * 3600 + 1)
    assert ei.value.code == "PLATFORM_UNSUPPORTED"
    assert ei.value.detail["reason"] == "max_seconds_exceeds_session_limit"
    assert fake_kaggle.calls() == []
    # 恰好 12 小时可以（配额 28.47h 够）
    assert _submit(plat, tmp_path, max_seconds=12 * 3600)["remote_id"] == "k1211_100000"


def test_submit_timeout_not_applied_reports_no_self_stop(tmp_path, state_dir, fake_kaggle, monkeypatch):
    monkeypatch.setenv("FAKE_KAGGLE_MODE", "no_t")
    plat = KagglePlatform(state_dir)
    res = _submit(plat, tmp_path)
    assert res == {"remote_id": "k1211_100000", "self_stop": False}
    assert _submit(plat, tmp_path) == res  # 幂等返回同样如实的值


def test_submit_bundle_too_large_unsupported(tmp_path, state_dir, fake_kaggle, monkeypatch):
    monkeypatch.setattr(config, "KAGGLE_EMBED_MAX_BYTES", 100)
    with pytest.raises(ExprunError) as ei:
        _submit(KagglePlatform(state_dir), tmp_path)
    assert ei.value.code == "PLATFORM_UNSUPPORTED"
    assert ei.value.detail["reason"] == "bundle_too_large"
    assert fake_kaggle.calls() == []


# ---------------------------------------------------------------------------
# 剩余 GPU 配额核对
# ---------------------------------------------------------------------------


def test_quota_insufficient_refuses_without_submit(tmp_path, state_dir, fake_kaggle, monkeypatch):
    monkeypatch.setenv("FAKE_KAGGLE_QUOTA", "GPU: 29h used / 30h total, 1.5h remaining")
    plat = KagglePlatform(state_dir)
    with pytest.raises(ExprunError) as ei:
        _submit(plat, tmp_path, max_seconds=2 * 3600)
    assert ei.value.code == "PLATFORM_UNSUPPORTED"
    assert ei.value.detail["reason"] == "gpu_quota_insufficient"
    assert ei.value.detail["gpu_quota_remaining_seconds"] == 5400
    assert [c["argv"][0] for c in fake_kaggle.calls()] == ["budget"]
    assert not (state_dir / "kaggle" / "exp-kaggle-1" / "submit.json").exists()
    assert plat.find("exp-kaggle", 1) is None
    # 边界：剩余恰好等于 max_seconds 可以提交
    assert _submit(plat, tmp_path, max_seconds=5400)["remote_id"] == "k1211_100000"


def test_quota_unparsed_refuses(tmp_path, state_dir, fake_kaggle, monkeypatch):
    monkeypatch.setenv("FAKE_KAGGLE_QUOTA", "something we do not understand")
    with pytest.raises(ExprunError) as ei:
        _submit(KagglePlatform(state_dir), tmp_path)
    assert ei.value.code == "PLATFORM_UNSUPPORTED"
    assert ei.value.detail["reason"] == "gpu_quota_unparsed"
    assert "do not understand" in ei.value.detail["output"]
    assert [c["argv"][0] for c in fake_kaggle.calls()] == ["budget"]


def test_quota_query_failed_is_platform_error(tmp_path, state_dir, fake_kaggle, monkeypatch):
    monkeypatch.setenv("FAKE_KAGGLE_QUOTA_RC", "1")
    monkeypatch.setenv("FAKE_KAGGLE_QUOTA", "401 Unauthorized")
    with pytest.raises(ExprunError) as ei:
        _submit(KagglePlatform(state_dir), tmp_path)
    assert ei.value.code == "PLATFORM_ERROR"
    assert ei.value.detail["reason"] == "quota_query_failed"
    assert [c["argv"][0] for c in fake_kaggle.calls()] == ["budget"]


@pytest.mark.parametrize(
    ("text", "seconds"),
    [
        (QUOTA_OK, 28.47 * 3600),
        ("GPU used 1.53h remaining 28.47h", 28.47 * 3600),
        ("GPU remaining: 90 minutes", 5400),
        ("GPU 剩余 2 小时", 7200),
        ("Type  Used  Remaining  Limit\nGPU   1.53  28.47  30\nTPU   0  20  20", 28.47 * 3600),
        ("| Type | Used | Remaining |\n| GPU | 1.5h | 3h |", 3 * 3600),
        ("TPU: 20h remaining", None),
        ("", None),
    ],
)
def test_parse_gpu_remaining_seconds(text, seconds):
    got = parse_gpu_remaining_seconds(text)
    if seconds is None:
        assert got is None
    else:
        assert got == pytest.approx(seconds)


# ---------------------------------------------------------------------------
# 工具拒绝 / 超时 / find
# ---------------------------------------------------------------------------


def test_submit_tool_refused_is_platform_error_and_find_none(tmp_path, state_dir, fake_kaggle, monkeypatch):
    monkeypatch.setenv("FAKE_KAGGLE_MODE", "refuse")
    plat = KagglePlatform(state_dir)
    with pytest.raises(ExprunError) as ei:
        _submit(plat, tmp_path)
    assert ei.value.code == "PLATFORM_ERROR"
    assert ei.value.detail["reason"] == "tool_refused"
    assert "push 失败" in ei.value.detail["output"]
    assert plat.find("exp-kaggle", 1) is None
    assert fake_kaggle.spawned == []


def test_submit_tool_timeout_keeps_pending_and_find_recovers(tmp_path, state_dir, fake_kaggle, monkeypatch):
    monkeypatch.setenv("FAKE_KAGGLE_MODE", "slow")
    monkeypatch.setattr(config, "KAGGLE_TOOL_SUBMIT_TIMEOUT_SECONDS", 1)
    plat = KagglePlatform(state_dir)
    with pytest.raises(ExprunError) as ei:
        _submit(plat, tmp_path)
    assert ei.value.code == "PLATFORM_ERROR"
    assert ei.value.detail["reason"] == "tool_timeout"
    marker = json.loads((state_dir / "kaggle" / "exp-kaggle-1" / "submit.json").read_text(encoding="utf-8"))
    assert marker["state"] == "pending"
    # 假工具被杀在建目录之前：没有远端
    assert plat.find("exp-kaggle", 1) is None


def test_submit_timeout_mid_push_kills_cli_and_find_refuses_to_guess(tmp_path, state_dir, fake_kaggle, monkeypatch):
    """push 被超时打断：杀整个进程组（CLI 子进程不再推），find 不把它当成「没提交」。"""
    pushed = tmp_path / "pushed.flag"
    monkeypatch.setenv("FAKE_KAGGLE_MODE", "slow_mid")
    monkeypatch.setenv("FAKE_KAGGLE_PUSHED", str(pushed))
    monkeypatch.setattr(config, "KAGGLE_TOOL_SUBMIT_TIMEOUT_SECONDS", 1)
    plat = KagglePlatform(state_dir)
    with pytest.raises(ExprunError) as ei:
        _submit(plat, tmp_path)
    assert ei.value.detail["reason"] == "tool_timeout"
    time.sleep(2.5)
    assert not pushed.exists()  # 孙进程随进程组被杀
    with pytest.raises(ExprunError) as ei2:
        plat.find("exp-kaggle", 1)
    assert ei2.value.code == "PLATFORM_UNSUPPORTED"
    assert ei2.value.detail["reason"] == "submit_outcome_unknown"
    assert ei2.value.detail["candidates"] == ["k1211_100000"]
    assert ei2.value.detail["slug"] == KagglePlatform.slug_for("exp-kaggle", 1)
    assert fake_kaggle.spawned == []


def test_find_ignores_old_dirs_without_spec(tmp_path, state_dir, fake_kaggle, monkeypatch):
    """提交之前就有的、没有 spec.json 的任务目录（别的旧任务）不影响 find。"""
    old = fake_kaggle.out / "k1201_000000"
    old.mkdir(parents=True)
    t = time.time() - 3600
    os.utime(old, (t, t))
    monkeypatch.setenv("FAKE_KAGGLE_MODE", "slow")
    monkeypatch.setattr(config, "KAGGLE_TOOL_SUBMIT_TIMEOUT_SECONDS", 1)
    plat = KagglePlatform(state_dir)
    with pytest.raises(ExprunError):
        _submit(plat, tmp_path)
    assert plat.find("exp-kaggle", 1) is None


def test_find_pending_matches_spec_files_and_skips_failed_push(tmp_path, state_dir, fake_kaggle):
    plat = KagglePlatform(state_dir)
    _submit(plat, tmp_path)
    marker_path = state_dir / "kaggle" / "exp-kaggle-1" / "submit.json"
    marker = json.loads(marker_path.read_text(encoding="utf-8"))
    marker["state"] = "pending"
    marker.pop("jid")
    marker_path.write_text(json.dumps(marker), encoding="utf-8")
    assert plat.find("exp-kaggle", 1) == "k1211_100000"

    (fake_kaggle.out / "k1211_100000" / "DONE").write_text("push 失败：500", encoding="utf-8")
    assert plat.find("exp-kaggle", 1) is None

    (fake_kaggle.out / "k1211_100000" / "DONE").write_text("kernel 状态 complete；脚本退出码 0；取回 1 个文件", encoding="utf-8")
    dup = fake_kaggle.out / "k1211_200000"
    dup.mkdir()
    (dup / "spec.json").write_text(json.dumps({"files": marker["files"]}), encoding="utf-8")
    with pytest.raises(ExprunError) as ei:
        plat.find("exp-kaggle", 1)
    assert ei.value.code == "PLATFORM_ERROR" and ei.value.detail["reason"] == "ambiguous"


# ---------------------------------------------------------------------------
# poll / outputs / stop
# ---------------------------------------------------------------------------


def _job_dir(fake_kaggle, jid="k1211_130000", fresh=True) -> pathlib.Path:
    d = fake_kaggle.out / jid
    d.mkdir(parents=True)
    (d / "spec.json").write_text('{"files": []}', encoding="utf-8")
    log = d / "progress.log"
    log.write_text("12-11 10:00:00 status queued\n12-11 10:00:30 status running\n", encoding="utf-8")
    if not fresh:
        old = time.time() - config.KAGGLE_WATCH_STALE_SECONDS - 60
        os.utime(log, (old, old))
    return d


def _write_done(d: pathlib.Path, st: str, code: str, exit_file: str | None = None) -> None:
    if exit_file is not None:
        (d / "output" / "out").mkdir(parents=True, exist_ok=True)
        (d / "output" / "out" / "exit_code.txt").write_text(exit_file, encoding="utf-8")
    (d / "DONE").write_text(f"kernel 状态 {st}；脚本退出码 {code}；取回 2 个文件", encoding="utf-8")


@pytest.mark.parametrize(
    ("st", "code", "exit_file", "phase"),
    [
        ("complete", "0", "0\n", "DONE"),
        ("complete", "0", None, "DONE"),
        ("complete", "3", "3\n", "FAILED"),
        ("complete", "0", "2\n", "FAILED"),  # 以取回的 exit_code.txt 为准
        ("complete", "?", None, "FAILED"),  # 退出码未知
        ("error", "0", "0\n", "FAILED"),
        ("cancel_acknowledged", "?", None, "FAILED"),
    ],
)
def test_poll_maps_done(state_dir, fake_kaggle, st, code, exit_file, phase):
    d = _job_dir(fake_kaggle)
    _write_done(d, st, code, exit_file)
    res = KagglePlatform(state_dir).poll("k1211_130000")
    assert res["phase"] == phase
    assert res["instance_alive"] is False
    assert res["cost_cny"] is None
    assert fake_kaggle.calls() == []


def test_poll_push_failed_done_is_failed(state_dir, fake_kaggle):
    d = _job_dir(fake_kaggle)
    (d / "DONE").write_text("push 失败：403", encoding="utf-8")
    res = KagglePlatform(state_dir).poll("k1211_130000")
    assert res["phase"] == "FAILED" and "push 失败" in res["message"]


def test_poll_running_reads_watcher_log_without_tool_call(state_dir, fake_kaggle):
    _job_dir(fake_kaggle)
    res = KagglePlatform(state_dir).poll("k1211_130000")
    assert res == {"phase": "RUNNING", "instance_alive": True, "cost_cny": None, "message": "kernel running"}
    assert fake_kaggle.calls() == []


@pytest.mark.parametrize("st", ["queued", "running"])
def test_poll_stale_watcher_refreshes_once_still_running(state_dir, fake_kaggle, monkeypatch, st):
    _job_dir(fake_kaggle, fresh=False)
    monkeypatch.setenv("FAKE_KAGGLE_STATUS", st)
    res = KagglePlatform(state_dir).poll("k1211_130000")
    assert res["phase"] == "RUNNING" and res["instance_alive"] is True and res["message"] == f"kernel {st}"
    (call,) = fake_kaggle.calls()
    assert call["argv"] == ["wait", "k1211_130000", "0"]
    assert call["cwd"] == str(fake_kaggle.probe)


@pytest.mark.parametrize(("exit_code", "phase"), [("0", "DONE"), ("1", "FAILED")])
def test_poll_stale_watcher_refresh_fetches_terminal(state_dir, fake_kaggle, monkeypatch, exit_code, phase):
    _job_dir(fake_kaggle, fresh=False)
    monkeypatch.setenv("FAKE_KAGGLE_STATUS", "complete")
    monkeypatch.setenv("FAKE_KAGGLE_EXIT", exit_code)
    plat = KagglePlatform(state_dir)
    res = plat.poll("k1211_130000")
    assert res["phase"] == phase and res["instance_alive"] is False
    assert [i["path"] for i in plat.list_outputs("k1211_130000")] == ["exit_code.txt", "metrics.json", "run.log"]


def test_poll_stale_watcher_unknown_status_is_platform_error(state_dir, fake_kaggle, monkeypatch):
    _job_dir(fake_kaggle, fresh=False)
    monkeypatch.setenv("FAKE_KAGGLE_STATUS", "401 - unauthorized")
    with pytest.raises(ExprunError) as ei:
        KagglePlatform(state_dir).poll("k1211_130000")
    assert ei.value.code == "PLATFORM_ERROR"
    assert ei.value.detail["reason"] == "status_unknown"


def test_poll_unknown_or_bad_remote_id(state_dir, fake_kaggle):
    plat = KagglePlatform(state_dir)
    for rid in ("k1211_999999", "../etc", "", "j1210_120000"):
        with pytest.raises(ExprunError) as ei:
            plat.poll(rid)
        assert ei.value.code == "PLATFORM_ERROR"
    assert fake_kaggle.calls() == []


def test_outputs_list_and_read(state_dir, fake_kaggle, tmp_path):
    d = _job_dir(fake_kaggle)
    out = d / "output" / "out"
    (out / "sub").mkdir(parents=True)
    (out / "metrics.json").write_bytes(b'{"acc": 0.9}')
    (out / "sub" / "curve.csv").write_bytes(b"a,b\n")
    (d / "output" / "kernel.log").write_text("[]", encoding="utf-8")  # out/ 之外的不列
    secret = tmp_path / "secret.txt"
    secret.write_text("x", encoding="utf-8")
    (out / "link.txt").symlink_to(secret)
    (out / "linkdir").symlink_to(tmp_path, target_is_directory=True)
    plat = KagglePlatform(state_dir)

    # 没有 DONE（还在跑或取回中）：不列、不读
    assert plat.list_outputs("k1211_130000") == []
    with pytest.raises(ExprunError):
        plat.read_output("k1211_130000", "metrics.json", 0, 10)

    _write_done(d, "complete", "0", "0\n")
    items = plat.list_outputs("k1211_130000")
    assert [i["path"] for i in items] == ["exit_code.txt", "metrics.json", "sub/curve.csv"]
    assert items[1]["size"] == 12 and len(items[1]["sha256"]) == 64
    assert plat.read_output("k1211_130000", "metrics.json", 2, 3) == b"acc"
    assert plat.read_output("k1211_130000", "sub/curve.csv", 0, 100) == b"a,b\n"
    assert plat.read_output("k1211_130000", "metrics.json", 0, 0) == b""
    for bad in ("../kernel.log", "/etc/passwd", "link.txt", "linkdir/secret.txt", "sub/../metrics.json", "a\\b", "", "nope", "sub"):
        with pytest.raises(ExprunError) as ei:
            plat.read_output("k1211_130000", bad, 0, 10)
        assert ei.value.code == "PLATFORM_ERROR", bad
    with pytest.raises(ExprunError):
        plat.read_output("k1211_130000", "metrics.json", -1, 10)


def test_stop_unsupported_while_running_ok_after_done(state_dir, fake_kaggle):
    d = _job_dir(fake_kaggle)
    plat = KagglePlatform(state_dir)
    with pytest.raises(ExprunError) as ei:
        plat.stop("k1211_130000")
    assert ei.value.code == "PLATFORM_UNSUPPORTED"
    assert ei.value.detail["reason"] == "tool_has_no_stop"
    _write_done(d, "complete", "0", "0\n")
    assert plat.stop("k1211_130000") == {"stopped": True, "cost_cny": None}
    assert plat.stop("k1211_130000") == {"stopped": True, "cost_cny": None}
    assert fake_kaggle.calls() == []


def test_spawn_watcher_runs_tool_wait_in_background(tmp_path, state_dir, fake_kaggle, monkeypatch):
    """真起一次后台 watcher（假工具），确认参数与工作目录。"""
    monkeypatch.undo()  # 撤掉 fixture 对 _spawn_watcher 的替换前，先保留路径常量
    monkeypatch.setattr(config, "KAGGLE_TOOL_DIR", fake_kaggle.probe)
    monkeypatch.setattr(config, "KAGGLE_TOOL_PATH", fake_kaggle.tool)
    monkeypatch.setattr(config, "KAGGLE_OUT_DIR", fake_kaggle.out)
    monkeypatch.setattr(config, "KAGGLE_PYTHON", sys.executable)
    monkeypatch.setenv("FAKE_KAGGLE_OUT", str(fake_kaggle.out))
    monkeypatch.setenv("FAKE_KAGGLE_LOG", str(fake_kaggle.log))
    monkeypatch.setenv("FAKE_KAGGLE_STATUS", "running")
    _job_dir(fake_kaggle)
    work = tmp_path / "w"
    work.mkdir()
    KagglePlatform(state_dir)._spawn_watcher("k1211_130000", 600, work)
    deadline = time.time() + 10
    while time.time() < deadline and not fake_kaggle.calls():
        time.sleep(0.05)
    (call,) = fake_kaggle.calls()
    assert call["argv"] == ["wait", "k1211_130000", str(KagglePlatform.watch_minutes(600))]
    assert call["cwd"] == str(fake_kaggle.probe)
    deadline = time.time() + 10
    while time.time() < deadline and "还没跑完" not in (work / "watch.log").read_text(encoding="utf-8", errors="replace"):
        time.sleep(0.05)
    assert "还没跑完" in (work / "watch.log").read_text(encoding="utf-8", errors="replace")


def test_source_reads_no_credentials():
    src = (pathlib.Path(__file__).resolve().parent.parent / "exprun" / "platforms" / "kaggle.py").read_text(encoding="utf-8")
    assert "kaggle.json" not in src and "KAGGLE_KEY" not in src
