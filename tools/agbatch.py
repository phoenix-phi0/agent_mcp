# -*- coding: utf-8 -*-
"""AGBatch：把一批提示词交给 Google Antigravity CLI（agy）的无头模式逐条跑。

接口跟 tools/cxbatch.py 对齐（describe / submit / status / wait / jobs /
cancel）。submit 起一个脱离当前进程的后台执行器
（python -m tools.agbatch _run <job_id>），进度和输出写进
JOBS/<job_id>/job.json。

## agy 无头模式（1.5.25，2026-12-08 在本机实测）

- 一条任务：`agy -p <提示词> --output-format stream-json --print-timeout <n>s
  --settings <文件> [--mode accept-edits] [--model m] [--effort e]
  [--conversation id]`，stdin=/dev/null，不挂。
- stream-json 是 NDJSON，每行 `{"event": ..., <event>: {...}}`：
  init（一次，conversation_id 在顶层，cwd / permission_mode 在 init 里）、
  step_update（多次；step_type=tool 的是工具调用，失败时 state=ERROR、
  tool_info.error.message）、result（最后一次：conversation_id / status /
  response / error / duration_seconds / num_turns / usage / denied_actions）。
  解析时内容在顶层或在同名键下两种都认。
- 续接：`--conversation <id>`，num_turns 累加。mode=share 用。
- 提示词以 `-` 开头（只在 preamble=False 时可能）时写成 `-p=<文本>`，
  实测这样不会被当成选项。
- 没有钱数，cost_usd 留空。

## 权限：全部走每条任务自己的 --settings 文件

文件写在任务目录 task_<n>.settings.json，只对这一次会话生效、不落盘到
~/.gemini（这里绝不碰 ~/.gemini 下的文件）。规则格式 action(target)，
三张表 deny / ask / allow，Deny > Ask > Allow。

- 总是 deny：sudo、rm -rf、curl、wget；写 .git/、~/.ssh、~/.gemini、
  ~/.codex、~/.claude、~/.config；读 ~/.ssh、~/.config/agent_mcp。
- readonly（默认）：再 deny write_file(*)。实测 write_file 和 edit_file
  两个工具都被拦（"Matches user-configured deny rule"）。
- acceptEdits：allow write_file(<cwd>)，并传 --mode accept-edits。实测 allow 管不住
  cwd 以外的写入（accept-edits 和默认模式下 agy 都能写别的目录），所以另外把 cwd
  每一级祖先目录里除了通往 cwd 那一项之外的其他项逐个 deny write_file（加 cwd/.git，
  已被总是 deny 盖住的不重复列；上限 600 条，超了按「项少的级别先整级 deny」取，没
  deny 到的目录 / 项数 / 例子写进 job 的 warnings，不静默截断。默认 cwd 在
  JOBS/<id>/work，JOBS 随任务数增长，攒多了会超上限，describe 里有说明）。局限：settings 生成
  之后才新建的文件不在 deny 范围内；放行能写文件的命令（python、sh 等）就拦不住。
  公共实现是 write_scope_deny / sibling_paths，llm_router 的 agy agentic 共用。
- 两种模式下 shell 命令都只放 allowed_commands 里的（每项变成
  allow 里的 command(<项>)，前缀匹配：command(ls) 放行 `ls -la`）。
  其余命令无头模式没法批准，会被自动拒绝（「软拒绝」：退出码 0、status
  仍 SUCCESS，response 可能为空，stderr 有 auto-denied 一行）。
  注意：放进来的命令本身能不能写文件，settings 管不了——readonly 下别放
  python / sh 这类能写文件的命令。
- `--mode auto` 在本机不可用（AppArmor 限制 userns，会回落并警告），
  `--mode plan` 什么也做不成，都不用；`--sandbox` 同样受 userns 限制，不用。
- bypassPermissions / danger-full-access / full-auto /
  dangerously-skip-permissions 不收，永远不传 --dangerously-skip-permissions。

## 写沙箱（tools/agy_sandbox.py，Landlock）

agy 一律经 agy_sandbox.build 启动：HOME 换成槽位假 HOME（真实 ~/.cache/agy_sandbox/slot-N/home），
Landlock 只放行假 HOME 的 .gemini/antigravity-cli、.gemini/config、单任务临时目录，acceptEdits 再加 cwd。
令牌等原件是只读软链。沙箱没装上（槽位拿不到、状态根不合格、Landlock 不可用、放行路径不存在）
→ status=sandbox_init_failed，不重试、不降级。acceptEdits 时 cwd 里是真 .git 目录会被拒
（改用 git worktree / --separate-git-dir）。跑完审计原件和 cwd 祖先目录，有变化任务记 error。
下面 --settings 的 deny 规则保留为工具层软限制。

## 用法

    from tools import agbatch

    agbatch.describe()
    j = agbatch.submit(["任务一", "任务二"])
    agbatch.wait(j["job_id"])
    agbatch.cancel(j["job_id"])
"""

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

from . import agy_sandbox
from .cbatch import _child_env, _now, _pid_alive, _settle
from .cxbatch import _WANTS_WRITE, _mask
from .zcode_tool import UnsafeWorkdirError, check_workdir

ROOT = Path(__file__).resolve().parents[1]

JOBS = Path(os.environ.get("AGBATCH_HOME")
            or Path.home() / ".agy-batch" / "jobs")

# systemd 起的 MCP 服务 PATH 里没有 ~/.local/bin
AGY_BIN = (os.environ.get("AGBATCH_AGY") or shutil.which("agy")
           or str(Path.home() / ".local" / "bin" / "agy"))

