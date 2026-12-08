from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

import exprobot.api
import exprobot.errors
from exprobot import ExpRobot, ExprobotError

from tests.conftest import py

WRITE_CMD = "import json; json.dump({'loss': 0.5, 'g': {'acc': 0.9}}, open('result.json','w'))"
TWO_STEP_CMD = (
    "import json, os\n"
    "v = 0.25 if os.path.exists('result.json') else 0.5\n"
    "json.dump({'loss': v}, open('result.json','w'))"
)


@pytest.fixture
def robot(home):
    r = ExpRobot(str(home))
    yield r
    for item in r.list(recent=1000):
        for run in item["runs"]:
            if run["status"] == "running":
                try:
                    r.cancel(run["run_id"])
                except ExprobotError as e:
                    assert e.code == "RUN_NOT_RUNNING"


def test_imports():
    assert ExprobotError is exprobot.errors.ExprobotError


def test_full_flow(robot, workdir):
    robot.register("exp", py("-c", TWO_STEP_CMD), cwd=str(workdir))
    r1 = robot.start("exp")
    assert r1["run_id"] == "exp-0001"
    assert robot.wait("exp-0001", 20)["status"] == "ok"
    res = robot.results("exp-0001")
    assert res["metrics"] == {"": {"loss": 0.5}}
    assert res["result_error"] is None
    assert res["run"]["status"] == "ok"

    r2 = robot.start("exp")
    assert r2["run_id"] == "exp-0002"
    assert robot.wait("exp-0002", 20)["status"] == "ok"
    cmp = robot.compare("exp-0002")
    assert cmp["old_run"] == "exp-0001"
    assert cmp["new_run"] == "exp-0002"
    assert isinstance(cmp["old_run"], str) and isinstance(cmp["new_run"], str)
    row = [r for r in cmp["rows"] if r["metric"] == "loss"][0]
    assert row["old"] == 0.5 and row["new"] == 0.25 and row["delta"] == -0.25

    ov = robot.list()
    assert len(ov) == 1
    assert ov[0]["experiment"]["name"] == "exp"
    assert len(ov[0]["runs"]) == 2


def test_full_flow_grouped_metrics(robot, workdir):
    robot.register("g1", py("-c", WRITE_CMD), cwd=str(workdir))
    robot.start("g1")
    assert robot.wait("g1-0001", 20)["status"] == "ok"
    assert robot.results("g1-0001")["metrics"] == {"": {"loss": 0.5}, "g": {"acc": 0.9}}


def test_home_argument_and_env_equivalent(home, workdir, tmp_path, monkeypatch):
    a = ExpRobot(str(home))
    b = ExpRobot()
    c = ExpRobot(Path(home))
    b.register("shared", py("-c", "print(1)"), cwd=str(workdir))
    for r in (a, b, c):
        assert [i["experiment"]["name"] for i in r.list()] == ["shared"]
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.setenv("EXPROBOT_HOME", str(other))
    assert ExpRobot().list() == []
    assert len(a.list()) == 1


def test_register_default_cwd_is_current_dir(robot, workdir, monkeypatch):
    monkeypatch.chdir(workdir)
    rec = robot.register("d", py("-c", "print(1)"))
    assert rec["cwd"] == os.path.realpath(workdir)
    assert rec["result_file"] == "result.json"
    assert rec["timeout_seconds"] is None


def test_error_passthrough(robot, workdir):
    robot.register("dup", py("-c", "print(1)"), cwd=str(workdir))
    cases = [
        (lambda: robot.register("dup", py("-c", "print(1)"), cwd=str(workdir)), "EXPERIMENT_EXISTS"),
        (lambda: robot.status("nope-0001"), "RUN_NOT_FOUND"),
        (lambda: robot.wait("nope-0001", 0), "RUN_NOT_FOUND"),
        (lambda: robot.status("BAD"), "INVALID_RUN_ID"),
        (lambda: robot.start("nonexistent"), "EXPERIMENT_NOT_FOUND"),
        (lambda: robot.wait("dup-0001", -1), "INVALID_ARGUMENT"),
        (lambda: robot.list(recent=-1), "INVALID_ARGUMENT"),
        (lambda: robot.register("Bad Name", py("-c", "print(1)"), cwd=str(workdir)), "INVALID_NAME"),
    ]
    for fn, code in cases:
        with pytest.raises(ExprobotError) as ei:
            fn()
        assert ei.value.code == code


def test_cancel_not_running(robot, workdir):
    robot.register("nr", py("-c", "print('hi')"), cwd=str(workdir))
    rid = robot.start("nr")["run_id"]
    assert robot.wait(rid, 20)["status"] == "ok"
    with pytest.raises(ExprobotError) as ei:
        robot.cancel(rid)
    assert ei.value.code == "RUN_NOT_RUNNING"


def test_cancel_running(robot, workdir):
    robot.register("cr", py("-c", "import time; time.sleep(60)"), cwd=str(workdir))
    rid = robot.start("cr")["run_id"]
    assert robot.cancel(rid)["status"] == "cancelled"
    assert robot.wait(rid, 10)["status"] == "cancelled"


def test_list_method_does_not_shadow_builtin(robot):
    assert callable(ExpRobot.list)
    assert "list" not in vars(exprobot.api)
    assert type(robot.list()) is list


def test_results_missing_result_file(robot, workdir):
    robot.register("nf", py("-c", "print('x')"), cwd=str(workdir))
    rid = robot.start("nf")["run_id"]
    assert robot.wait(rid, 20)["status"] == "ok"
    res = robot.results(rid)
    assert res["metrics"] is None
    assert res["result_error"]["code"] == "RESULT_MISSING"


def test_compare_no_baseline(robot, workdir):
    robot.register("nb", py("-c", WRITE_CMD), cwd=str(workdir))
    rid = robot.start("nb")["run_id"]
    assert robot.wait(rid, 20)["status"] == "ok"
    with pytest.raises(ExprobotError) as ei:
        robot.compare(rid)
    assert ei.value.code == "NO_BASELINE"
