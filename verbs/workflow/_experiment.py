"""实验总表 work/<项目>/EXPERIMENTS.jsonl：一轮实验一行，实验任务流程（exp_task_workflow.wf）跑完由入口追加。

一行的内容：收尾那一步交的 exp_ledger（编号、需求摘要、假设、数据划分、平台与任务号、状态、结论、耗费、下一步建议），
加上按流程记录补的：prereg_path / prereg_sha256（最后一次冻结）、holdout_evals（这一轮评了几次留出集）、run_log（运行记录）、at；
给了 SCRIBE 的报告就写成 reports/<编号>-<时间>.md（在总表所在目录下），路径记在 report。
这些补的字段以流程记录为准，模型交的同名字段会被覆盖。写之前查一遍像凭证的内容，有就报错、不写。
"""
import importlib.util
import json
import time
from pathlib import Path

from tools.dsl_core import DSLError

REQUIRED = ("id", "summary", "hypothesis", "splits", "platform", "job_ids", "status", "conclusion", "cost", "next")
_WF_TOOLS = Path(__file__).resolve().parents[2] / "scripts/cmd/wf_tools.py"


def _secret_patterns():
    spec = importlib.util.spec_from_file_location("_wf_tools_for_ledger", _WF_TOOLS)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.SECRET_PATTERNS


def safe_path(workdir, rel):
    root = Path(workdir).resolve()
    path = (root / str(rel).strip()).resolve()
    if root not in path.parents or path.suffix != ".jsonl":
        raise DSLError(f"实验总表要在工作目录里、以 .jsonl 结尾：{rel}")
    return path


def build(entry, frozen, holdouts, run=None, root=None):
    if not isinstance(entry, dict):
        raise DSLError("实验总表条目要是对象（exp_ledger 格式）")
    missing = [k for k in REQUIRED if k not in entry]
    if missing:
        raise DSLError(f"实验总表条目缺字段：{'、'.join(missing)}")
    frozen = [x for x in (frozen or []) if isinstance(x, dict)]
    last = frozen[-1] if frozen else {}
    row = dict(entry)
    row.update(
        prereg_path=last.get("path", ""), prereg_sha256=last.get("sha256", ""),
        holdout_evals=sum(1 for h in (holdouts or []) if isinstance(h, dict) and h.get("round") == entry["id"]),
        run_log=_rel(run, root), at=time.strftime("%Y-%m-%dT%H:%M:%S%z"))
    return row


def _rel(run, root):
    if not run:
        return ""
    p = Path(str(run))
    if root is not None:
        try:
            return p.resolve().relative_to(Path(root).resolve()).as_posix()
        except ValueError:
            pass
    return str(p)


def _no_secret(text, what):
    for label, pat in _secret_patterns():
        if pat.search(text):
            raise DSLError(f"{what}里有像凭证的内容（{label}），没有写入")


def write_report(ledger_path, row, report):
    """SCRIBE 交的报告（record_note）写成 <总表所在目录>/reports/<编号>-<时间>.md，返回相对总表目录的路径。"""
    if not isinstance(report, dict) or not report.get("正文"):
        return ""
    text = f"# {report.get('标题') or row['id']}\n\n{report['正文']}\n"
    _no_secret(text, "实验报告")
    rel = f"reports/{row['id']}-{time.strftime('%Y%m%d-%H%M%S')}.md"
    path = ledger_path.parent / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return rel


def append(path, row):
    line = json.dumps(row, ensure_ascii=False)
    _no_secret(line, "实验总表条目")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(line + "\n")
    return sum(1 for _ in open(path, encoding="utf-8"))