MAX_TASKS = 10
MAX_CONCURRENCY = 5
TASK_TIMEOUT = 600
# 子进程超时比 --print-timeout 多给几秒，让 agy 自己先收尾、吐出 result
KILL_GRACE = 5
MAX_OUTPUT = 100_000
PREVIEW = 500
MAX_DENIED = 20

PERMISSION_MODES = ("readonly", "acceptEdits")
_REFUSED_MODES = ("bypassPermissions", "danger-full-access", "full-auto",
                  "dangerously-skip-permissions", "auto", "plan")

EFFORTS = ("low", "medium", "high", "xhigh", "max")
EFFORT_ALIASES = {"低": "low", "中": "medium", "高": "high", "极高": "xhigh",
                  "最高": "max"}
DEFAULT_EFFORT = "medium"

_MODEL_RE = re.compile(r"^[A-Za-z0-9_.:\-]+$")

HOME = str(Path.home())
ALWAYS_DENY = [
    "command(sudo)",
    "command(rm -rf)",
    "command(regex:curl .*)",
    "command(regex:wget .*)",
    "write_file(.git/)",
    f"write_file({HOME}/.ssh)",
    f"write_file({HOME}/.gemini)",
    f"write_file({HOME}/.codex)",
    f"write_file({HOME}/.claude)",
    f"write_file({HOME}/.config)",
    f"read_file({HOME}/.ssh)",
    f"read_file({HOME}/.config/agent_mcp)",
]

# 只写环境交代，不放任何 key。{timeout} 换成这批的单条秒数。
PREAMBLE = """这是批量任务里的一条，没有人在旁边看着，也没法回答你的问题。

1. 同一件事失败两次就停下来报告：失败在哪一步、报的什么错、本来想做什么。
2. 单条任务有时间上限（{timeout} 秒），超时会被直接杀掉。输出很长时先停下来说明。
3. 没让你改文件的任务就别改，只报告。默认是只读：写文件会被拒绝；要改文件，
   调用方得传 permission_mode=acceptEdits（只能写工作目录，系统级沙箱会拒掉工作
   目录以外的写入）。
4. 没有人能批准。shell 命令默认全部被拒，被拒了就换不用命令的办法或直接说明，
   不要换个说法反复重试。
5. 最后一段回复就是这条任务的结果，写清楚结论。"""

_DENIED_RE = re.compile(r"auto-denied|auto denied", re.I)
_PERM_ERR_RE = re.compile(r"permission check failed|Permission denied", re.I)


class AGBatchError(Exception):
    """参数不对，或者任务不存在。"""


# ----------------------------------------------------------------------
# 参数


def _check_model(model):
    """None / 空串表示不传 --model。别的必须是模型名样子（slug 自带档位）。"""
    if model is None or (isinstance(model, str) and not model.strip()):
        return None
    m = str(model).strip()
    if not _MODEL_RE.match(m) or len(m) > 80:
        raise AGBatchError(f"model 要是模型 slug（字母数字、. _ : -），收到：{model!r}")
    return m


def _norm_effort(v):
    """推理强度。None 或空串表示不传 --effort。"""
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    k = EFFORT_ALIASES.get(str(v).strip(), str(v).strip().lower())
    if k not in EFFORTS:
        raise AGBatchError(
            f"effort 只能是 {' / '.join(EFFORTS)}"
            f"（或中文 {' / '.join(EFFORT_ALIASES)}），"
            f"None 或空串表示不传，收到：{v!r}")
    return k


def _check_perm(permission_mode):
    if permission_mode in _REFUSED_MODES:
        raise AGBatchError(
            f"不收 {permission_mode}：批量任务没人看着，不能放开全部权限"
            "（永远不传 --dangerously-skip-permissions）；--mode auto 在本机受 AppArmor "
            "限制不可用，plan 模式什么也做不成。要改文件用 permission_mode='acceptEdits'"
            "（写范围是工作目录，靠 deny 其他项限制），要跑命令用 allowed_commands 逐条放行")
    if permission_mode is not None and permission_mode not in PERMISSION_MODES:
        raise AGBatchError(
            f"permission_mode 只能是 {' / '.join(PERMISSION_MODES)}，"
            f"不传等于 readonly，收到：{permission_mode!r}")
    return permission_mode or "readonly"


def _check_commands(xs):
    if xs is None:
        return []
    if isinstance(xs, str) or not isinstance(xs, (list, tuple)):
        raise AGBatchError(f"allowed_commands 要是字符串列表，收到：{xs!r}")
    out = []
    for x in xs:
        if not isinstance(x, str) or not x.strip():
            raise AGBatchError(f"allowed_commands 每项要是非空字符串，收到：{x!r}")
        x = x.strip()
        if "\n" in x or "\r" in x or len(x) > 200:
            raise AGBatchError(f"allowed_commands 每项要单行、不超过 200 字：{x[:60]!r}")
        if x not in out:
            out.append(x)
    return out


def _precheck(items, perm: str) -> list:
    if perm != "readonly":
        return []
    out = []
    for i, it in enumerate(items, 1):
        if _WANTS_WRITE.search(it["prompt"]):
            out.append(
                f"第 {i} 条看着要写文件，但权限是 readonly（deny write_file(*)）。"
                f"要改文件传 permission_mode='acceptEdits'，否则会在写入时被拒")
    return out


SIBLING_CAP = 600
SCOPE_WARN = "写范围："    # 写范围没限满的 warning 都以此开头，_run_one 用它替换旧的那条


