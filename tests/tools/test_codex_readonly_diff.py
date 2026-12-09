# -*- coding: utf-8 -*-
"""tools/llm_router.py::_codex_readonly_check：codex 跑完后项目快照比对。

    cd /workspace/agent_mcp && .venv/bin/python tests/tools/test_codex_readonly_diff.py

不调真的 codex：直接喂 before / after 快照。
- project-read-only（验收，repo_mode=False）：差异来自并行进程，不 raise，记进 readonly_diff_ignored。
- REPO_SANDBOX（会议看代码，repo_mode=True）：有差异仍要报。
- 另外用真实目录走一遍 _tree_snapshot，确认接线（另一个进程写文件 → 被忽略并记录）。
"""
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from tools import llm_router as R  # noqa: E402

PASS = FAIL = 0


def check(cond, msg, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  ✓ " + msg)
    else:
        FAIL += 1
        print("  ✗ " + msg + (f"：{extra}" if extra else ""))


def main():
    before = {"a.py": (1, 1), "b.py": (2, 2)}
    after = {"a.py": (1, 1), "b.py": (3, 5), "c.py": (4, 4)}
    expect = R._snapshot_diff(before, after)
    check(expect == {"新增": ["c.py"], "改动": ["b.py"]}, "前提：_snapshot_diff 的结果", str(expect))

    print("project-read-only：有差异不 raise，记录")
    R.LAST_USAGE["value"] = {"cost": 1}
    r = R._codex_readonly_check(before, after, False)
    check(r is None, "返回 None（不报错）", str(r))
    check(R.LAST_USAGE["value"].get("readonly_diff_ignored") == expect, "LAST_USAGE 记下差异",
          str(R.LAST_USAGE["value"]))
    check(R.LAST_USAGE["value"].get("cost") == 1, "原有用量字段不动")

    print("project-read-only：无差异不记录")
    R.LAST_USAGE["value"] = {"cost": 1}
    r = R._codex_readonly_check(before, dict(before), False)
    check(r is None, "返回 None")
    check("readonly_diff_ignored" not in R.LAST_USAGE["value"], "不写 readonly_diff_ignored")

    print("project-read-only：LAST_USAGE 为空也不崩")
    R.LAST_USAGE["value"] = None
    try:
        r = R._codex_readonly_check(before, after, False)
        check(r is None and R.LAST_USAGE["value"] is None, "返回 None，LAST_USAGE 仍为 None")
    except Exception as e:  # noqa: BLE001
        check(False, "LAST_USAGE 为 None 时不抛", repr(e))

    print("REPO_SANDBOX：有差异仍返回（调用方 raise）")
    R.LAST_USAGE["value"] = {}
    r = R._codex_readonly_check(before, after, True)
    check(r == expect, "返回差异", str(r))
    check("readonly_diff_ignored" not in R.LAST_USAGE["value"], "不记进 ignored")
    check(R._codex_readonly_check(before, dict(before), True) is None, "无差异返回 None")

    print("接线：真实目录里别的进程写了文件")
    d = Path(tempfile.mkdtemp(prefix="cxro_"))
    try:
        (d / "x.txt").write_text("1", encoding="utf-8")
        snap0 = R._tree_snapshot(d)
        (d / "other_flow.txt").write_text("2", encoding="utf-8")
        R.LAST_USAGE["value"] = {}
        r = R._codex_readonly_check(snap0, R._tree_snapshot(d), False)
        check(r is None and R.LAST_USAGE["value"].get("readonly_diff_ignored") == {"新增": ["other_flow.txt"]},
              "新增文件被忽略并记录", str(R.LAST_USAGE["value"]))
    finally:
        shutil.rmtree(d, ignore_errors=True)
        R.LAST_USAGE["value"] = None

    print(f"\n通过 {PASS}，失败 {FAIL}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
