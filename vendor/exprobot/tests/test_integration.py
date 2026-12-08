from __future__ import annotations

import json
import os
import signal
import sys
import time

from exprobot.cli import main
from exprobot.api import ExpRobot

GEN = '''
import json
lines = open("value.txt").read().split()
v = float(lines[0])
res = {"train": {"loss": v, "acc": 0.9}, "time": 3}
if len(lines) > 1 and lines[1] == "second":
    res = {"train": {"loss": v, "acc": 0.9, "extra": 1}}
json.dump(res, open("result.json", "w"))
'''


def cli(capsys, *argv):
    capsys.readouterr()
    rc = main(list(argv))
    cap = capsys.readouterr()
    return rc, cap.out, cap.err


def field(text, key):
    for line in text.splitlines():
        if line.startswith(key + ":"):
            return line.split(":", 1)[1].strip()
    raise AssertionError(f"no {key} in {text!r}")


def pid_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:
        with open(f"/proc/{pid}/stat") as f:
            if f.read().rsplit(")", 1)[1].split()[0] == "Z":
                return False
    except OSError:
        return False
    return True


def wait_gone(pid, secs=5):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        if not pid_alive(pid):
            return True
        time.sleep(0.05)
    return not pid_alive(pid)


def test_full_compare_flow(home, workdir, capsys):
    """场景：完整对比流程"""
    (workdir / "gen.py").write_text(GEN)
    (workdir / "value.txt").write_text("1.0")
    rc, out, err = cli(capsys, "register", "demo", "--cwd", str(workdir),
                       "--result", "result.json", "--", sys.executable, "gen.py")
    assert rc == 0, err
    rc, out, err = cli(capsys, "start", "demo")
    assert rc == 0, err
    assert field(out, "run") == "demo-0001"
    rc, out, err = cli(capsys, "wait", "demo-0001", "--timeout", "10")
    assert rc == 0
    assert field(out, "status") == "ok" and field(out, "exit_code") == "0"

    (workdir / "value.txt").write_text("0.5 second")
    rc, out, err = cli(capsys, "start", "demo")
    assert rc == 0, err
    assert field(out, "run") == "demo-0002"
    rc, out, err = cli(capsys, "wait", "demo-0002", "--timeout", "10")
    assert field(out, "status") == "ok"

    rc, out, err = cli(capsys, "compare", "demo-0002")
    assert rc == 0, err
    lines = out.splitlines()
    assert field(out, "old") == "demo-0001" and field(out, "new") == "demo-0002"
    assert lines[4].split() == ["group", "metric", "old", "new", "delta", "change", "note"]
    rows = {tuple(ln.split()[:2]): ln.split() for ln in lines[5:]
            if ln.strip() and not ln.startswith("summary")}
    assert rows[("train", "loss")][2:6] == ["1", "0.5", "-0.5", "-50.00%"]
    assert rows[("-", "time")][-1] == "only_old"
    assert rows[("train", "extra")][-1] == "only_new"
    assert "summary: both=2 only_old=1 only_new=1" in out
    _, out2, _ = cli(capsys, "compare", "demo-0002")
    assert out2.encode() == out.encode()

    rc, lout, err = cli(capsys, "list")
    assert rc == 0
    assert lout.index("demo-0002") < lout.index("demo-0001")

    rc, jout, _ = cli(capsys, "compare", "demo-0002", "--json")
    assert rc == 0
    data = json.loads(jout)
    assert data["old_run"] == "demo-0001" and data["new_run"] == "demo-0002"
    byk = {(r["group"], r["metric"]): r for r in data["rows"]}
    assert byk[("train", "loss")]["delta"] == -0.5
    assert byk[("train", "loss")]["percent"] == -50.0
    assert byk[("", "time")]["note"] == "only_old"
    assert byk[("train", "extra")]["note"] == "only_new"
    assert data["summary"] == {"both": 2, "only_old": 1, "only_new": 1}
    _, jout2, _ = cli(capsys, "compare", "demo-0002", "--json")
    assert jout2 == jout

    rc, jl, _ = cli(capsys, "list", "--json")
    assert rc == 0
    items = json.loads(jl)
    assert items[0]["experiment"]["name"] == "demo"
    ids = [r.get("run_id", r.get("run")) for r in items[0]["runs"]]
    assert ids == ["demo-0002", "demo-0001"]
    _, js, _ = cli(capsys, "status", "demo-0001", "--json")
    assert json.loads(js)["status"] == "ok"


def test_timeout_and_process_group(home, workdir):
    """场景：超时与进程组"""
    pidfile = workdir / "child.pid"
    code = ("import subprocess,sys,time;"
            "c=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);"
            f"open({str(pidfile)!r},'w').write(str(c.pid));time.sleep(60)")
    r = ExpRobot(home)
    r.register("t", [sys.executable, "-c", code], cwd=str(workdir), timeout_seconds=1)
    v = r.start("t")
    pid = v["pid"]
    end = time.monotonic() + 5
    while not pidfile.exists() and time.monotonic() < end:
        time.sleep(0.05)
    child = int(pidfile.read_text())
    v = r.wait("t-0001", 10)
    assert v["status"] == "timeout"
    assert wait_gone(pid) and wait_gone(child)
    assert os.path.exists(v["log_file"])
    assert v["exit_code"] == -signal.SIGKILL
    v2 = r.start("t")
    assert v2["status"] == "running"
    r.cancel(v2.get("run_id", "t-0002"))