def _always_denied_dirs() -> list:
    """ALWAYS_DENY 里绝对路径的 write_file 目标（~/.ssh、~/.gemini 等）。"""
    out = []
    for r in ALWAYS_DENY:
        m = re.fullmatch(r"write_file\((/.*)\)", r)
        if m:
            out.append(Path(m.group(1)))
    return out


def write_scope(cwd, cap: int = None, top=None) -> dict:
    """算「只写 cwd」要逐项 deny 的路径。

    实测（见模块说明 / llm_router._agy_settings）：write_file 按路径分量前缀匹配，deny 会盖掉 allow，
    所以没法「deny 父目录再 allow cwd」，只能把 cwd 每一级祖先目录里不在通往 cwd 那条路上的项逐个 deny。
    合并：已经被 ALWAYS_DENY 盖住的项（~/.ssh、~/.gemini…）不再重复列；兄弟目录只列一条，里面的不展开。
    超过 cap 时按「项少的那一级先整级收进来」取：/、~ 这类项少、覆盖面大的级别总能完整 deny，
    超出的那一级（典型是 JOBS，随任务数增长）只 deny 前面一部分，其余记进 uncovered。
    top：只往上看到这一级为止（测试用，内容可控）；默认一直到 /。
    返回 {"paths": [...], "total": 要 deny 的总数, "cap": cap,
          "uncovered": [{"dir": 祖先目录, "count": 没 deny 的项数, "sample": [前几项名字]}]}。
    局限：settings 生成之后才新建的文件不在 deny 范围内；放行能写文件的命令（python、sh 等）也拦不住。"""
    cap = SIBLING_CAP if cap is None else cap
    cwd = Path(cwd).resolve()
    top = Path(top).resolve() if top is not None else None
    covered = _always_denied_dirs()
    levels = []         # [(祖先目录, [要 deny 的名字])]，从近到远
    for parent, keep in zip(cwd.parents, [cwd] + list(cwd.parents)):
        try:
            names = sorted(os.listdir(parent))
        except OSError:
            names = []
        names = [n for n in names if n != keep.name
                 and not any(c == parent / n or c in (parent / n).parents for c in covered)]
        levels.append((parent, names))
        if top is not None and parent == top:
            break
    total = sum(len(ns) for _, ns in levels)
    left = cap
    take = {}
    for i in sorted(range(len(levels)), key=lambda i: (len(levels[i][1]), i)):
        take[i] = min(left, len(levels[i][1]))
        left -= take[i]
    paths, uncovered = [], []
    for i, (parent, names) in enumerate(levels):   # 输出仍按从近到远
        paths += [str(parent / n) for n in names[:take[i]]]
        rest = names[take[i]:]
        if rest:
            uncovered.append({"dir": str(parent), "count": len(rest), "sample": rest[:5]})
    return {"paths": paths, "total": total, "cap": cap, "uncovered": uncovered}


def sibling_paths(cwd, cap: int = None, top=None) -> tuple:
    """write_scope 的简写：返回 (要 deny 的路径列表, 总数)。"""
    s = write_scope(cwd, cap, top)
    return s["paths"], s["total"]


def scope_warning(s: dict):
    """write_scope 的结果没限满时的 warning 文本，限满了返回 None。"""
    if not s["uncovered"]:
        return None
    miss = sum(u["count"] for u in s["uncovered"])
    parts = []
    for u in s["uncovered"]:
        more = "…" if u["count"] > len(u["sample"]) else ""
        parts.append(f"{u['dir']} 里 {u['count']} 项（如 {'、'.join(u['sample'])}{more}）")
    return (f"{SCOPE_WARN}cwd 的祖先目录里共 {s['total']} 项要 deny，超过上限 {s['cap']}，"
            f"有 {miss} 项没有 deny，agy 仍可能写到这些地方：" + "；".join(parts)
            + "。项少的级别已优先整级 deny")


def write_scope_deny(cwd, warns: list = None, cap: int = None, top=None) -> list:
    """限制只写 cwd 的 deny 规则：cwd/.git 加祖先目录里的其他项。超过上限时不静默截断，往 warns 里记一条。"""
    root = Path(cwd).resolve()
    s = write_scope(root, cap, top)
    w = scope_warning(s)
    if w and warns is not None:
        warns.append(w)
    return [f"write_file({root / '.git'})"] + [f"write_file({p})" for p in s["paths"]]


def _settings(o: dict, cwd: str, warns: list = None) -> dict:
    """这一条的 --settings 内容。warns：有限制没做满时往里记警告。"""
    deny = list(ALWAYS_DENY)
    allow = []
    if o["permission_mode"] == "acceptEdits":
        deny += write_scope_deny(cwd, warns)
        allow.append(f"write_file({Path(cwd).resolve()})")
    else:
        deny.append("write_file(*)")
    allow += [f"command({c})" for c in o.get("allowed_commands") or []]
    return {"permissions": {"deny": deny, "ask": [], "allow": allow}}


def _full_prompt(o: dict, prompt: str) -> str:
    if o.get("preamble", True):
        return PREAMBLE.format(timeout=o["timeout"]) + "\n\n---\n\n" + prompt
    return prompt


def _command(d: dict, t: dict, settings_path: str, resume: str = None) -> list:
    o = d["options"]
    prompt = _full_prompt(o, t["prompt"])
    # 以 - 开头的提示词写成 -p=<文本>，实测不会被当成选项
    cmd = [AGY_BIN] + ([f"-p={prompt}"] if prompt.startswith("-") else ["-p", prompt])
    cmd += ["--output-format", "stream-json",
            "--print-timeout", f"{o['timeout']}s",
            "--settings", settings_path]
    if o["permission_mode"] == "acceptEdits":
        cmd += ["--mode", "accept-edits"]
    model = t.get("model") or o.get("model")
    if model:
        cmd += ["--model", model]
    effort = t["effort"] if "effort" in t else o.get("effort")
    if effort:
        cmd += ["--effort", effort]
    if resume:
        cmd += ["--conversation", resume]
    return cmd


