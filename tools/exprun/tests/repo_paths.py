"""合入 agent_mcp 之后测试用到的仓库内文件位置（按本文件位置推算仓库根，不写死路径）。

落位：<仓库根>/tools/exprun/（本项目）、<仓库根>/tools/cmd_table.json（已并入 12 个 exprun_* 表项）、
<仓库根>/workflow_demo/exp_task_v4.wf、<仓库根>/workflow_demo/formats/exp_spend_v4.json、exp_next_v4.json。

exp_task_v3.wf 与 formats/exp_spend.json、exp_next.json（v4 的底稿）在主检出里还没进版本库：
仓库根下没有时退到主检出 MAIN_CHECKOUT 只读找，仍没有就由用到它的测试跳过。
"""

from __future__ import annotations

import json
import pathlib

EXPRUN_ROOT = pathlib.Path(__file__).resolve().parent.parent
REPO_ROOT = EXPRUN_ROOT.parent.parent
MAIN_CHECKOUT = pathlib.Path("/workspace/agent_mcp")

CMD_TABLE = REPO_ROOT / "tools" / "cmd_table.json"
WORKFLOW_DIR = REPO_ROOT / "workflow_demo"
FORMATS_DIR = WORKFLOW_DIR / "formats"
V4_WF = WORKFLOW_DIR / "exp_task_v4.wf"


def reference(relative: str) -> pathlib.Path:
    """仓库根下的参考文件；仓库根下没有、主检出里有时返回主检出里的（只读）。"""
    own = REPO_ROOT / relative
    if own.exists():
        return own
    fallback = MAIN_CHECKOUT / relative
    return fallback if fallback.exists() else own


V3_WF = reference("workflow_demo/exp_task_v3.wf")
BASE_EXP_SPEND = reference("workflow_demo/formats/exp_spend.json")
BASE_EXP_NEXT = reference("workflow_demo/formats/exp_next.json")


def premerge_base_table(out: pathlib.Path) -> pathlib.Path:
    """仓库命令表去掉已并入的 exprun_* 表项和 workflow.allow 里的 exprun_* 名字，写到 out。

    合并之后仓库命令表里已经有这 12 项，片段再并一次会按重名报错；
    devtools.cmdtable.build_temp_table 的测试和端到端测试要的是「合并前的基表」，就用它。
    """
    table = json.loads(CMD_TABLE.read_text(encoding="utf-8"))
    table["commands"] = [c for c in table["commands"] if not c["name"].startswith("exprun_")]
    workflow = table.get("callers", {}).get("workflow", {})
    if "allow" in workflow:
        workflow["allow"] = [n for n in workflow["allow"] if not n.startswith("exprun_")]
    out = pathlib.Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(table, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return out
