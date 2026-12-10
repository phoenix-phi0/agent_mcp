"""Colab 真实适配器离线测试：用假的工具脚本代替 rig/rt/colab_tool_long.py，绝不调用真实 Colab。

假工具只模拟 colab_tool.py 的本地行为：submit 在任务目录建 <任务号>/spec.json、打印任务号并记下收到的
argv / 环境变量 / 工作目录；没跑完的任务存在时拒绝（退出码 1）。
"""

from __future__ import annotations

import json
import pathlib
import sys
import tarfile
import textwrap

import pytest

from exprun import config, cost
from exprun.errors import ExprunError
from exprun.platforms import get_platform
from exprun.platforms.colab import ColabPlatform
from tests.test_submit_retry import _setup_confirmed_job

FAKE_TOOL = textwrap.dedent(
    r'''
    import json, os, sys, time
    OUT = os.environ["FAKE_COLAB_OUT"]
    LOG = os.environ["FAKE_COLAB_LOG"]
    os.makedirs(OUT, exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps({
            "argv": sys.argv[1:],
            "cwd": os.getcwd(),
            "COLAB_MAX_HOURS": os.environ.get("COLAB_MAX_HOURS"),
            "COLAB_GPU": os.environ.get("COLAB_GPU"),
            "STU_MAX_JOBS": os.environ.get("STU_MAX_JOBS"),
        }) + "\n")
    if os.environ.get("FAKE_COLAB_MODE") == "refuse":
        print("还有任务没跑完： ['j0101_000000'] ，先 wait 它"); sys.exit(1)
    if sys.argv[1:2] == ["submit"]:
        running = [d for d in os.listdir(OUT) if d.startswith("j") and not os.path.exists(os.path.join(OUT, d, "DONE"))]
        if running:
            print("还有任务没跑完：", running, "，先 wait 它"); sys.exit(1)
        n = len(os.listdir(OUT))
        jid = "j1210_%06d" % (120000 + n)
        os.makedirs(os.path.join(OUT, jid))
        json.dump({"files": sys.argv[2:]}, open(os.path.join(OUT, jid, "spec.json"), "w"))
        print(f"已提交，任务号 {jid}。申请 L4 可能要排队（几分钟到一小时）。")
        sys.exit(0)
    print("unexpected", sys.argv[1:]); sys.exit(2)
    '''
)


@pytest.fixture
def fake_colab(tmp_path, monkeypatch):
    rig = tmp_path / "rig"
    (rig / "rt").mkdir(parents=True)
    tool = rig / "rt" / "colab_tool_long.py"
    tool.write_text(FAKE_TOOL, encoding="utf-8")
    out = rig / "colab_out"
    log = tmp_path / "fake_tool_calls.jsonl"
    monkeypatch.setattr(config, "COLAB_RIG_DIR", rig)
    monkeypatch.setattr(config, "COLAB_TOOL_PATH", tool)
    monkeypatch.setattr(config, "COLAB_OUT_DIR", out)
    monkeypatch.setattr(config, "COLAB_PYTHON", sys.executable)
    monkeypatch.setenv("FAKE_COLAB_OUT", str(out))
    monkeypatch.setenv("FAKE_COLAB_LOG", str(log))
    monkeypatch.delenv("FAKE_COLAB_MODE", raising=False)

    class Fake:
        pass

    f = Fake()
    f.rig, f.tool, f.out, f.log = rig, tool, out, log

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
    return {
        "root_realpath": str(root),
        "files": [{"path": "train.py"}, {"path": "pkg/util.py"}],
    }


def _job_spec(**res) -> dict:
    return {
        "job": "exp-colab",
        "platform": "colab",
        "entry": "train.py",
        "args": ["--seed", "0", "a b"],
        "runs": [{"arm": "a", "seed": 0, "eval_sets": []}],
        "max_hours": 9,
        "self_stop": True,
        "resources": res or {"gpu": "L4"},
    }