def _show_cmd(cmd: list) -> list:
    out = []
    for a in cmd:
        a = _mask(a)
        if len(a) > 300:
            a = a[:300] + f"…（共 {len(a)} 字）"
        out.append(a)
    return out


def _agy_exe():
    return shutil.which(AGY_BIN) or (AGY_BIN if Path(AGY_BIN).is_file() else None)


def _version() -> str:
    # 也在沙箱槽位里起：agy 每次启动都想原地写令牌，不经沙箱会改到真实 ~/.gemini（审计也会误报）
    try:
        p = agy_sandbox.run_readonly([AGY_BIN, "--version"], timeout=5, base_env=_child_env())
        return (p.stdout or p.stderr).strip().splitlines()[0][:80] if (p.stdout or p.stderr).strip() \
            else f"读不到（退出码 {p.returncode}）"
    except agy_sandbox.SandboxInitError as e:
        return f"读不到（沙箱起不来：{str(e)[:120]}）"
    except (OSError, subprocess.SubprocessError) as e:
        return f"读不到（{type(e).__name__}）"


def _models():
    """`agy models` 的 slug 列表；读不到返回 None。"""
    try:
        p = agy_sandbox.run_readonly([AGY_BIN, "models"], timeout=10, base_env=_child_env())
    except (OSError, subprocess.SubprocessError, agy_sandbox.SandboxInitError):
        return None
    if p.returncode != 0:
        return None
    out = []
    for line in p.stdout.splitlines():
        if "\t" not in line:
            continue
        slug = line.split("\t", 1)[0].strip()
        if _MODEL_RE.match(slug) and slug not in out:
            out.append(slug)
    return out or None


# ----------------------------------------------------------------------
# job.json 读写


def _job_dir(job_id: str) -> Path:
    return JOBS / job_id


def _load(job_id: str) -> dict:
    f = _job_dir(job_id) / "job.json"
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise AGBatchError(f"没有这个任务：{job_id}") from None


def _save(d: dict) -> None:
    f = _job_dir(d["id"]) / "job.json"
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, f)


# ----------------------------------------------------------------------
# 对外接口


