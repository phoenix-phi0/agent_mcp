from __future__ import annotations

import json
import os

import pytest

from exprobot import __version__
from exprobot.cli import main

import sys


def py(*args):
    return [sys.executable, *args]


WRITE = ('import json; json.dump({"loss": float(open("val.txt").read())}, '
         'open("result.json", "w"))')


def run(capsys, *argv):
    capsys.readouterr()
    rc = main(list(argv))
    cap = capsys.readouterr()
    return rc, cap.out, cap.err


def field(text, key):
    for line in text.splitlines():
        if line.startswith(key + ":"):
            return line.split(":", 1)[1].strip()
    raise AssertionError(f"no {key} in {text!r}")


def reg_writer(capsys, workdir, name="a"):
    (workdir / "val.txt").write_text("0.5")
    rc, _, err = run(capsys, "register", name, "--cwd", str(workdir), "--",
                     *py("-c", WRITE))
    assert rc == 0, err


def do_run(capsys, name="a"):
    rc, out, err = run(capsys, "start", name)
    assert rc == 0, err
    rid = field(out, "run")
    rc, out, _ = run(capsys, "wait", rid, "--timeout", "10")
    assert rc == 0
    assert field(out, "status") == "ok"
    return rid


def test_register_text_and_json(home, workdir, capsys):
    cmd = py("-c", "print(1)")
    rc, out, _ = run(capsys, "register", "a", "--", *cmd)
    assert rc == 0 and "experiment: a" in out
    rc, out, err = run(capsys, "register", "--json", "a2", "--", *cmd)
    assert rc == 0 and err == ""
    d = json.loads(out)
    assert d["name"] == "a2" and d["command"] == cmd
    assert d["cwd"] == os.path.realpath(".")


def test_register_options(home, workdir, capsys):
    rc, out, _ = run(capsys, "register", "a", "--cwd", str(workdir),
                     "--result", "out.json", "--timeout", "5", "--json",
                     "--", *py("-c", "pass"))
    assert rc == 0
    d = json.loads(out)
    assert d["timeout_seconds"] == 5.0
    assert d["result_file"] == "out.json"
    assert d["cwd"] == os.path.realpath(str(workdir))


def test_full_flow(home, workdir, capsys):
    reg_writer(capsys, workdir)
    rc, out, _ = run(capsys, "start", "a")
    assert rc == 0 and "run: a-0001" in out
    rc, out, _ = run(capsys, "wait", "a-0001", "--timeout", "10")
    assert rc == 0 and field(out, "status") == "ok"
    rc, jout, _ = run(capsys, "wait", "a-0001", "--json")
    j = json.loads(jout)
    assert j["run_id"] == "a-0001" and j["status"] == "ok"
    rc, tout, _ = run(capsys, "status", "a-0001")
    rc2, sj, _ = run(capsys, "status", "a-0001", "--json")
    assert rc == 0 and rc2 == 0
    sj = json.loads(sj)
    assert field(tout, "run") == sj["run_id"]
    assert field(tout, "status") == sj["status"] == "ok"
    rc, out, _ = run(capsys, "results", "a-0001")
    assert rc == 0 and "loss" in out
    rc, out, _ = run(capsys, "results", "a-0001", "--json")
    assert json.loads(out)["metrics"][""]["loss"] == 0.5
    rc, out, _ = run(capsys, "list", "--json")
    items = json.loads(out)
    assert isinstance(items, list)
    assert any(i["experiment"]["name"] == "a" for i in items)
    rc, out, _ = run(capsys, "list")
    assert rc == 0 and "a" in out


def test_compare_flow(home, workdir, capsys):
    reg_writer(capsys, workdir)
    do_run(capsys)
    (workdir / "val.txt").write_text("0.25")
    do_run(capsys)
    rc, out, _ = run(capsys, "compare", "a-0002", "--json")
    assert rc == 0
    d = json.loads(out)
    assert d["old_run"] == "a-0001" and d["new_run"] == "a-0002"
    rc, t1, _ = run(capsys, "compare", "a-0002")
    rc2, t2, _ = run(capsys, "compare", "a-0002")
    assert rc == rc2 == 0 and t1 == t2 and t1
    rc, out, _ = run(capsys, "compare", "a-0002", "--against", "a-0001",
                     "--json")
    assert rc == 0 and json.loads(out)["old_run"] == "a-0001"