# ---------------------------------------------------------------------------
# submit
# ---------------------------------------------------------------------------


def test_capabilities_self_stop(state_dir):
    assert ColabPlatform(state_dir).capabilities() == {"self_stop": True}


def test_max_hours_conversion():
    # L4 默认 10 元上限 → max_seconds = floor(10/2.24*3600) = 16071 → 扣 300 秒开销 → 4.3808 小时
    assert ColabPlatform.max_hours_for(16071) == "4.3808"
    # 向下取（不四舍五入），保证不超过 max_seconds：(32400-300)/3600 = 8.91666… → 8.9166
    assert ColabPlatform.max_hours_for(9 * 3600) == "8.9166"
    with pytest.raises(ExprunError) as ei:
        ColabPlatform.max_hours_for(300)
    assert ei.value.code == "PLATFORM_UNSUPPORTED"


def test_submit_passes_tool_args_and_env(tmp_path, state_dir, fake_colab):
    plat = ColabPlatform(state_dir)
    res = plat.submit("exp-colab", 1, _job_spec(), _manifest(tmp_path), True, max_seconds=16071)
    assert res == {"remote_id": "j1210_120000", "self_stop": True}

    (call,) = fake_colab.calls()
    work = state_dir / "colab" / "exp-colab-1"
    assert call["argv"] == ["submit", str(work / "exprun_run.sh"), str(work / "exprun_bundle.tar.gz")]
    assert call["cwd"] == str(fake_colab.rig)
    assert call["COLAB_MAX_HOURS"] == "4.3808"
    assert call["COLAB_GPU"] == "L4"
    assert call["STU_MAX_JOBS"] == str(config.COLAB_STU_MAX_JOBS)

    script = (work / "exprun_run.sh").read_text(encoding="utf-8")
    assert "tar -xzf /content/exprun_bundle.tar.gz" in script
    assert "python3 train.py --seed 0 'a b'" in script
    assert "RUN_DONE" in script and "/content/run.log" in script
    with tarfile.open(work / "exprun_bundle.tar.gz") as tar:
        assert sorted(tar.getnames()) == ["exprun_job_spec.json", "pkg/util.py", "train.py"]

    # 幂等：同 (job, attempt) 再调不再调工具
    again = plat.submit("exp-colab", 1, _job_spec(), _manifest(tmp_path), True, max_seconds=16071)
    assert again == res
    assert len(fake_colab.calls()) == 1
    assert plat.find("exp-colab", 1) == "j1210_120000"
    assert plat.find("exp-colab", 2) is None


def test_submit_gpu_from_job_spec(tmp_path, state_dir, fake_colab):
    plat = ColabPlatform(state_dir)
    spec = _job_spec(gpu="A100", price_cny_per_hour=9)
    plat.submit("exp-colab", 1, spec, _manifest(tmp_path), False, max_seconds=3600)
    assert fake_colab.calls()[0]["COLAB_GPU"] == "A100"
    assert fake_colab.calls()[0]["COLAB_MAX_HOURS"] == "0.9166"


def test_submit_requires_max_seconds_and_gpu(tmp_path, state_dir, fake_colab):
    plat = ColabPlatform(state_dir)
    with pytest.raises(ExprunError) as ei:
        plat.submit("exp-colab", 1, _job_spec(), _manifest(tmp_path), False)
    assert ei.value.code == "INPUT_INVALID"
    spec = _job_spec()
    spec["resources"] = {}
    with pytest.raises(ExprunError) as ei2:
        plat.submit("exp-colab", 1, spec, _manifest(tmp_path), False, max_seconds=3600)
    assert ei2.value.code == "SPEC_INVALID"
    assert fake_colab.calls() == []


