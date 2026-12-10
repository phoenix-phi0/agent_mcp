"""进程入口 exprun.py 对 tools/cmd.py 渲染结果的还原（cli.from_cmd_table_argv）。

tools/cmd.py 的 _prepare 对没传的可选参数填 ''、bool 参数填 true / false；合入指令表后 exprun_* 就是这样被调的。
"""

import json
import pathlib
import subprocess
import sys

import pytest

from exprun import cli

ROOT = pathlib.Path(__file__).resolve().parent.parent
EXPRUN_PY = ROOT / "exprun.py"


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["manifest", "build", "--job", "j01", "--root", "/r", "--allow-holdout", "false",
          "--prereg", "", "--prereg-sha256", ""],
         ["manifest", "build", "--job", "j01", "--root", "/r"]),
        (["manifest", "build", "--job", "j01", "--root", "/r", "--allow-holdout", "true",
          "--prereg", "/p.json", "--prereg-sha256", "a" * 64],
         ["manifest", "build", "--job", "j01", "--root", "/r", "--allow-holdout",
          "--prereg", "/p.json", "--prereg-sha256", "a" * 64]),
        (["preflight", "--job", "j01", "--job-spec", "/s.json", "--lock", "/l", "--env-spec", "",
          "--stub-imports", ""],
         ["preflight", "--job", "j01", "--job-spec", "/s.json", "--lock", "/l"]),
        (["ledger", "--job", ""], ["ledger"]),
        # 已经是 exprun 写法的原样保留
        (["manifest", "build", "--job", "j01", "--allow-holdout", "--root", "/r"],
         ["manifest", "build", "--job", "j01", "--allow-holdout", "--root", "/r"]),
        (["watch", "--job", "j01", "--max-seconds", "5", "--interval", "1"],
         ["watch", "--job", "j01", "--max-seconds", "5", "--interval", "1"]),
        (["--state-dir", "/sd", "status", "--job", "j01"], ["--state-dir", "/sd", "status", "--job", "j01"]),
        # 只有 --allow-holdout 按 bool 还原；别的选项后面的 true/false 是普通值
        (["prereg-check", "--job", "true"], ["prereg-check", "--job", "true"]),
        (["ledger", "--job"], ["ledger", "--job"]),
        ([], []),
    ],
)
def test_from_cmd_table_argv(argv, expected):
    assert cli.from_cmd_table_argv(argv) == expected


def test_in_process_run_unchanged_empty_job_still_invalid(state_dir):
    rc, res = cli.run(["--state-dir", str(state_dir), "ledger", "--job", ""])
    assert rc == 1 and res["code"] == "INPUT_INVALID"


def _entry(state_dir, *argv):
    p = subprocess.run([sys.executable, str(EXPRUN_PY), "--state-dir", str(state_dir), *argv],
                       capture_output=True, text=True, timeout=120)
    res = json.loads(p.stdout.splitlines()[-1])
    assert p.returncode == (0 if res["ok"] else 1), (res, p.stderr)
    return res


def test_entry_accepts_cmd_py_rendering(tmp_path, state_dir):
    """按 cmd.py 的渲染写法走一遍 manifest build → preflight → ledger（stub 平台，不联网）。"""
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "train.py").write_text("import json\n", encoding="utf-8")
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps({"job": "argv-001", "platform": "stub", "entry": "train.py",
                                "runs": [{"arm": "a", "seed": 1, "eval_sets": []}], "max_hours": 1}),
                    encoding="utf-8")
    lock = tmp_path / "req.lock"
    lock.write_text("# lock\n", encoding="utf-8")

    res = _entry(state_dir, "manifest", "build", "--job", "argv-001", "--root", str(proj),
                 "--allow-holdout", "false", "--prereg", "", "--prereg-sha256", "")
    assert res["code"] == "OK", res
    assert res["detail"]["allow_holdout"] is False
    res = _entry(state_dir, "preflight", "--job", "argv-001", "--job-spec", str(spec), "--lock", str(lock),
                 "--env-spec", "", "--stub-imports", "")
    assert res["code"] == "OK", res
    res = _entry(state_dir, "ledger", "--job", "")
    assert res["code"] == "OK", res
    assert res["detail"]["entries"] == []