def test_wait_timeout_returns_running_then_cancel(home, workdir, capsys):
    run(capsys, "register", "s", "--", *py("-c", "import time; time.sleep(30)"))
    rc, out, _ = run(capsys, "start", "s")
    rid = field(out, "run")
    try:
        rc, out, _ = run(capsys, "wait", rid, "--timeout", "0.3")
        assert rc == 0 and "status: running" in out
    finally:
        rc, out, _ = run(capsys, "cancel", rid)
    assert rc == 0 and "cancelled" in out


def test_cancel_finished_run_fails(home, workdir, capsys):
    reg_writer(capsys, workdir)
    rid = do_run(capsys)
    rc, out, err = run(capsys, "cancel", rid)
    assert rc == 1 and out == ""
    assert err.startswith("error: RUN_NOT_RUNNING: ")


def _err_cases(capsys):
    ok = py("-c", "pass")
    return [
        (["status", "nope-0001"], "RUN_NOT_FOUND"),
        (["start", "nonexist"], "EXPERIMENT_NOT_FOUND"),
        (["register", "dup", "--", *ok], "EXPERIMENT_EXISTS"),
        (["register", "BAD_NAME", "--", *ok], "INVALID_NAME"),
        (["register", "t", "--timeout", "0", "--", *ok], "INVALID_TIMEOUT"),
    ]


def test_business_errors(home, workdir, capsys):
    run(capsys, "register", "dup", "--", *py("-c", "pass"))
    for argv, code in _err_cases(capsys):
        rc, out, err = run(capsys, *argv)
        assert rc == 1 and out == "", argv
        assert err.startswith(f"error: {code}: "), (argv, err)
        rc, out, err = run(capsys, *argv, *([] if "--" not in argv else []))
        # --json 模式：对 register 需放在 -- 之前
        a = list(argv)
        if "--" in a:
            a.insert(a.index("--"), "--json")
        else:
            a.append("--json")
        rc, out, err = run(capsys, *a)
        assert rc == 1 and err == "", a
        d = json.loads(out)
        assert set(d) == {"error"}
        assert d["error"]["code"] == code
        assert isinstance(d["error"]["message"], str)


@pytest.mark.parametrize("argv", [
    [],
    ["bogus"],
    ["register", "a"],
    ["register", "a", "--timeout", "abc", "--", "x"],
    ["wait", "x", "--timeout", "abc"],
    ["results", "x", "--tail", "1.5"],
    ["list", "--recent", "x"],
    ["list", "--bogus"],
])
def test_usage_errors_return_2(home, capsys, argv):
    rc, out, _ = run(capsys, *argv)
    assert rc == 2 and out == ""


def test_version(home, capsys):
    rc, out, err = run(capsys, "--version")
    assert rc == 0 and __version__ in (out + err)


def test_double_dash_args_verbatim(home, workdir, capsys):
    cmd = py("-c", "import sys; print(sys.argv[1:])", "--json", "-x")
    rc, out, _ = run(capsys, "register", "b", "--", *cmd)
    assert rc == 0
    assert out.startswith("experiment: b")
    with pytest.raises(ValueError):
        json.loads(out)
    saved = json.loads(
        (home / "experiments" / "b" / "experiment.json").read_text("utf-8"))
    assert saved["command"][-2:] == ["--json", "-x"]
    assert saved["command"] == cmd


def test_list_empty_and_recent(home, workdir, capsys):
    rc, out, _ = run(capsys, "list")
    assert rc == 0 and "no experiments" in out
    reg_writer(capsys, workdir)
    do_run(capsys)
    do_run(capsys)
    rc, out, _ = run(capsys, "list", "--recent", "1")
    assert rc == 0 and "a-0002" in out and "a-0001" not in out


# ---- subprocess end-to-end and compare golden table ----
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def run_cli(*args, home):
    return subprocess.run([sys.executable, "-m", "exprobot", *args],
                          capture_output=True, text=True, cwd=ROOT,
                          env={**os.environ, "EXPROBOT_HOME": str(home)},
                          timeout=20)