def test_submit_tool_refused_is_platform_error_and_find_none(tmp_path, state_dir, fake_colab, monkeypatch):
    monkeypatch.setenv("FAKE_COLAB_MODE", "refuse")
    plat = ColabPlatform(state_dir)
    with pytest.raises(ExprunError) as ei:
        plat.submit("exp-colab", 1, _job_spec(), _manifest(tmp_path), False, max_seconds=3600)
    assert ei.value.code == "PLATFORM_ERROR"
    assert ei.value.detail["reason"] == "tool_refused"
    assert "还有任务没跑完" in ei.value.detail["output"]
    assert plat.find("exp-colab", 1) is None


def test_find_recovers_pending_submit_by_spec_files(tmp_path, state_dir, fake_colab):
    plat = ColabPlatform(state_dir)
    plat.submit("exp-colab", 1, _job_spec(), _manifest(tmp_path), False, max_seconds=3600)
    marker_path = state_dir / "colab" / "exp-colab-1" / "submit.json"
    marker = json.loads(marker_path.read_text(encoding="utf-8"))
    # 模拟：调完工具还没记下任务号就中断
    marker["state"] = "pending"
    marker.pop("jid")
    marker_path.write_text(json.dumps(marker), encoding="utf-8")
    assert plat.find("exp-colab", 1) == "j1210_120000"


def test_tool_path_constant_points_to_project_tool():
    assert str(config.COLAB_TOOL_PATH) == "/workspace/agent_mcp/workflow_demo/work/rig/rt/colab_tool_long.py"
    assert str(config.COLAB_OUT_DIR) == "/workspace/agent_mcp/workflow_demo/work/rig/colab_out"


# ---------------------------------------------------------------------------
# poll / outputs / stop
# ---------------------------------------------------------------------------


def _job_dir(fake_colab, jid="j1210_130000") -> pathlib.Path:
    d = fake_colab.out / jid
    d.mkdir(parents=True)
    (d / "spec.json").write_text('{"files": []}', encoding="utf-8")
    (d / "progress.log").write_text("10:00:00 poll ...\n", encoding="utf-8")
    return d


@pytest.mark.parametrize(
    ("done", "files", "phase"),
    [
        (None, {}, "RUNNING"),
        ("跑完", {"out_exprun_exit_code": "0\n"}, "DONE"),
        ("跑完", {"out_exprun_exit_code": "3\n"}, "FAILED"),
        ("跑完", {"run.log": "...\nEXPRUN_EXIT=0\nRUN_DONE\n"}, "DONE"),
        ("跑完", {"run.log": "训练中（到 COLAB_MAX_HOURS 被截断）\n"}, "FAILED"),
        ("开不了 L4（排了约一小时）", {}, "FAILED"),
        ("启动失败", {}, "FAILED"),
    ],
)
def test_poll_maps_tool_status(state_dir, fake_colab, done, files, phase):
    d = _job_dir(fake_colab)
    for name, text in files.items():
        (d / name).write_text(text, encoding="utf-8")
    if done is not None:
        (d / "DONE").write_text(done, encoding="utf-8")
    res = ColabPlatform(state_dir).poll("j1210_130000")
    assert res["phase"] == phase
    assert res["instance_alive"] is (done is None)
    assert res["cost_cny"] is None


def test_poll_unknown_or_bad_remote_id(state_dir, fake_colab):
    plat = ColabPlatform(state_dir)
    for rid in ("j1210_999999", "../etc", ""):
        with pytest.raises(ExprunError) as ei:
            plat.poll(rid)
        assert ei.value.code == "PLATFORM_ERROR"


