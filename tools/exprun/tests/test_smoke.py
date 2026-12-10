"""CLI 冒烟测试：--help 与未知子命令。"""

import json
import pathlib
import subprocess
import sys

PROJECT_ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_exprun_help_exits_zero():
    proc = subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "exprun.py"), "--help"],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0
    assert "exprun" in proc.stdout


def test_exprun_unknown_subcommand_returns_usage():
    proc = subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "exprun.py"), "nosuch"],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 1
    last_line = proc.stdout.strip().splitlines()[-1]
    data = json.loads(last_line)
    assert set(data) == {"ok", "code", "retryable", "action", "detail"}
    assert data["ok"] is False
    assert data["code"] == "USAGE"


def test_cli_run_help_and_unknown_in_process(capsys):
    from exprun import cli

    code, res = cli.run(["--help"])
    assert code == 0
    assert res == {}
    captured = capsys.readouterr()
    assert "exprun" in captured.out

    code2, res2 = cli.run(["nosuch"])
    assert code2 == 1
    assert res2["code"] == "USAGE"
    assert res2["ok"] is False
    captured2 = capsys.readouterr()
    last_line = captured2.out.strip().splitlines()[-1]
    assert json.loads(last_line) == res2