def test_subprocess_end_to_end(home, workdir):
    code = 'import json; json.dump({"loss":0.5}, open("result.json","w"))'
    p = run_cli("register", "e", "--cwd", str(workdir), "--", sys.executable, "-c", code,
                home=home)
    assert p.returncode == 0, p.stderr
    assert "experiment: e" in p.stdout
    steps = [("start", "e"), ("wait", "e-0001", "--timeout", "10"),
             ("status", "e-0001"), ("results", "e-0001"), ("list",)]
    for s in steps:
        p = run_cli(*s, home=home)
        assert p.returncode == 0, (s, p.stderr)
        pj = run_cli(*s, "--json", home=home)
        assert pj.returncode == 0, (s, pj.stderr)
        d = json.loads(pj.stdout)
        if s[0] == "start":
            continue
        if s[0] == "list":
            assert "e-0001" in p.stdout
            assert "e-0001" in pj.stdout
            continue
        view = d["run"] if s[0] == "results" else d
        assert view["run_id"] == field(p.stdout, "run")
        assert view["status"] == field(p.stdout, "status") == "ok"
    pj = run_cli("register", "e2", "--json", "--", sys.executable, "-c", "print(1)",
                 home=home)
    assert pj.returncode == 0
    assert json.loads(pj.stdout)["name"] == "e2"


def test_subprocess_business_error(home):
    p = run_cli("status", "nope-0001", home=home)
    assert p.returncode == 1
    assert p.stderr.startswith("error: RUN_NOT_FOUND: ")
    assert p.stdout == ""
    p = run_cli("status", "nope-0001", "--json", home=home)
    assert p.returncode == 1
    assert json.loads(p.stdout)["error"]["code"] == "RUN_NOT_FOUND"


def test_subprocess_usage_errors(home):
    for args in ((), ("register", "a")):
        p = run_cli(*args, home=home)
        assert p.returncode == 2
        assert "usage" in p.stderr.lower()
    assert run_cli("--version", home=home).returncode == 0


def test_subprocess_dash_args_verbatim(home):
    p = run_cli("register", "c", "--", sys.executable, "-c", "print(1)", home=home)
    assert p.returncode == 0, p.stderr
    p = run_cli("register", "c2", "--json", "--", sys.executable, "-c", "print(1)",
                home=home)
    assert json.loads(p.stdout)["command"] == [sys.executable, "-c", "print(1)"]


GOLDEN_TABLE = "\n".join([
    "group  metric  old  new   delta  change   note",
    "-      time    2    2     0      +0.00%",
    "train  acc     0.5  0.75  +0.25  +50.00%",
    "train  loss    1    0.5   -0.5   -50.00%",
])


def test_compare_golden_table(home, workdir, capsys):
    code = 'import shutil; shutil.copy("next.json", "result.json")'
    rc, _, err = run(capsys, "register", "g", "--cwd", str(workdir), "--",
                     *py("-c", code))
    assert rc == 0, err
    docs = ('{"train":{"acc":0.5,"loss":1.0},"time":2}',
            '{"train":{"acc":0.75,"loss":0.5},"time":2}')
    for i, doc in enumerate(docs, 1):
        (workdir / "next.json").write_text(doc)
        assert run(capsys, "start", "g")[0] == 0
        rc, out, _ = run(capsys, "wait", "g-%04d" % i, "--timeout", "10")
        assert rc == 0 and field(out, "status") == "ok"
    rc, t1, _ = run(capsys, "compare", "g-0002")
    rc2, t2, _ = run(capsys, "compare", "g-0002")
    assert rc == rc2 == 0 and t1 == t2
    lines = t1.splitlines()
    names = ("group", "metric", "old", "new", "delta", "change", "note")
    start = next(i for i, l in enumerate(lines) if all(w in l for w in names))
    end = next(i for i, l in enumerate(lines) if l.startswith("summary:"))
    table = "\n".join(l.rstrip() for l in lines[start:end]).rstrip()
    assert table == GOLDEN_TABLE