def test_outputs_list_and_read(state_dir, fake_colab):
    d = _job_dir(fake_colab)
    (d / "out_metrics.json").write_bytes(b'{"acc": 0.9}')
    (d / "out_exprun_exit_code").write_bytes(b"0\n")
    (d / "run.log").write_text("log\n", encoding="utf-8")
    (d / "DONE").write_text("跑完", encoding="utf-8")
    plat = ColabPlatform(state_dir)
    items = plat.list_outputs("j1210_130000")
    assert [i["path"] for i in items] == ["exprun_exit_code", "metrics.json"]
    assert items[1]["size"] == 12 and len(items[1]["sha256"]) == 64
    assert plat.read_output("j1210_130000", "metrics.json", 2, 3) == b"acc"
    assert plat.read_output("j1210_130000", "metrics.json", 0, 0) == b""
    for bad in ("../x", "run.log", "a/b", ""):
        with pytest.raises(ExprunError) as ei:
            plat.read_output("j1210_130000", bad, 0, 10)
        assert ei.value.code == "PLATFORM_ERROR"


def test_stop_unsupported_while_running_ok_after_done(state_dir, fake_colab):
    d = _job_dir(fake_colab)
    plat = ColabPlatform(state_dir)
    with pytest.raises(ExprunError) as ei:
        plat.stop("j1210_130000")
    assert ei.value.code == "PLATFORM_UNSUPPORTED"
    assert ei.value.detail["reason"] == "tool_has_no_stop"
    (d / "DONE").write_text("跑完", encoding="utf-8")
    assert plat.stop("j1210_130000") == {"stopped": True, "cost_cny": None}
    assert plat.stop("j1210_130000") == {"stopped": True, "cost_cny": None}


# ---------------------------------------------------------------------------
# 走 exprun 全流程（假工具）：L4 表价 → max_seconds → COLAB_MAX_HOURS；取回
# ---------------------------------------------------------------------------


def test_cli_flow_colab_l4_default_cap(tmp_path, state_dir, run_cli, fake_colab):
    _setup_confirmed_job(
        tmp_path, run_cli, job="exp-col1", platform="colab",
        resources={"gpu": "L4"}, max_hours=72, cost_cap_cny=10,
    )
    rc, res = run_cli(["submit", "--job", "exp-col1"])
    assert rc == 0, res
    assert res["detail"]["remote_id"] == "j1210_120000"
    assert res["detail"]["price_cny_per_hour"] == pytest.approx(3.2 * 0.7)
    assert res["detail"]["max_seconds"] == 16071
    assert fake_colab.calls()[0]["COLAB_MAX_HOURS"] == "4.3808"

    rc, res = run_cli(["status", "--job", "exp-col1"])
    assert rc == 0 and res["detail"]["state"] == "RUNNING"

    d = fake_colab.out / "j1210_120000"
    (d / "out_result.txt").write_bytes(b"ok\n")
    (d / "out_exprun_exit_code").write_bytes(b"0\n")
    (d / "DONE").write_text("跑完", encoding="utf-8")
    rc, res = run_cli(["status", "--job", "exp-col1"])
    assert rc == 0 and res["detail"]["state"] == "DONE"
    assert res["action"] == "fetch"

    dest = tmp_path / "dest"
    rc, res = run_cli(["fetch", "--job", "exp-col1", "--dest", str(dest)])
    assert rc == 0, res
    fetched = sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file())
    assert any(p.endswith("result.txt") for p in fetched), fetched

    rc, res = run_cli(["stop", "--job", "exp-col1"])
    assert rc == 0, res
    rc, res = run_cli(["ledger", "--job", "exp-col1"])
    entry = res["detail"]["entries"][0]
    assert entry["attempts"][0]["actual_cny"] is not None
    assert entry["spent_cny"] <= 10


def test_cli_colab_unknown_gpu_rejected_at_preflight(tmp_path, state_dir, run_cli, fake_colab):
    with pytest.raises(AssertionError) as ei:
        _setup_confirmed_job(
            tmp_path, run_cli, job="exp-col2", platform="colab", resources={"gpu": "T4"},
        )
    assert "PRICE_UNKNOWN" in str(ei.value)
    assert fake_colab.calls() == []


def test_get_platform_colab_uses_config(state_dir):
    assert isinstance(get_platform("colab", state_dir), ColabPlatform)
    assert cost.price_cny_per_hour(_job_spec()) == pytest.approx(2.24)