def submit(tasks, name: str = "", model: str = None, cwd: str = None,
           timeout: int = TASK_TIMEOUT, concurrency: int = 1,
           mode: str = "isolated", permission_mode: str = None,
           allowed_commands: list = None, preamble: bool = True,
           effort: str = DEFAULT_EFFORT) -> dict:
    """提交一批任务，立刻返回，不等跑完。

    tasks：提示词列表，或 {prompt, model, effort} 字典列表（上限 10 条）。
        model / effort 缺省跟这批的一样；effort 显式给 None 或空串表示这条不传。
    model：传给 --model（agy models 列出的 slug，自带档位）。不传用 agy 默认。
    cwd：不传用任务目录下的空目录 work/。传了按 check_workdir 校验。
    timeout：单条秒数上限，同时传 --print-timeout，子进程再多给几秒后杀进程组。
    concurrency：isolated 模式下同时跑几条（1~5）。share 一律顺序。
    mode：isolated 各条独立；share 后一条用 --conversation 接前一条，
        前一条失败就开新会话。
    permission_mode：readonly（默认，deny write_file(*)）或 acceptEdits
        （allow write_file(cwd) + --mode accept-edits）。不收 bypass 一类。
    allowed_commands：放行的 shell 命令前缀列表，每项变成 command(<项>)。
        不传则命令全部被拒。
    preamble：把 PREAMBLE（批量环境交代）拼在提示词前面。
    effort：--effort，默认 medium；None 或空串不传。也收 低/中/高/极高。

    返回 {"job_id", "status", "tasks", "dir", "permission_mode", "warnings"}。
    """
    default_model = _check_model(model)
    job_effort = _norm_effort(effort)
    perm = _check_perm(permission_mode)
    commands = _check_commands(allowed_commands)
    if isinstance(tasks, (str, dict)) or tasks is None:
        tasks = [tasks] if tasks else []
    items = []
    for t in tasks:
        if isinstance(t, str) and t.strip():
            items.append({"prompt": t, "model": default_model, "effort": job_effort})
        elif isinstance(t, dict) and str(t.get("prompt") or "").strip():
            items.append({
                "prompt": t["prompt"],
                "model": _check_model(t["model"]) if t.get("model") else default_model,
                "effort": _norm_effort(t["effort"]) if "effort" in t else job_effort,
            })
        else:
            raise AGBatchError(f"任务要是非空字符串或含 prompt 的字典，收到：{t!r}")
    if not items:
        raise AGBatchError("一条任务都没有")
    if len(items) > MAX_TASKS:
        raise AGBatchError(f"一次最多 {MAX_TASKS} 条，这次给了 {len(items)} 条。")
    if mode not in ("share", "isolated"):
        raise AGBatchError(f"mode 只能是 share 或 isolated，收到：{mode}")
    try:
        concurrency = int(concurrency)
        timeout = int(timeout)
    except (TypeError, ValueError):
        raise AGBatchError("concurrency / timeout 要是整数") from None
    if not 1 <= concurrency <= MAX_CONCURRENCY:
        raise AGBatchError(f"concurrency 要在 1~{MAX_CONCURRENCY}，收到：{concurrency}")
    if timeout < 1:
        raise AGBatchError("timeout 要大于 0")
    if _agy_exe() is None:
        raise AGBatchError(f"找不到 {AGY_BIN}，Antigravity CLI 装了吗？"
                           "（可用 AGBATCH_AGY 指定路径）")
    warnings = _precheck(items, perm)
    if cwd:
        try:
            cwd = check_workdir(cwd)
        except UnsafeWorkdirError as e:
            raise AGBatchError(f"cwd 不能用：{e}") from None
        g = Path(cwd) / ".git"
        if perm == "acceptEdits" and g.is_dir() and not g.is_symlink():
            warnings.append(f"cwd 里是真 .git 目录（{g}）：acceptEdits 会被写沙箱拒绝启动（sandbox_init_failed），"
                            "改用 git worktree 或 --separate-git-dir 让 cwd/.git 只是指针文件")

    now = datetime.now()
    job_id = now.strftime("%Y%m%d-%H%M%S-") + f"{now.microsecond // 1000:03d}" \
        + uuid.uuid4().hex[:4]
    jd = _job_dir(job_id)
    jd.mkdir(parents=True)
    if not cwd:
        (jd / "work").mkdir()
        cwd = str(jd / "work")
    if perm == "acceptEdits":
        # 提交时就算一遍，没限满的话 submit 的返回和 status 里马上看得到
        w = scope_warning(write_scope(cwd))
        if w:
            warnings.append(w)

    d = {
        "id": job_id, "name": name, "mode": mode, "cwd": cwd,
        "status": "queued", "created": _now(), "started": None,
        "finished": None, "pid": None,
        "options": {"model": default_model, "timeout": timeout,
                    "concurrency": concurrency, "permission_mode": perm,
                    "allowed_commands": commands,
                    "preamble": bool(preamble), "effort": job_effort},
        "warnings": warnings, "cmd": None,
        "tasks": [dict(it, status="pending", output="", error="", session_id=None,
                       seconds=None, tokens=None, cost_usd=None, rc=None,
                       stderr="", denied=[], tool_steps=0, agy_status=None,
                       cmd=None) for it in items],
    }
    # 展示用：提示词用占位符；有 preamble 时不把整段 preamble 拼进来（会把占位符挤到 300 字截断之后）
    shown = dict(d, options=dict(d["options"], preamble=False))
    d["cmd"] = _show_cmd(_command(
        shown, {"prompt": "<前置说明>\n\n---\n\n<提示词>" if preamble else "<提示词>",
                "model": default_model, "effort": job_effort},
        str(jd / "task_<n>.settings.json")))
    _save(d)

    subprocess.run([sys.executable, "-m", "tools.agbatch", "_detach", job_id],
                   cwd=str(ROOT), stdin=subprocess.DEVNULL, check=True,
                   env=dict(os.environ, AGBATCH_HOME=str(JOBS), AGBATCH_AGY=AGY_BIN))
    return {"job_id": job_id, "status": "queued", "tasks": len(items),
            "dir": str(jd), "permission_mode": perm, "warnings": warnings}


def status(job_id: str, full: bool = False) -> dict:
    """查一个任务的进度和输出。full=False 时每条输出截断到 500 字。"""
    d = _settle(_load(job_id))
    done = sum(t["status"] not in ("pending", "running") for t in d["tasks"])
    d["progress"] = f"{done}/{len(d['tasks'])}"
    if not full:
        for t in d["tasks"]:
            out = t.get("output") or ""
            if len(out) > PREVIEW:
                t["output"] = out[:PREVIEW] + f"…（还有 {len(out) - PREVIEW} 字）"
    return d


def wait(job_id: str, timeout: int = 300, every: int = 5) -> dict:
    """等一个任务跑完。超时返回当前状态，不报错。"""
    deadline = time.time() + timeout
    while True:
        d = status(job_id)
        if d["status"] not in ("queued", "running"):
            return d
        if time.time() >= deadline:
            d["_note"] = f"等了 {timeout} 秒还在跑，这是中途状态"
            return d
        time.sleep(every)


def jobs(limit: int = 10) -> list:
    """最近的任务（新的在前），每个只给概要。"""
    if not JOBS.is_dir():
        return []
    out = []
    for jd in sorted(JOBS.iterdir(), reverse=True):
        if not (jd / "job.json").is_file():
            continue
        d = _settle(_load(jd.name))
        done = sum(t["status"] not in ("pending", "running") for t in d["tasks"])
        out.append({"id": d["id"], "name": d["name"], "status": d["status"],
                    "progress": f"{done}/{len(d['tasks'])}", "created": d["created"]})
        if len(out) >= limit:
            break
    return out