def test_cancel_and_single_run(home, workdir, capsys):
    """场景：取消与同实验单运行"""
    rc, _, err = cli(capsys, "register", "x", "--cwd", str(workdir), "--",
                     sys.executable, "-c", "import time;time.sleep(60)")
    assert rc == 0, err
    rc, out, _ = cli(capsys, "start", "x")
    assert rc == 0 and field(out, "run") == "x-0001"
    pid = int(field(out, "pid"))
    rc, out, err = cli(capsys, "start", "x")
    assert rc == 1 and "EXPERIMENT_BUSY" in err
    rc, out, err = cli(capsys, "cancel", "x-0001")
    assert rc == 0, err
    assert field(out, "status") == "cancelled"
    assert wait_gone(pid)
    _, out, _ = cli(capsys, "status", "x-0001")
    assert field(out, "status") == "cancelled"
    rc, out, err = cli(capsys, "cancel", "x-0001")
    assert rc == 1 and "RUN_NOT_RUNNING" in err
    rc, out, err = cli(capsys, "start", "x")
    assert rc == 0 and field(out, "run") == "x-0002"
    cli(capsys, "cancel", "x-0002")


def test_watcher_killed(home, workdir):
    """场景：监视进程异常退出"""
    r = ExpRobot(home)
    r.register("w", [sys.executable, "-c", "import time;time.sleep(60)"], cwd=str(workdir))
    v = r.start("w")
    pid = v["pid"]
    rec = json.loads((home / "experiments/w/runs/w-0001/run.json").read_text())
    os.kill(rec["watcher_pid"], signal.SIGKILL)
    deadline = time.monotonic() + 5
    while True:
        s = r.status("w-0001")
        if s["status"] != "running" or time.monotonic() > deadline:
            break
        time.sleep(0.05)
    assert s["status"] == "failed" and s["error"] == "watcher_lost"
    assert wait_gone(pid)
    v2 = r.start("w")
    assert v2["status"] == "running"
    r.cancel("w-0002")


def test_path_safety_and_format(home, workdir, tmp_path, capsys):
    """场景：路径安全与格式校验"""
    cmd = [sys.executable, "-c", "pass"]
    rc, _, err = cli(capsys, "register", "a", "--cwd", str(workdir), "--result", "../x.json", "--", *cmd)
    assert rc == 1 and "INVALID_RESULT_PATH" in err
    rc, _, err = cli(capsys, "register", "a", "--cwd", str(workdir), "--result", "/etc/passwd", "--", *cmd)
    assert rc == 1 and "INVALID_RESULT_PATH" in err
    rc, _, err = cli(capsys, "register", "Bad/Name", "--cwd", str(workdir), "--", *cmd)
    assert rc == 1 and "INVALID_NAME" in err
    rc, _, err = cli(capsys, "register", "a", "--cwd", str(tmp_path / "nope"), "--", *cmd)
    assert rc == 1 and "INVALID_CWD" in err

    secret = tmp_path / "secret.json"
    secret.write_text('{"leak": 1}')
    os.symlink(secret, workdir / "result.json")
    rc, _, err = cli(capsys, "register", "s", "--cwd", str(workdir), "--", *cmd)
    assert rc == 0, err
    cli(capsys, "start", "s")
    cli(capsys, "wait", "s-0001", "--timeout", "10")
    rc, out, err = cli(capsys, "results", "s-0001", "--json")
    assert rc == 0, err
    d = json.loads(out)
    assert d["result_error"]["code"] == "INVALID_RESULT_PATH"
    assert d["metrics"] is None and "leak" not in out

    rc, _, err = cli(capsys, "status", "../../etc-0001")
    assert rc == 1 and "INVALID_RUN_ID" in err
    rc, _, err = cli(capsys, "status", "abc")
    assert rc == 1 and "INVALID_RUN_ID" in err
    assert sorted(p.name for p in tmp_path.iterdir()) == ["home", "secret.json", "work"]


def test_results_and_logs(home, workdir, capsys):
    """场景：结果与日志"""
    code = ("import sys,json\n"
            "for i in range(5):\n"
            "    print('out%d'%i, flush=True)\n"
            "    print('err%d'%i, file=sys.stderr, flush=True)\n"
            "json.dump({'loss':1.5}, open('result.json','w'))\n")
    rc, _, err = cli(capsys, "register", "r", "--cwd", str(workdir), "--", sys.executable, "-c", code)
    assert rc == 0, err
    cli(capsys, "start", "r")
    _, out, _ = cli(capsys, "wait", "r-0001", "--timeout", "10")
    assert field(out, "status") == "ok"
    rc, out, err = cli(capsys, "results", "r-0001", "--tail", "3")
    assert rc == 0, err
    assert "log tail (3 lines):" in out
    tail = out.split("log tail (3 lines):")[1].strip().splitlines()
    log = open(field(out, "log")).read().splitlines()
    assert tail == log[-3:]
    _, jout, _ = cli(capsys, "results", "r-0001", "--tail", "3", "--json")
    d = json.loads(jout)
    assert d["log_tail"] == log[-3:]
    assert d["metrics"] == {"": {"loss": 1.5}}

    rc, _, err = cli(capsys, "register", "y", "--cwd", str(workdir), "--result", "nothere.json",
                     "--", sys.executable, "-c", "print('hi')")
    assert rc == 0, err
    cli(capsys, "start", "y")
    _, out, _ = cli(capsys, "wait", "y-0001", "--timeout", "10")
    assert field(out, "status") == "ok"
    rc, out, err = cli(capsys, "results", "y-0001")
    assert rc == 0, err
    assert "metrics: unavailable" in out
    rc, jout, _ = cli(capsys, "results", "y-0001", "--json")
    assert rc == 0
    assert json.loads(jout)["result_error"]["code"] == "RESULT_MISSING"
    rc, out, err = cli(capsys, "compare", "y-0001")
    assert rc == 1 and "NO_BASELINE" in err