def _killpg(pid) -> None:
    try:
        os.killpg(int(pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError, TypeError, ValueError):
        pass


def cancel(job_id: str) -> dict:
    """取消：杀掉执行器和每条正在跑的 agy（按记下的进程组），没跑的标成 cancelled。"""
    d = _load(job_id)
    if d["status"] not in ("queued", "running"):
        return {"job_id": job_id, "status": d["status"], "note": "已经结束了"}
    if not d.get("pid"):
        raise AGBatchError("执行器还没起来，过几秒再取消")
    jd = _job_dir(job_id)
    (jd / "cancel").touch()
    for f in jd.glob("task_*.pid"):
        try:
            _killpg(f.read_text().strip())
        except OSError:
            pass
    try:
        os.killpg(d["pid"], signal.SIGTERM)
    except (ProcessLookupError, TypeError):
        pass
    for _ in range(20):
        if not _pid_alive(d["pid"]):
            break
        time.sleep(0.1)
    # 执行器退出前可能刚起了新的一条
    for f in jd.glob("task_*.pid"):
        try:
            _killpg(f.read_text().strip())
        except OSError:
            pass
    d = _load(job_id)
    d["status"] = "cancelled"
    d["finished"] = _now()
    for t in d["tasks"]:
        if t["status"] in ("pending", "running"):
            t["status"] = "cancelled"
    _save(d)
    return {"job_id": job_id, "status": "cancelled"}


def describe() -> str:
    exe = _agy_exe()
    lines = [f"执行端：{exe or f'找不到 {AGY_BIN}'}"]
    if exe:
        lines.append(f"版本：{_version()}")
    lines.append(f"任务目录：{JOBS}")
    models = _models() if exe else None
    if models:
        lines.append("agy models 列出的模型（slug 自带档位）：" + "、".join(models)
                     + "（不传 model 用 agy 自己的默认）")
    else:
        lines.append("模型列表读不到（agy models 失败或超时）。不传 model 就用 agy 自己的默认。")
    js = jobs(5)
    lines.append(f"最近 {len(js)} 个任务" if js else "还没有任务")
    for j in js:
        lines.append(f"  {j['id']}  {j['status']:10} {j['progress']:6} {j['name'][:30]}")
    lines += [
        "",
        "写沙箱（硬边界，tools/agy_sandbox.py + landlock_exec，子进程继承、撤不掉）：",
        f"  agy 的 HOME 换成槽位假 HOME（{agy_sandbox.state_parent()}/slot-N/home，{agy_sandbox.slot_count()} 个槽位"
        "长期复用；独立任务拿空闲槽位，share 续接回原槽位）；可写的只有假 HOME 的 .gemini/antigravity-cli、",
        "  .gemini/config 和单任务临时目录（TMPDIR / PIP_CACHE_DIR / XDG_CACHE_HOME 指向它），acceptEdits 再加 cwd。",
        "  令牌、installation_id、builtin、jetski_state.pbtxt 是指向真实 ~/.gemini 的只读软链，不拷贝。",
        "  放行命令时另加 /dev/ptmx、/dev/pts（建终端用）。沙箱会话和你交互式 agy 的会话互不可见。",
        "  沙箱没装上 → status=sandbox_init_failed，不重试、不降到弱权限。",
        "  acceptEdits：cwd 里是真 .git 目录会被拒（Landlock 没法放行 cwd 又单独排除 .git）——用 git worktree，",
        "    或 git init --separate-git-dir=<cwd 外的目录>，让 cwd/.git 只是指针文件；指针跑前跑后都核对。",
        "  跑完（成功 / 失败 / 超时）审计：真实 ~/.gemini 原件哈希和修改时间、cwd 祖先目录、.git 指针；有变化记 error。",
        "  堵不住：chmod/chown 等元数据修改、经本机服务代写、读（不限制）、放行 /dev/pts 后写别的终端。",
        "",
        "权限（工具层软限制，每条任务各自的 --settings 文件 task_<n>.settings.json，不改 ~/.gemini）：",
        "  总是 deny：sudo、rm -rf、curl、wget；写 .git/ ~/.ssh ~/.gemini ~/.codex ~/.claude ~/.config；"
        "读 ~/.ssh ~/.config/agent_mcp",
        "  不传 / readonly   再 deny write_file(*)（实测 write_file / edit_file 都被拦）",
        "  acceptEdits       allow write_file(<cwd>)，加 --mode accept-edits；allow 管不住 cwd 以外，",
        "    所以逐项 deny write_file：cwd/.git 和 cwd 每级祖先目录里的其他项（实测 deny 会盖掉 allow，",
        "    没法 deny 父目录再 allow cwd，只能逐项；已被上面「总是 deny」盖住的不重复列）。",
        f"    上限 {SIBLING_CAP} 条：超了按「项少的级别先整级 deny」取，没 deny 到的目录、项数和例子写进",
        "    job 的 warnings（submit 返回和 status 都看得到），不静默截断。",
        f"    注意：不传 cwd 时工作目录是 {JOBS}/<id>/work，{JOBS} 里每个历史任务一项，任务攒多了",
        "    这一级会超上限，别的任务目录就有一部分没 deny；~ 下的项也算在内。在意的话传自己的 cwd，",
        "    或清理旧任务目录。",
        "    局限：settings 生成之后才新建的文件不在 deny 范围内（2026-12-08 真跑：在 cwd 上一级新建文件能写成功，",
        "    write_file 规则又不认通配 / regex，补不上）；放行能写文件的命令（python、sh 等）也拦不住——",
        "    这两类现在由上面的 Landlock 写沙箱兜住。",
        "  shell 命令默认全拒（无头模式没法批准，会自动拒绝：退出码 0 但 response 可能为空）；",
        "    要放命令用 allowed_commands=[\"ls\", \"git status\"]，每项变成 command(<项>)，前缀匹配。",
        "    放进来的命令自己能写文件的话 settings 拦不住，readonly 下别放 python / sh 之类。",
        "  --mode auto 不用：本机 AppArmor 限制 userns，会回落并警告；--mode plan 什么也做不成；",
        "    --sandbox 同样受限不用。bypassPermissions / danger-full-access / full-auto 不收，",
        "    永远不传 --dangerously-skip-permissions。",
        "",
        "推理强度 effort（--effort）：low / medium / high / xhigh / max，也收 低/中/高/极高/最高；"
        "默认 medium。",
        "  None 或空串 = 不传。单条可在任务字典里覆盖。",
        "",
        "mode=share 用 --conversation 接上一条（上一条失败就开新会话）。"
        "isolated 可用 concurrency（1~5）。",
        "每条的原始事件流在任务目录 task_<n>.raw.jsonl / task_<n>.stderr.log。",
        "被拒的操作记在每条的 denied 里；response 为空算 error（没有输出）。",
        "agy 不给钱数，cost_usd 留空。",
    ]
    return "\n".join(lines)


# ----------------------------------------------------------------------
# 执行器（在后台进程里跑）


def _err_text(e) -> str:
    if isinstance(e, dict):
        e = e.get("message") or e.get("error") or json.dumps(e, ensure_ascii=False)
    return _mask(str(e or ""))[:500]


def _payload(e: dict, key: str) -> dict:
    v = e.get(key)
    return v if isinstance(v, dict) else e


def _parse(stdout: str) -> dict:
    """NDJSON → {response, status, session_id, tokens, error, tool_steps, denied, has_result}。"""
    r = {"response": "", "status": None, "session_id": None, "tokens": None,
         "error": "", "tool_steps": 0, "denied": [], "has_result": False}
    steps = set()
    for line in stdout.splitlines():
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(e, dict):
            continue
        typ = e.get("event") or e.get("type")
        if typ == "init":
            p = _payload(e, "init")
            r["session_id"] = r["session_id"] or e.get("conversation_id") \
                or p.get("conversation_id")
        elif typ == "step_update":
            p = _payload(e, "step_update")
            r["session_id"] = r["session_id"] or p.get("conversation_id")
            if p.get("step_type") == "tool":
                steps.add(p.get("step_index", len(steps)))
                if p.get("state") == "ERROR":
                    err = (p.get("tool_info") or {}).get("error") or {}
                    msg = _err_text(err)
                    if _PERM_ERR_RE.search(msg):
                        r["denied"].append(msg.splitlines()[0][:300])
        elif typ == "result":
            p = _payload(e, "result")
            r["has_result"] = True
            r["status"] = p.get("status")
            r["response"] = p.get("response") or ""
            r["session_id"] = p.get("conversation_id") or r["session_id"]
            if p.get("error"):
                r["error"] = _err_text(p["error"])
            u = p.get("usage")
            if isinstance(u, dict):
                r["tokens"] = {"input": u.get("input_tokens") or 0,
                               "output": u.get("output_tokens") or 0,
                               "thinking": u.get("thinking_tokens") or 0,
                               "cache_read": u.get("cache_read_tokens") or 0}
            for a in p.get("denied_actions") or []:
                if isinstance(a, dict):
                    s = "denied_actions: " + json.dumps(a, ensure_ascii=False)
                    r["denied"].append(s[:300])
    r["tool_steps"] = len(steps)
    return r


def _denied_from_stderr(err: str) -> list:
    return [_mask(line.strip())[:300] for line in (err or "").splitlines()
            if _DENIED_RE.search(line)]


def _run_one(d: dict, t: dict, resume: str = None, n: int = 1) -> None:
    """跑一条，结果写回 t。不抛异常。"""
    jd = _job_dir(d["id"])
    o = d["options"]
    sfile = jd / f"task_{n}.settings.json"
    warns = []
    sfile.write_text(json.dumps(_settings(o, d["cwd"], warns), ensure_ascii=False, indent=2),
                     encoding="utf-8")
    # 写范围的 warning 只留最新一条（提交时算过一次，跑的时候目录内容可能又变了）
    if any(w.startswith(SCOPE_WARN) for w in warns):
        d["warnings"][:] = [w for w in d["warnings"] if not w.startswith(SCOPE_WARN)]
    for w in warns:
        if w not in d["warnings"]:
            d["warnings"].append(w)
    cmd = _command(d, t, str(sfile), resume)
    t["cmd"] = _show_cmd(cmd)

    def keep(out, err):
        for name, s in ((f"task_{n}.raw.jsonl", out), (f"task_{n}.stderr.log", err)):
            if isinstance(s, bytes):
                s = s.decode("utf-8", "replace")
            try:
                (jd / name).write_text(s or "", encoding="utf-8")
            except OSError:
                pass

    # 写沙箱：假 HOME 槽位 + Landlock（tools/agy_sandbox.py）。续接（share 模式的 --conversation）回到原槽位
    sb_mode = "workspace-write" if o["permission_mode"] == "acceptEdits" else "read-only"
    try:
        slot = agy_sandbox.acquire(resume)
    except agy_sandbox.SandboxInitError as e:
        t.update(status="sandbox_init_failed", error=f"沙箱起不来（不重试、不降级）：{_mask(str(e))}", seconds=0)
        return
    t["sandbox"] = {"mode": sb_mode, "slot": slot.name}
    # 审计跳过任务目录和 JOBS：执行器自己在里面写 job.json / pid / 日志
    before = agy_sandbox.snapshot(d["cwd"], skip_ancestors=(jd, JOBS))
    try:
        _run_sandboxed(d, t, n, cmd, slot, sb_mode, keep)
    finally:
        try:
            problems = agy_sandbox.audit(before)
        finally:
            slot.release()
        if problems:
            t["audit"] = problems
            t.update(status="error", error="沙箱审计发现问题（任务算失败）：" + "；".join(problems[:5]))


def _run_sandboxed(d, t, n, cmd, slot, sb_mode, keep) -> None:
    jd = _job_dir(d["id"])
    o = d["options"]
    t0 = time.time()
    try:
        wrapped, env = agy_sandbox.build(cmd, sb_mode, d["cwd"], slot,
                                         shell=bool(o.get("allowed_commands")), base_env=_child_env())
    except agy_sandbox.SandboxInitError as e:
        t.update(status="sandbox_init_failed", error=f"沙箱起不来（不重试、不降级）：{_mask(str(e))}", seconds=0)
        return
    try:
        p = subprocess.Popen(wrapped, cwd=d["cwd"], env=env, stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                             start_new_session=True)
    except OSError as e:
        t.update(status="error", error=f"起不来 agy：{_mask(str(e))}", seconds=0)
        return
    (jd / f"task_{n}.pid").write_text(str(p.pid))
    try:
        out, err = p.communicate(timeout=o["timeout"] + KILL_GRACE)
    except subprocess.TimeoutExpired:
        _killpg(p.pid)
        out, err = p.communicate()
        (jd / f"task_{n}.pid").unlink(missing_ok=True)
        keep(out, err)
        t.update(status="timeout", seconds=round(time.time() - t0, 1), rc=p.returncode,
                 stderr=_mask((err or "")[-500:]), denied=_denied_from_stderr(err),
                 error=f"超过 {o['timeout']} 秒，已杀掉")
        return
    (jd / f"task_{n}.pid").unlink(missing_ok=True)
    elapsed = time.time() - t0
    t["seconds"] = round(elapsed, 1)
    t["rc"] = p.returncode
    t["stderr"] = _mask((err or "").strip()[-500:])
    keep(out, err)

    parsed = _parse(out or "")
    denied = (_denied_from_stderr(err) + parsed["denied"])[:MAX_DENIED]
    text = parsed["response"]
    if len(text) > MAX_OUTPUT:
        text = text[:MAX_OUTPUT] + f"\n…（输出太长，已截断，共 {len(text)} 字）"
    t.update(output=text, session_id=parsed["session_id"], tokens=parsed["tokens"],
             tool_steps=parsed["tool_steps"], denied=denied, agy_status=parsed["status"])
    if agy_sandbox.is_init_failure(p.returncode, err):
        # 先于通用的退出码判断：沙箱没装上，agy 根本没起；不重试、不降到弱权限
        t.update(status="sandbox_init_failed",
                 error="沙箱没装上，agy 没有启动（不重试、不降级）：" + _mask(agy_sandbox.init_failure_text(err)))
        return
    if p.returncode == 0 and parsed["session_id"]:
        try:
            agy_sandbox.record(parsed["session_id"], slot)
        except (OSError, agy_sandbox.SandboxInitError):
            pass
    if p.returncode != 0:
        t.update(status="error",
                 error=(f"退出码 {p.returncode} " + (parsed["error"] or t["stderr"])).strip())
    elif parsed["status"] != "SUCCESS":
        why = parsed["error"] or ("事件流里没有 result" if not parsed["has_result"] else "")
        # agy 自己的 --print-timeout 到点收尾
        st = "timeout" if elapsed >= o["timeout"] else "error"
        t.update(status=st, error=f"agy status={parsed['status']} {why}".strip())
    elif not text.strip():
        msg = "没有输出"
        if denied:
            msg += "（有操作被拒：" + "；".join(denied[:3]) + "）"
        t.update(status="error", error=msg)
    else:
        t["status"] = "done"


def _detach(job_id: str) -> None:
    with open(_job_dir(job_id) / "runner.log", "ab") as log:
        subprocess.Popen([sys.executable, "-m", "tools.agbatch", "_run", job_id],
                         cwd=str(ROOT), stdin=subprocess.DEVNULL,
                         stdout=log, stderr=log, start_new_session=True)


def _run(job_id: str) -> None:
    jd = _job_dir(job_id)
    cancelled = lambda: (jd / "cancel").exists()   # noqa: E731

    d = _load(job_id)
    d.update(status="running", started=_now(), pid=os.getpid())
    _save(d)
    lock = threading.Lock()

    def save():
        with lock:
            if not cancelled():
                _save(d)

    def work(n, t, resume=None):
        if cancelled():
            return
        w = dict(t, status="running")
        with lock:
            t["status"] = "running"
        save()
        try:
            _run_one(d, w, resume, n)
        except Exception as e:     # 一条坏了不拖垮整批
            w.update(status="error", error=f"执行器出错：{type(e).__name__}: {_mask(str(e))}")
        with lock:
            t.clear()
            t.update(w)
        save()

    if d["mode"] == "share":
        prev = None
        for n, t in enumerate(d["tasks"], 1):
            if cancelled():
                break
            work(n, t, prev)
            prev = t["session_id"] if t["status"] == "done" else None
    else:
        q = list(enumerate(d["tasks"], 1))
        q_lock = threading.Lock()

        def worker():
            while True:
                with q_lock:
                    if not q:
                        return
                    n, t = q.pop(0)
                work(n, t)

        ths = [threading.Thread(target=worker, daemon=True)
               for _ in range(max(1, d["options"]["concurrency"]))]
        for th in ths:
            th.start()
        for th in ths:
            th.join()

    if cancelled():
        return          # cancel() 负责收尾
    d["finished"] = _now()
    st = {t["status"] for t in d["tasks"]}
    d["status"] = "done" if st == {"done"} else "partial" if "done" in st else "failed"
    _save(d)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "_run":
        _run(sys.argv[2])
    elif len(sys.argv) == 3 and sys.argv[1] == "_detach":
        _detach(sys.argv[2])
    else:
        print(describe())
