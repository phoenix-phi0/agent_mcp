# -*- coding: utf-8 -*-
"""编排的外部控制接口：每个任务节点怎么跑，由外部决定。

一次受控编排 = 过程记录 runs/<id>.json + 控制文件 runs/<id>.ctl（+ 后台日志 runs/<id>.log）。

进度只存在过程记录里。每次往下走，都把入口脚本（run.zs）从头再跑一遍：已有结果的
任务节点直接用记录里的结果（回放，不调模型），走到第一个没有结果的节点，按控制文件决定：

  1. submitted 里有这一步    → 用外部交来的结果，往下走
  2. go 里有这一步           → 用内置执行器跑（可带模型、角色卡覆盖）
  3. mode=auto，未命中 confirm_before 规则 → 按默认跑（models/roles 里的长期覆盖照样生效）
  4. 否则停下：状态 waiting，pending 里是这一步的完整请求（角色卡、模型、系统提示、提示词）

所以进程被杀、机器重启都不丢进度。暂停 = 把 mode 改回 step：正在跑的那一步跑完就停。
条件、跳转次数、遍历位置只取决于变量和各步结果，回放出来的状态和原来一样；回放时逐步
核对行号、节点名、角色、任务，对不上（脚本或输入改过）就报错，不会悄悄走偏。

注意：回放和 rewind 只管记录里的结果，agent 在 work/ 下写的文件不会跟着撤回。

接口（都返回 status() 的摘要）：
  start(workdir, entry, mode, stop_roles, models, roles)   开始，停在第一个节点（auto 则后台往下跑）
  status(run, detail)        当前状态；detail=True 带每步结果和 pending 的系统提示/提示词
  submit(run, result)        交回当前这一步的结果（外部自己执行的）
  execute(run, model, role)  用内置执行器跑当前这一步，可临时换模型/角色卡（后台）
  pause(run) / resume(run)   改 mode；resume 在停着时顺带往下跑（后台）
  configure(run, stop_roles, models, roles)   长期覆盖：某角色以后都用哪个模型 / 哪张卡
  rewind(run, step)          丢掉第 step 步及以后的结果，停在第 step 步
  abort(run)                 杀掉后台进程，状态 aborted
  list_runs(workdir)
  workfiles(run)             停在实现步骤时，拉取这一步工作目录里的文本文件
  submit_files(run, files, summary, …)   人工交代码：写进工作目录、跑 test_cmd、生成实现记录，再 submit / approve

控制文件只由这些接口函数写；后台进程只读它。
"""
import fcntl
import json
import os
import re
import signal
import subprocess
import sys
import time
import threading
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_MODES = ("step", "auto")
_CARD = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
_RULE = re.compile(r"^[\w\-·.]{1,80}\*?$")
_CTL_LOCKS = threading.local()
# 来源：viewer（查看器）、workflow_ctl（经 MCP）、mcp:<执行端>（如 mcp:muse）；
# 按人登录 / 用自己的口令调 MCP 时后面带名字：viewer:张三、workflow_ctl:张三（名字规则见 tools/trace_users.py）；
# 调用时自报的名字（MCP 的 who 参数，不核对）用 ~：workflow_ctl~张三
_ACTOR = re.compile(r"(?:(?:viewer|workflow_ctl)(?:[:~][^\W\d_][\w.\-]{0,31})?|mcp:[\w.\-]{1,64})")


class WorkflowPause(BaseException):
    """停在一个节点上等外部。继承 BaseException：不被 DSL 引擎当成普通错误包装。"""
    wf_pause = True


class ControlError(Exception):
    pass


def _stamp():
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _dump(path, data):
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    os.replace(tmp, path)


def _side(trace, ext):
    trace = Path(trace)
    return trace.with_name(trace.name[:-len(".json")] + ext)


@contextmanager
def _ctl_lock(run):
    """锁独立文件；每个线程按规范路径计数，允许同线程嵌套调用写接口。"""
    trace = Path(run)
    if not trace.is_absolute():
        trace = ROOT / trace
    trace = trace.resolve()
    if ROOT not in trace.parents or trace.parent.name != "runs" or trace.suffix != ".json" or not trace.is_file():
        raise ControlError(f"不是编排记录：{run}")
    path = _side(trace, ".ctl.lock")
    held = getattr(_CTL_LOCKS, "held", None)
    if held is None:
        held = _CTL_LOCKS.held = {}
    if path in held:
        held[path] += 1
        try:
            yield
        finally:
            held[path] -= 1
        return
    # 不同线程分别 open，flock 因而会互斥；不能共享同一个文件描述符。
    with path.open("a") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        held[path] = 1
        try:
            yield
        finally:
            del held[path]
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def _rules(cfg, which):
    if which in ("before", "confirm_before"):
        return cfg.get("confirm_before", cfg.get("stop_roles", []))
    return cfg.get("confirm_after", [])


def _match(rules, names):
    for rule in rules:
        if any(name is not None and (name == rule or
               (rule.endswith("*") and name.startswith(rule[:-1]))) for name in names):
            return rule
    return None


def _external(workdir, role):
    """这张卡是不是外部执行者：返回 "human" / "muse"，不是返回 None。"""
    if not workdir or not role:
        return None
    from verbs.workflow._agents import card_executor
    return card_executor(workdir, role)


def _is_human(workdir, role):
    return _external(workdir, role) is not None


def _check_rules(rules):
    if not isinstance(rules, (list, tuple)):
        raise ControlError(f"确认规则无效：{rules!r}")
    for rule in rules:
        if not isinstance(rule, str) or (rule != "*" and not _RULE.fullmatch(rule)):
            raise ControlError(f"确认规则无效：{rule!r}")


def _check_max_attempts(max_attempts):
    if max_attempts is not None and (type(max_attempts) is not int or not 1 <= max_attempts <= 50):
        raise ControlError(f"max_attempts 无效：{max_attempts!r}")


def _before_setting(stop_roles, confirm_before):
    if stop_roles is not None and confirm_before is not None and stop_roles != confirm_before:
        raise ControlError("两个是同一个设置，只给一个")
    rules = confirm_before if confirm_before is not None else stop_roles
    if rules is not None:
        _check_rules(rules)
        return list(rules)
    return None


def _item_control(cfg, item):
    """按内容指纹找设置；item.agent 由调用方填入本步实际要使用的卡。"""
    if not item:
        return {}
    rows = cfg.get("item_controls", {}).get(item["record"], {}).get("rows", [])
    index = item["index"] - 1
    row = rows[index] if 0 <= index < len(rows) else None
    if not row or row.get("key") != item.get("key"):
        row = next((r for r in rows if r and r.get("key") == item.get("key")), None)
    if row is None:
        return {}
    return {"model": row.get("model") if "agent" not in item or row.get("agent") == item["agent"] else None,
            "confirm_before": row.get("confirm_before"), "confirm_after": row.get("confirm_after")}


class _Control:
    """交给 _workflow.run 的控制器（engine._wf_control）。"""

    def __init__(self, cfg, trace=None, rewind=None, force_step=False, orders=True):
        self.cfg = cfg
        self.force_step = force_step
        # orders=False：不理 submitted/go 里的旧指令，只回放并停下（_settle 用，免得重放上次的 execute）
        self.orders = orders
        self.path = Path(trace) if trace else None
        self.old = _load(trace) if trace else None
        self.replay = {}
        self.held = {}              # 第几步 → 最近一次等待结束后确认的结果
        self.carry = {}             # 第几步 → 以前失败或被打回的尝试（只保留，不回放结果）
        self.failed = self.carry    # 兼容旧调用方
        for e in (self.old or {}).get("events", []):
            if e.get("type") != "task" or "step" not in e:
                continue
            if rewind is not None and e["step"] >= rewind:
                continue
            if e.get("status") == "ok":
                self.replay[e["step"]] = e
            elif e.get("status") == "review":
                self.held[e["step"]] = e
            elif e.get("status") in ("error", "rejected"):
                self.carry.setdefault(e["step"], []).append(e)
        self.claimed = False

    def claim(self):
        if self.claimed:
            raise ControlError("一个入口脚本里只能有一次受控的编排执行")
        self.claimed = True

    def attach(self, trace):
        if trace.path is None:
            raise ControlError("空跑不能受外部控制")
        self.path = trace.path

    def pause(self):
        return WorkflowPause()

    def _current(self):
        f = _side(self.path, ".ctl") if self.path else None
        return _load(f) if f and f.is_file() else self.cfg

    def decide(self, req):
        self._src = {}
        out = self._decide(req)
        out["carry"] = self.carry.get(req["step"], [])
        out["failed"] = out["carry"]
        if out["action"] in ("run", "wait") and self._src:
            out["override"] = self._source(req, out)
        return out

    def _source(self, req, out):
        """这一步实际用的卡、模型和各自的来源（execute / reject / item / node / role / flow / card）。"""
        s = self._src
        go, verdict = s["go"], s["verdict"]
        role, model = out.get("role"), out.get("model")
        if not role:
            card_from = "flow"
        elif out.get("by") == "reject" and role == verdict.get("role"):
            card_from = "reject"
        elif out.get("by") == "execute" and role == go.get("role"):
            card_from = "execute"
        else:
            card_from = s["role_by"]
        if not model:
            model_from = "card"         # 卡里写的默认模型
        elif out.get("by") == "reject" and model == verdict.get("model"):
            model_from = "reject"
        elif out.get("by") == "execute" and model == go.get("model"):
            model_from = "execute"
        elif model == s["ic_model"]:
            model_from = "item"
        else:
            model_from = s["model_by"]
        return {"node": req["name"], "default_role": req["role"], "card": role or req["role"],
                "card_from": card_from, "model": model, "model_from": model_from}

    @staticmethod
    def _revised(event, revisions):
        """只补尚未应用的修订；始终保留模型最初交回的结果。"""
        existing = event.get("revisions", [])
        rev = max((r.get("rev", 0) for r in existing), default=0)
        newer = sorted((r for r in revisions if r.get("rev", 0) > rev), key=lambda r: r["rev"])
        if not newer:
            return {"result": event["result"], "revise": None}
        return {"result": newer[-1]["result"],
                "revise": {"result_model": event.get("result_model", event["result"]),
                           "revisions": existing + newer}}

    def _decide(self, req):
        k = req["step"]
        cfg = self._current()
        key = str(k)
        attempt = len(self.carry.get(k, [])) + 1
        meta = {"attempt": attempt, "max_attempts": cfg.get("max_attempts", 4),
                "notes": cfg.get("notes", {}).get(key, []), "confirm": [],
                "reason": None, "after": False, "revise": None}
        go = cfg.get("go", {}).get(key, {})
        # 优先级：当次 execute（go）> 分配清单单项（item_controls，只有模型）> 按节点 > 按角色 > 流程原值
        role_ov, role_by = _override(cfg, "roles", req["name"], req["role"])
        model_ov, model_by = _override(cfg, "models", req["name"], req["role"])
        current_role = go.get("role") or role_ov or req["role"]
        item = req.get("item")
        ic = _item_control(cfg, dict(item, agent=current_role) if item else None)
        plan = {"model": ic.get("model") or model_ov, "role": role_ov}
        self._src = {"go": go, "ic_model": ic.get("model"), "role_ov": role_ov, "role_by": role_by,
                     "model_ov": model_ov, "model_by": model_by, "verdict": {}}
        names = {req["name"], req["role"], go.get("role") or plan["role"]}

        node_confirm = req.get("confirm_node")      # 流程里节点写了「确认 之后/之前/前后」

        def after(use_role):
            if ic.get("confirm_after") is not None:
                return {"after": ic["confirm_after"], "reason": "item"}
            if node_confirm in ("after", "both"):
                return {"after": True, "reason": "node"}
            matched = _match(_rules(cfg, "after"), {req["name"], req["role"], use_role})
            return {"after": matched is not None, "reason": "rule:" + matched if matched else None}

        meta.update(after(current_role))

        def rejected_run(verdict, previous):
            use_role = verdict.get("role") or plan["role"]
            retry_ic = _item_control(cfg, dict(item, agent=use_role or req["role"]) if item else None)
            self._src.update(verdict=verdict, ic_model=retry_ic.get("model"))
            return {**meta, "action": "run", "by": "reject", "role": use_role,
                    "model": verdict.get("model") or retry_ic.get("model") or model_ov,
                    "previous": previous,
                    "attempt": len(self.carry.get(k, [])) + 1, **after(use_role)}

        old = self.replay.get(k)
        if old is not None:
            was = (old.get("line"), old.get("name"), old.get("default_role", old.get("role")), old.get("task"))
            now = (req["line"], req["name"], req["role"], req["task"])
            if was != now:
                raise ControlError(f"第 {k} 步回放对不上（脚本或输入改过？）："
                                   f"记录是 {was[1]}/{was[2]}，现在是 {now[1]}/{now[2]}")
            return {**meta, "action": "replay", "event": old,
                    "notes": old.get("notes", []), "confirm": old.get("confirm", []),
                    **self._revised(old, cfg.get("revisions", {}).get(key, []))}
        held = self.held.get(k)
        verdict = cfg.get("after", {}).get(key, {})
        if held is not None:
            held_meta = {**meta, **after(held.get("role")), "attempt": held.get("attempt", 1), "event": held}
            if self.orders and verdict.get("attempt") == held.get("attempt", 1):
                confirm = {"phase": "after", "action": verdict.get("action"),
                           "actor": verdict.get("actor", "workflow_ctl"), "at": verdict.get("at")}
                if verdict.get("action") == "approve":
                    revised = self._revised(held, cfg.get("revisions", {}).get(key, []))
                    confirm["revised"] = revised["revise"] is not None
                    return {**held_meta, "action": "release", **revised, "confirm": [confirm]}
                if verdict.get("action") == "reject":
                    note = next((n for n in reversed(meta["notes"]) if n.get("kind") == "reject"), {})
                    rejected = {**held, "status": "rejected",
                                "confirm": held.get("confirm", []) + [confirm],
                                "reject": {"text": note.get("text", ""), "actor": confirm["actor"],
                                           "at": confirm["at"], "next_role": verdict.get("role"),
                                           "next_model": verdict.get("model")}}
                    self.carry.setdefault(k, []).append(rejected)
                    del self.held[k]
                    return rejected_run(verdict, held["result"])
            return {**held_meta, "action": "hold"}
        if not self.orders:
            reason = "error" if (self.old or {}).get("status") == "error" else "interrupted"
            return {**meta, "action": "wait", **plan, "reason": reason}
        submitted = next((h for h in reversed(cfg.get("history", []))
                          if h.get("op") == "submit" and h.get("step") == k), {})
        # 交的时候记下了是哪一步（名字、行号）。记录回退后重跑，同一个步号可能已经换成别的步骤
        # （运行 20261123-090353：Muse 交给旧第 10 步「模块返工」的实现记录，被重跑出来的第 10 步「模块任务分配」拿去用了），
        # 对不上的旧结果不用，照常往下走。旧控制文件的 history 没记名字和行号，照旧只按步号。
        stale = any(submitted.get(f) is not None and submitted.get(f) != req.get(f) for f in ("name", "line"))
        if key in cfg.get("submitted", {}) and not stale:
            # submitted 继续存原结果，来源从既有 history 取，兼容旧控制文件的形状。
            actor = submitted.get("actor", "workflow_ctl")
            return {**meta, "action": "result", "result": cfg["submitted"][key], "actor": actor, "after": False,
                    "confirm": [{"phase": "before", "action": "submit", "actor": actor,
                                 "at": submitted.get("at") or _stamp()}]}
        if verdict.get("action") == "reject" and verdict.get("attempt") == attempt - 1:
            rejected = next((e for e in reversed(self.carry.get(k, [])) if e.get("status") == "rejected"), None)
            if rejected is not None:
                return rejected_run(verdict, rejected["result"])
        if key in cfg.get("go", {}):
            if "attempt" not in go or go["attempt"] == attempt:
                # 历史说明继续带进提示词；确认动作只记本次尝试新追加的说明。
                confirm = [{"phase": "before", "action": "note", "actor": n["actor"], "at": n["at"]}
                           for n in meta["notes"] if n.get("kind") == "add" and n.get("attempt") == attempt]
                return {**meta, "action": "run", "by": "execute",
                        "model": go.get("model") or plan["model"], "role": go.get("role") or plan["role"],
                        "confirm": confirm + [{"phase": "before", "action": "run", "role": go.get("role"),
                                     "model": go.get("model"), "actor": go.get("actor", "workflow_ctl"),
                                     "at": go.get("at") or _stamp()}],
                        **after(go.get("role") or plan["role"])}
        # 人的卡（model=human）、Muse 的卡（model=muse）：不调模型，一律停下等外部交结果；
        # 换了模型或换成别的卡就照常跑。reason 是 human / muse，Muse 的唤醒按这个判断
        ext = None if plan["model"] or (item and ic.get("model")) else _external(getattr(self, "workdir", None), current_role)
        if ext:
            return {**meta, "action": "wait", "reason": ext, **plan}
        matched = _match(_rules(cfg, "before"), names)
        if ic.get("confirm_before") is not None:
            if ic["confirm_before"]:
                return {**meta, "action": "wait", "reason": "item", **plan}
            return {**meta, "action": "run", "by": "auto", **plan, **after(current_role), "reason": "item"}
        if cfg.get("mode") == "step" or self.force_step:
            return {**meta, "action": "wait", "reason": "step", **plan}
        if matched is None and node_confirm in ("before", "both"):
            return {**meta, "action": "wait", "reason": "node", **plan}
        if matched is not None:
            return {**meta, "action": "wait", "reason": "rule:" + matched, **plan}
        return {**meta, "action": "run", "by": "auto", **plan, **after(go.get("role") or plan["role"])}


# ---- 内部：推进、后台进程 ----

def _advance(trace, cfg, client=None, rewind=None, force_step=False, workdir=None, orders=True, raise_errors=False):
    """从头跑一遍入口脚本，回放到第一个没结果的节点，按控制文件决定。返回记录路径。"""
    from tools.dsl import DSLEngine
    ctl = _Control(cfg, trace, rewind, force_step, orders)
    wd = Path(workdir) if workdir else Path(ctl.old["workdir"])
    kw = dict(workdir=wd, verbs_root=ROOT / "verbs", verbose=False)
    if client is not None:
        kw["client"] = client
    engine = DSLEngine(**kw)
    engine._wf_control = ctl
    ctl.workdir = wd
    try:
        # 启动时传的入口参数（vars）每次回放都带上；老的运行没有这一项，照旧不传
        engine.run_file(cfg["entry"], params=cfg.get("vars"))
    except WorkflowPause:
        pass
    except Exception:
        if raise_errors or ctl.path is None:      # 编排还没开始就错了：没有记录可看，原样抛
            raise
    if ctl.path is not None and client is None and os.environ.get("DSL_MUSE_WAKE") != "off":
        # 真跑（不是测试喂的假客户端）停在 Muse 的卡上：往 musebatch 队列投一条任务（同一步同一次只投一条），
        # 本机轮询看到就唤醒 Muse，Muse claim → 做 → set_task（见 tools/musebatch.py）。DSL_MUSE_WAKE=off 关掉
        try:
            from tools import musebatch
            musebatch.post(ctl.path)
        except Exception as e:        # 投不成不影响流程本身，记进日志，人可以手动投（python -m tools.musebatch）
            print(f"Muse 任务没投成：{e}", file=sys.stderr)
    return ctl.path


def _alive(cfg):
    pid = cfg.get("worker")
    if not pid:
        return False
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
        cmd = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return False
    state = stat.rsplit(")", 1)[-1].split()[0]
    return state != "Z" and b"workflow_ctl" in cmd


def _cant_run_here():
    """这个进程能不能起后台进程跑模型：不能就返回原因（只判断有没有 key，不读出来）。
    Muse 之类在别的环境里交结果（tools.muse_flow / musebatch），那边没有模型的 key：
    在那边起的后台进程一建引擎就退出，记录停在 running、看起来像中断。这时交给服务接手（见 pick_up）。
    WF_WORKER_HERE=1 强制本地起，=0 强制交给服务。"""
    force = os.environ.get("WF_WORKER_HERE")
    if force == "1":
        return None
    if force == "0":
        return "WF_WORKER_HERE=0"
    try:
        from tools.zhipu import ZhipuClient
        ZhipuClient()           # 引擎一建就要它：建不了，后台进程开头就会退出
    except Exception:
        return "这个进程里没有智谱的 key（建不了默认客户端）"
    return None


def _handoff(trace, why):
    """不在本进程起后台进程：记一笔「等服务接手」，服务里的 pick_up 轮询到就在服务的环境里起。"""
    with _ctl_lock(trace):
        cf = _side(trace, ".ctl")
        t = _load(trace)
        t.update(status="running", updated=_stamp())
        _dump(trace, t)
        cfg = _load(cf)
        cfg["worker"] = None
        cfg["handoff"] = {"at": _stamp(), "why": why}
        _dump(cf, cfg)
        with open(_side(trace, ".log"), "a", encoding="utf-8") as log:
            log.write(f"\n=== {_stamp()} 交给服务接手（{why}）\n")


def pick_up(workdir):
    """服务里调：把「等服务接手」的运行在本进程的环境里起后台进程。返回接手的记录路径。"""
    wd = Path(workdir)
    out = []
    for cf in sorted((wd / "runs").glob("*.ctl")):
        try:
            cfg = _load(cf)
        except (OSError, ValueError):
            continue
        if not cfg.get("handoff") or _alive(cfg):
            continue
        trace = cf.with_name(cf.name[:-len(".ctl")] + ".json")
        if not trace.is_file():
            continue
        with _ctl_lock(trace):
            cfg = _load(cf)
            if not cfg.get("handoff") or _alive(cfg):
                continue
            cfg.pop("handoff", None)
            _dump(cf, cfg)
            still = _load(trace).get("status") == "running"     # 这期间被中止、改过的不接
        if still:
            _spawn(trace, local=True)
            out.append(trace)
    return out


def pick_up_loop(workdirs, interval=3.0, stop=None):
    """服务启动时开一个后台线程跑这个（wf_mcp_server / trace_server 的 main）。"""
    import threading
    stop = stop or threading.Event()

    def loop():
        while not stop.is_set():
            for wd in workdirs:
                try:
                    pick_up(wd)
                except Exception as e:          # 轮询不能因为一份坏记录停掉
                    print(f"pick_up 出错：{type(e).__name__}: {e}", file=sys.stderr, flush=True)
            stop.wait(interval)
    th = threading.Thread(target=loop, name="wf-pick-up", daemon=True)
    th.start()
    return stop


def _spawn(trace, local=False):
    why = None if local else _cant_run_here()
    if why:
        return _handoff(trace, why)
    with _ctl_lock(trace):
        cf = _side(trace, ".ctl")
        t = _load(trace)
        t.update(status="running", updated=_stamp())
        _dump(trace, t)
        env = dict(os.environ, PYTHONPATH=str(ROOT))
        with open(_side(trace, ".log"), "a", encoding="utf-8") as log:
            log.write(f"\n=== {_stamp()} advance\n")
            log.flush()
            proc = subprocess.Popen([sys.executable, "-m", "tools.workflow_ctl", "advance", str(trace)],
                                    cwd=ROOT, env=env, stdin=subprocess.DEVNULL, stdout=log,
                                    stderr=subprocess.STDOUT, start_new_session=True)
        cfg = _load(cf)
        cfg["worker"] = proc.pid
        _dump(cf, cfg)


def _continue(trace, wait, client):
    if wait or client is not None:
        _advance(trace, _load(_side(trace, ".ctl")), client)
    else:
        _spawn(trace)


def _open(run):
    p = Path(run)
    if not p.is_absolute():
        p = ROOT / p
    p = p.resolve()
    if ROOT not in p.parents or p.parent.name != "runs" or p.suffix != ".json" or not p.is_file():
        raise ControlError(f"不是编排记录：{run}")
    cf = _side(p, ".ctl")
    if not cf.is_file():
        raise ControlError(f"这份记录不是受控编排（没有 {cf.name}）：{run}")
    return p, cf, _load(cf), _load(p)


def _wait_worker_exit(run, timeout=5.0):
    """记录已经停下等人（waiting）的那一刻，后台进程可能还在收尾、还没退出：给它一点时间退出，
    免得人刚看到「轮到你」就去交，撞上「后台还在跑」。真在跑（记录不是 waiting）就不等，照旧由 _idle 报。
    在拿控制锁之前等：后台进程收尾时也要这把锁，拿着锁等会互相卡住。"""
    try:
        _, cf, cfg, t = _open(run)
    except ControlError:
        return
    if t.get("status") != "waiting":
        return
    end = time.monotonic() + timeout
    while _alive(cfg) and time.monotonic() < end:
        time.sleep(0.05)
        try:
            cfg = _load(cf)
        except (OSError, ValueError):
            return


HANDOFF_WAIT = 60      # 交给服务接手后多久还没人接，就当服务没开轮询（操作照常进行，标记作废）


def _handoff_age(cfg):
    h = cfg.get("handoff")
    if not h:
        return None
    try:
        from datetime import datetime
        return time.time() - datetime.strptime(h.get("at", ""), "%Y-%m-%dT%H:%M:%S%z").timestamp()
    except ValueError:
        return HANDOFF_WAIT + 1


def _idle(cfg):
    if _alive(cfg):
        raise ControlError("后台还在跑，先等它停下（pause 后等当前这步跑完）或 abort")
    age = _handoff_age(cfg)
    if age is not None:
        if age < HANDOFF_WAIT:
            raise ControlError("刚交给服务接手、后台马上就起，几秒后再试")
        cfg.pop("handoff", None)        # 没人接：作废，这次操作照常（调用方会写回控制文件）


def _settle(p, cfg, t, client=None):
    """出错、被打断、中止过的记录：先回放一遍停到第一个没结果的节点，再接受 submit/execute。"""
    if t.get("status") in ("error", "interrupted", "aborted", "running") and not _alive(cfg):
        _advance(p, cfg, client, force_step=True, orders=False)
        return _load(p)
    return t


def _pending(t, step):
    pend = t.get("pending")
    if t.get("status") != "waiting" or not pend:
        raise ControlError(f"现在没有停在节点上（状态 {t.get('status')}）")
    if step is not None and int(step) != pend["step"]:
        raise ControlError(f"现在停在第 {pend['step']} 步，不是第 {step} 步")
    return pend


def _log(cfg, op, **kw):
    cfg.setdefault("history", []).append({"at": _stamp(), "op": op, **kw})


def _prune(cfg, keep_below):
    """清掉回退位置起的指令、说明、裁决及逐项设置。"""
    for key in ("submitted", "go", "notes", "after", "revisions"):
        if key in ("after", "revisions") and key not in cfg:
            continue
        cfg[key] = {k: v for k, v in cfg.get(key, {}).items() if int(k) < keep_below}

    if "item_controls" in cfg:
        cfg["item_controls"] = {record: value for record, value in cfg["item_controls"].items()
                                if value["step"] < keep_below}


def _set_item_controls(run, record, step, rows, actor="workflow_ctl"):
    """保存已绑定内容指纹的设置；与其他控制文件写操作共用锁。目前只有测试直接用它造场景。"""
    _check_actor(actor)
    # rows 是内部接口已经绑定 key/agent 的列表，不改清单结果。
    try:
        json.dumps({record: rows}, ensure_ascii=False).encode("utf-8")
    except (UnicodeEncodeError, TypeError, ValueError) as e:
        raise ControlError("逐项设置必须是有效的 UTF-8 JSON") from e
    with _ctl_lock(run):
        _, cf, cfg, _ = _open(run)
        cfg.setdefault("item_controls", {})[record] = {
            "step": step, "actor": actor, "at": _stamp(), "rows": rows}
        _log(cfg, "item_controls", record=record, step=step, actor=actor)
        _dump(cf, cfg)


def _check_note(note):
    if note is None:
        return
    if not isinstance(note, str) or not note.strip():
        raise ControlError("说明必须是非空字符串")
    if len(note) > 4000:
        raise ControlError("说明最多 4000 字")
    try:
        note.encode("utf-8")
    except UnicodeEncodeError as e:
        raise ControlError("说明必须是有效的 UTF-8 字符串") from e


def _check_actor(actor):
    if not isinstance(actor, str) or not _ACTOR.fullmatch(actor):
        raise ControlError(f"来源无效：{actor!r}")


def _check_model(model):
    if model is None:
        return None
    from tools import config
    # parse_model 对裸名字很宽容（会当别名或默认模型），外部覆盖一律要求写全「通道:提供方/模型」
    if isinstance(model, str) and model.startswith("platform:"):
        from verbs.workflow._agents import _PLATFORM
        if not _PLATFORM.fullmatch(model):
            raise ControlError(f"模型名无效：{model}（写成 platform:claude-sonnet-5-5）")
        return model
    if not isinstance(model, str) or ":" not in model or "/" not in model:
        raise ControlError(f"模型名无效：{model}（要写全，如 cli:goose/glm-5.3）")
    try:
        model.encode("utf-8")
        config.parse_model(model)
    except Exception as e:
        raise ControlError(f"模型名无效：{model}（{e}）") from e
    return model


def _check_card(card):
    if card is not None and (not isinstance(card, str) or not _CARD.fullmatch(card)):
        raise ControlError(f"角色卡名无效：{card}")
    return card


def _check_maps(models, roles, nodes=None, known_roles=()):
    """roles / models 的键可以是卡名（按角色）或流程里的节点名（按节点，只影响这个名字的节点）。
    nodes 是流程的节点名清单（拿不到时为 None）。返回 (每个键算按节点还是按角色, 警告)。"""
    by = {"roles": {}, "models": {}}
    warnings = []
    for kind, mapping, check in (("models", models, _check_model), ("roles", roles, _check_card)):
        if mapping is None:
            continue
        if not isinstance(mapping, dict):
            raise ControlError(f"{kind} 要是对象（角色名或节点名 → {'模型' if kind == 'models' else '卡'}）")
        for k, v in mapping.items():
            if not isinstance(k, str) or not k.strip() or len(k) > 80 or "\n" in k:
                raise ControlError(f"{kind} 的键无效：{k!r}（写角色卡名或节点名）")
            check(v)
            card_like = bool(_CARD.fullmatch(k))
            if nodes is not None and k in nodes:
                by[kind][k] = "node"
                if card_like and k in known_roles:
                    warnings.append(f"{kind}.{k}：节点名和角色名同名，按节点处理（只影响叫 {k} 的节点）")
            elif card_like:
                by[kind][k] = "role"
            elif nodes is not None:
                raise ControlError(f"{kind} 的键 {k} 既不是角色卡名，也不是这个流程里的节点名；"
                                   f"可用节点：{'、'.join(nodes) or '（无）'}")
            else:
                by[kind][k] = "node"
                warnings.append(f"{kind}.{k}：拿不到流程的节点清单，没法确认有叫 {k} 的节点，按节点名处理")
    return by, warnings


def _wf_nodes(script):
    """流程脚本里的任务节点名（按出现顺序，去重）和写死的角色名。解析不了返回 (None, set())。"""
    from verbs.workflow._workflow import parse
    try:
        tree = parse(script or "")
    except Exception:
        return None, set()
    nodes, roles = [], set()

    def scan(block):
        for line, _, children in block:
            fields = {row.partition(" ")[0]: row.partition(" ")[2].strip() for row, _, kids in children if not kids}
            if children and "记录" in fields and ("角色" in fields or "指令" in fields):
                if line not in nodes:
                    nodes.append(line)
                if _CARD.fullmatch(fields.get("角色", "")):
                    roles.add(fields["角色"])
            elif children:
                scan(children)
            m = re.match(r"^角色清单\s+\w+\s+([A-Za-z][\w ,]*)$", line)
            if m:
                roles.update(r for r in re.split(r"[\s,]+", m[1]) if r)

    scan(tree)
    return (nodes or None), roles


def _trace_nodes(t):
    nodes, roles = _wf_nodes((t or {}).get("script"))
    roles |= {e.get("default_role") or e.get("role") for e in (t or {}).get("events", [])
              if e.get("type") == "task" and e.get("role")}
    for e in (t or {}).get("events", []):
        if e.get("type") == "roster":
            roles |= {r.get("name") for r in e.get("roles", [])}
    return nodes, roles


def _override(cfg, kind, name, role):
    """按节点 > 按角色取 roles / models 的覆盖。返回 (值, "node"/"role")，没有就 (None, None)。
    键的归类存在 cfg["override_by"]（configure/start 时定）；老控制文件没有归类：节点名先、角色名后。"""
    mapping = cfg.get(kind) or {}
    by = (cfg.get("override_by") or {}).get(kind) or {}
    if name in mapping and by.get(name, "node") == "node":
        return mapping[name], "node"
    if role in mapping and by.get(role, "role") == "role":
        return mapping[role], "role"
    return None, None


def _overrides(cfg):
    """status / 查看器用：每条长期覆盖是按节点还是按角色。"""
    by = cfg.get("override_by") or {}
    return [{"kind": kind, "key": k, "value": v,
             "by": (by.get(kind) or {}).get(k) or ("role" if _CARD.fullmatch(k) else "node")}
            for kind in ("roles", "models") for k, v in (cfg.get(kind) or {}).items()]


def _rel(p):
    p = Path(p)
    return str(p.relative_to(ROOT)) if ROOT in p.parents else str(p)


# ---- 接口 ----

_VAR_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,31}$")


def _check_vars(vars):
    """入口参数：键是英文变量名，值是字符串。入口脚本用「# 参数：」声明要哪些，缺了、多了在启动时就报。"""
    if vars is None:
        return {}
    if not isinstance(vars, dict):
        raise ControlError("vars 要是对象（变量名 → 字符串）")
    if len(vars) > 20:
        raise ControlError("vars 最多 20 项")
    for k, v in vars.items():
        if not isinstance(k, str) or not _VAR_NAME.fullmatch(k):
            raise ControlError(f"vars 的变量名不对：{k!r}（英文字母、数字、下划线，32 个字符以内）")
        if not isinstance(v, str):
            raise ControlError(f"vars.{k} 要是字符串")
        if len(v) > 4000:
            raise ControlError(f"vars.{k} 太长（最多 4000 字）")
    return dict(vars)


def start(workdir, entry="run.zs", mode="step", stop_roles=None, models=None, roles=None,
          wait=False, client=None, confirm_before=None, actor="workflow_ctl",
          confirm_after=None, max_attempts=None, vars=None):
    _check_actor(actor)
    wd = Path(workdir)
    if not wd.is_absolute():
        wd = ROOT / wd
    wd = wd.resolve()
    if ROOT not in wd.parents:
        raise ControlError(f"工作目录要在项目里：{workdir}")
    ep = (wd / entry).resolve()
    if wd not in ep.parents:
        raise ControlError(f"入口脚本越出工作目录：{entry}")
    if not (wd / entry).is_file():
        raise ControlError(f"入口脚本不存在：{wd / entry}")
    if mode not in _MODES:
        raise ControlError(f"mode 只能是 {_MODES}")
    _check_maps(models, roles)          # 先查形状；节点存不存在要等第一遍跑出记录（有流程脚本）再查
    before = _before_setting(stop_roles, confirm_before)
    if confirm_after is not None:
        _check_rules(confirm_after)
    _check_max_attempts(max_attempts)
    params = _check_vars(vars)
    if before is None:
        before = []
    cfg = {"entry": entry, "mode": mode, "confirm_before": before, "stop_roles": before,
           "confirm_after": list(confirm_after or []), "max_attempts": 4 if max_attempts is None else max_attempts,
           "models": dict(models or {}),
           "roles": dict(roles or {}), "submitted": {}, "go": {}, "worker": None, "history": []}
    cfg["vars"] = params        # 空的也存：入口声明了必填参数时，回放时按空的绑定会报「缺少必填参数」
    _log(cfg, "start", mode=mode, actor=actor,
         confirm_after=cfg["confirm_after"], max_attempts=cfg["max_attempts"],
         **({"models": cfg["models"]} if cfg["models"] else {}), **({"roles": cfg["roles"]} if cfg["roles"] else {}))
    # 第一遍只走到第一个节点就停，不调模型；有了记录文件再按 mode 往下走
    try:
        trace = _advance(None, cfg, client, force_step=True, workdir=wd)
    except ControlError:
        raise
    except Exception as e:      # 编排开始前就错了（缺参数、参数名不对、脚本写错）：当成启动参数的问题报
        raise ControlError(f"入口脚本没能开始编排：{e}") from e
    if trace is None:
        raise ControlError("入口脚本跑完了，没有执行编排")
    warnings, known_roles = [], set()
    if models or roles:
        nodes, known_roles = _trace_nodes(_load(trace))
        try:
            by, warnings = _check_maps(models, roles, nodes, known_roles)
        except ControlError:
            # 键写错（不是卡名也不是节点名）：这次启动作废，不留半截记录
            Path(trace).unlink(missing_ok=True)
            raise
        cfg["override_by"] = by
        cfg["history"][-1].update(override_by=by, **({"warnings": warnings} if warnings else {}))
    with _ctl_lock(trace):
        _dump(_side(trace, ".ctl"), cfg)
    if any(v == "node" and k in known_roles for m in cfg.get("override_by", {}).values() for k, v in m.items()):
        # 节点名和角色名同名：第一遍停下时还没有归类，按归类重走到第一个节点，停点上的卡以归类为准
        _advance(trace, cfg, client, force_step=True, workdir=wd)
    if mode == "auto" and _load(trace).get("status") == "waiting":
        _continue(trace, wait, client)
    out = status(trace)
    if warnings:
        out["warnings"] = warnings
    return out


def status(run, detail=False):
    p = Path(run)
    if not p.is_absolute():
        p = ROOT / p
    p, cf, cfg, t = _open(p)
    alive = _alive(cfg)
    st = t.get("status")
    handoff = cfg.get("handoff") if st == "running" and not alive else None
    if handoff and _handoff_age(cfg) < HANDOFF_WAIT:
        pass                        # 交给服务接手了，马上就起：照旧算 running
    elif st == "running" and not alive:
        st = "interrupted"          # 记录说在跑，进程却没了：被杀或机器重启，resume 可接着走
    steps = []
    for e in t.get("events", []):
        if e.get("type") != "task":
            continue
        row = {k: e.get(k) for k in ("step", "name", "role", "status", "model", "seconds")}
        row["attempt"] = e.get("attempt", 1)
        if "actor" in e:
            row["actor"] = e["actor"]
        else:
            # 模型事件的结束后裁决来源保存在 confirm；普通开始前确认不补来源。
            after = next((c for c in reversed(e.get("confirm", [])) if c.get("phase") == "after"), None)
            if after is not None and "actor" in after:
                row["actor"] = after["actor"]
        row["revised"] = bool(e.get("revisions"))
        for k in ("default_role", "source", "model_override", "override", "error", "actor", "confirm"):
            if e.get(k):
                row[k] = e[k]
        if detail and "result" in e:
            row["result"] = e["result"]
        steps.append(row)
    out = {"run": _rel(p), "workflow": t.get("workflow"), "status": st, "error": t.get("error"),
           "mode": cfg.get("mode"), "confirm_before": _rules(cfg, "before"),
           "stop_roles": _rules(cfg, "before"), "confirm_after": _rules(cfg, "confirm_after"),
           "max_attempts": cfg.get("max_attempts", 4),
           "models": cfg.get("models", {}), "roles": cfg.get("roles", {}), "vars": cfg.get("vars", {}),
           # 每条 roles / models 覆盖是按节点（by=node）还是按角色（by=role）
           "overrides": _overrides(cfg),
           "worker_alive": alive, "resumes": t.get("resumes", 0), "steps": steps}
    if handoff:
        out["handoff"] = handoff    # 等服务接手（交结果的进程里没有模型的 key）；超过一分钟还在就是服务没开轮询
    pend = t.get("pending") if t.get("status") == "waiting" else None
    if pend:
        pend = {"phase": "before", "reason": "step", "attempt": 1, **pend}
        out["pending"] = pend if detail else {k: v for k, v in pend.items() if k not in ("system", "prompt", "schema")}
    return out


def _check_result(pend, result):
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except ValueError as e:
            raise ControlError(f"结果不是 JSON：{e}") from e
    if not isinstance(result, dict):
        raise ControlError("结果必须是 JSON 对象")
    if pend.get("schema"):
        # 外部交的结果和模型用 submit 工具交的走同一个校验：流程里每一步的形状都是确定的
        from tools.wf_submit import validate
        bad = validate(pend["schema"], result)
        if bad:
            raise ControlError(f"结果不符合格式 {pend.get('format')}：" + "；".join(bad[:5]))
    try:
        json.dumps(result, ensure_ascii=False).encode("utf-8")
    except (UnicodeEncodeError, TypeError, ValueError) as e:
        raise ControlError("结果必须是有效的 UTF-8 JSON 对象") from e
    return result


def _check_phase(pend, phase, attempt=None):
    if pend.get("phase", "before") != phase:
        if phase == "before":
            raise ControlError("这一步在等结束后确认，用 approve / reject")
        raise ControlError("这一步在等开始前确认，用 execute / submit")
    if attempt is not None and attempt != pend.get("attempt", 1):
        raise ControlError(f"结果已经换了（现在是第 {pend.get('attempt', 1)} 次），刷新后再确认")


def submit(run, result, step=None, wait=None, client=None, actor="workflow_ctl"):
    _check_actor(actor)
    _wait_worker_exit(run)
    with _ctl_lock(run):
        p, cf, cfg, t = _open(run)
        _idle(cfg)
        pend = _pending(_settle(p, cfg, t, client), step)
        _check_phase(pend, "before")
        result = _check_result(pend, result)
        _prune(cfg, pend["step"])
        cfg["submitted"][str(pend["step"])] = result
        _log(cfg, "submit", step=pend["step"], actor=actor, name=pend.get("name"), line=pend.get("line"))
        _dump(cf, cfg)
    _continue(p, cfg["mode"] == "step" if wait is None else wait, client)
    return status(p)


def execute(run, model=None, role=None, step=None, wait=False, client=None, note=None, actor="workflow_ctl"):
    _check_actor(actor)
    _wait_worker_exit(run)
    with _ctl_lock(run):
        p, cf, cfg, t = _open(run)
        _idle(cfg)
        # 已经停下时先检查阶段；恢复旧记录前先拒绝非法参数，避免失败请求改写记录。
        if t.get("status") == "waiting":
            _check_phase(_pending(t, step), "before")
        elif (t.get("pending") or {}).get("phase") == "after":
            _check_phase(t["pending"], "before")
        _check_model(model)
        _check_card(role)
        _check_note(note)
        t = _settle(p, cfg, t, client)
        pend = _pending(t, step)
        _check_phase(pend, "before")
        role_ov, _ = _override(cfg, "roles", pend.get("name"), pend.get("role"))
        model_ov, _ = _override(cfg, "models", pend.get("name"), pend.get("role"))
        use_role = role or role_ov or pend.get("role")
        ext = None if (model or model_ov) else _external(t.get("workdir"), use_role)
        if ext == "muse":
            raise ControlError(f"第 {pend['step']} 步交给 Muse（{use_role}）：等 Muse 认领 musebatch 的任务、set_task 交；"
                               f"不等它就换卡或换模型再执行")
        if ext:
            raise ControlError(f"第 {pend['step']} 步轮到人（{use_role}）：用 submit 交结果；要让 AI 代答就换卡或换模型再执行")
        key = str(pend["step"])
        attempt = 1 + sum(e.get("type") == "task" and e.get("step") == pend["step"]
                          and e.get("status") in ("error", "rejected") for e in t.get("events", []))
        notes = list(cfg.get("notes", {}).get(key, []))
        _prune(cfg, pend["step"])
        at = _stamp()
        if note is not None:
            notes.append({"kind": "add", "text": note, "attempt": attempt, "actor": actor, "at": at})
        if notes:
            cfg["notes"][key] = notes
        cfg["go"][key] = {"model": model, "role": role, "attempt": attempt, "actor": actor, "at": at}
        _log(cfg, "execute", step=pend["step"], model=model, role=role, actor=actor)
        _dump(cf, cfg)
    _continue(p, wait, client)
    return status(p)


def _plan_items(result, info):
    value = result
    for field in (info.get("path") or "").split("."):
        if field:
            value = value.get(field) if isinstance(value, dict) else None
    if not isinstance(value, list):
        raise ControlError("这次运行没有可改的分配清单")
    return value


def _check_item_controls(controls, items, info):
    from verbs.workflow._workflow import _item_key
    if not isinstance(controls, list):
        raise ControlError("逐项设置第 1 项：必须是和清单等长的列表")
    if len(controls) != len(items):
        index = min(len(controls), len(items)) + 1
        raise ControlError(f"逐项设置第 {index} 项：列表长度必须和清单相同（{len(items)} 项）")
    rows = []
    for index, (control, item) in enumerate(zip(controls, items), 1):
        if control is None:
            rows.append(None)
            continue
        try:
            if not isinstance(control, dict):
                raise ControlError("必须是 null 或对象")
            if set(control) - {"model", "confirm_before", "confirm_after"}:
                raise ControlError("有不认识的字段")
            _check_model(control.get("model"))
            for field in ("confirm_before", "confirm_after"):
                if control.get(field) is not None and type(control[field]) is not bool:
                    raise ControlError(f"{field} 必须是 True/False/None")
            rows.append(dict(control, key=_item_key(item, info), agent=item.get(info.get("agent_field"))))
        except ControlError as e:
            raise ControlError(f"逐项设置第 {index} 项：{e}") from e
    return rows


def _plan_card(t, name):
    _check_card(name)
    roots = [Path(t["workdir"]) / "agents", ROOT / "tools/dslagent/agent_profiles"]
    path = next((root / name / "agent.json" for root in roots
                 if name and (root / name / "agent.json").is_file()), None)
    if path is None:
        raise ControlError(f"没有角色卡：{name}")
    try:
        data = _load(path)
    except (OSError, ValueError) as e:
        raise ControlError(f"角色卡无法读取：{name}") from e
    return {"name": name, "cost": data.get("cost"), "description": data.get("description", "")}


def _plan_cost(t, info, items):
    from tools.wf_plan import cost_summary
    normalized = [{"agent": item.get(info.get("agent_field") or "agent") if isinstance(item, dict) else None,
                   "content": item.get(info.get("content_field") or "content", "") if isinstance(item, dict) else ""}
                  for item in items]
    if any(not isinstance(row["agent"], str) or not row["agent"] for row in normalized):
        # 遍历的清单不是按角色分配的（如整项目流程里遍历架构的 modules）：没有成本可算
        return dict(total=None, budget=info.get("budget"), status=None, not_in_roster=[])
    costs = {row["agent"]: _plan_card(t, row["agent"])["cost"] for row in normalized}
    if any(cost is None for cost in costs.values()):
        return dict(total=None, budget=info.get("budget"), status=None, not_in_roster=[])
    summary = cost_summary(normalized, info.get("budget"), info.get("roster", []), costs.__getitem__)
    return dict(total=summary["total"], budget=summary["budget"],
                status=summary["status"] if summary["budget"] is not None else None,
                not_in_roster=summary.get("not_in_roster", []))


def plan(run, record=None):
    """只读地组合清单来源、成本和逐项的实际控制设置。"""
    from verbs.workflow._workflow import parse, _plans, _item_key
    _, _, cfg, t = _open(run)
    plans = _plans(parse(t.get("script", "")))
    if record is None and len(plans) == 1:
        record = next(iter(plans))
    if not isinstance(record, str) or record not in plans:
        raise ControlError("这次运行没有可改的分配清单")
    info = dict(plans[record])
    events = t.get("events", [])
    pending = t.get("pending") or {}
    pending_plan = pending.get("plan") or {}
    each = next((e for e in reversed(events) if e.get("type") == "each"
                 and e.get("record") == record), None)
    source = next((e for e in reversed(events) if e.get("type") == "task"
                   and e.get("record") == record and e.get("status") in ("ok", "review")
                   and (each is None or e.get("step") == each.get("source_step"))), None)
    if source is None:
        raise ControlError("这次运行没有可改的分配清单")
    items = _plan_items(source["result"], info)
    expression = record + ("." + info["path"] if info.get("path") else "")
    cost = next((e for e in reversed(events) if e.get("type") == "cost" and e.get("source") == expression), None)
    info["budget"] = cost.get("budget") if cost else pending_plan.get("budget") if pending_plan.get("record") == record else None
    roster_event = next((e for e in reversed(events) if e.get("type") == "roster"), {})
    info["roster"] = [r["name"] for r in roster_event.get("roles", [])]
    if not info["roster"] and pending_plan.get("record") == record:
        info["roster"] = pending_plan.get("roster", [])
    summary = _plan_cost(t, info, items)
    rows = []
    for index, item in enumerate(items, 1):
        role = item.get(info.get("agent_field") or "agent")
        related = [e for e in events if e.get("type") == "task"
                   and e.get("item", {}).get("record") == record
                   and e["item"].get("source_step") == source["step"]
                   and e["item"].get("index") == index]
        states = {e.get("status") for e in related}
        state = next((state for status, state in [("ok", "done"), ("review", "held"),
                      ("error", "tried"), ("rejected", "tried"), ("waiting", "waiting")]
                      if status in states), "todo")
        step = related[-1]["step"] if related else None
        go = cfg.get("go", {}).get(str(step), {})
        # 按节点的覆盖：已经跑过的用实际节点名，还没跑的看遍历块里的节点（有一个节点换了就算）
        node_names = [related[-1].get("name")] if related else info.get("nodes", [])
        role_ov, role_by = next((ov for ov in (_override(cfg, "roles", nm, role) for nm in node_names) if ov[0]),
                                _override(cfg, "roles", None, role))
        effective_role = go.get("role") or role_ov or role
        card_from = "execute" if go.get("role") else role_by or "flow"
        ic = _item_control(cfg, dict(record=record, index=index, key=_item_key(item, info), agent=effective_role))
        names = set(info.get("nodes", [])) | {role, effective_role}
        before = ic.get("confirm_before")
        after = ic.get("confirm_after")
        # 清单项没有 agent（遍历的不是按角色分配的清单，如实验步骤、架构的模块）：没有卡可查，成本记空
        rows.append(dict(index=index, state=state, item=item, cost=_plan_card(t, role)["cost"] if role else None, step=step,
                         control=ic or None, card=effective_role, card_from=card_from,
                         confirm_before=before if before is not None else cfg.get("mode") == "step" or _match(_rules(cfg, "before"), names) is not None,
                         confirm_after=after if after is not None else _match(_rules(cfg, "after"), names) is not None))
    why = "后台还在跑" if _alive(cfg) else "运行已结束" if t.get("status") in ("done", "aborted") else None
    return dict(record=record, path=info.get("path"), source_step=source["step"], format=source.get("format"),
                editable=why is None, why_not=why, budget=summary["budget"], total=summary["total"], status=summary["status"],
                roster=[_plan_card(t, name) for name in info["roster"]], rows=rows)


def edit_plan(run, tasks=None, item_controls=None, record=None, client=None, actor="workflow_ctl"):
    """修订清单来源结果；冻结已尝试的前缀，只回放刷新，不执行新任务。"""
    from copy import deepcopy
    from verbs.workflow._workflow import parse, _plans, _item_key
    from tools.wf_submit import load_format

    _check_actor(actor)
    with _ctl_lock(run):
        p, cf, cfg, t = _open(run)
        events = t.get("events", [])
        pending = t.get("pending") or {}
        if (pending.get("phase") == "after" and pending.get("plan")
                and not pending.get("item")):
            raise ControlError("这份清单还在等确认，用 approve 带上改后的结果")
        plans = _plans(parse(t.get("script", "")))
        if record is None and len(plans) == 1:
            record = next(iter(plans))
        if not isinstance(record, str) or record not in plans:
            raise ControlError("这次运行没有可改的分配清单")
        info = dict(plans[record])
        each = next((e for e in reversed(events) if e.get("type") == "each"
                     and e.get("record") == record), None)
        source = next((e for e in reversed(events) if e.get("type") == "task"
                       and e.get("record") == record and e.get("status") == "ok"
                       and (each is None or e.get("step") == each.get("source_step"))), None)
        if source is None:
            raise ControlError("这次运行没有可改的分配清单")
        step = source["step"]
        key = str(step)
        current = _Control._revised(source, cfg.get("revisions", {}).get(key, []))["result"]
        old_items = _plan_items(current, info)
        items = old_items if tasks is None else tasks
        done = max((e["item"]["index"] for e in events
                    if e.get("type") == "task" and e.get("status") in ("ok", "review", "error", "rejected", "running")
                    and e.get("item", {}).get("record") == record
                    and e["item"].get("source_step") == step
                    and e["item"].get("each_line") == info["each_line"]), default=0)

        def same(left, right):
            # JSON 类型也要一致，避免 True == 1 掩盖对已跑项的修改。
            return json.dumps(left, sort_keys=True, ensure_ascii=True) == json.dumps(right, sort_keys=True, ensure_ascii=True)

        if tasks is not None and isinstance(tasks, list):
            for i in range(done):
                if i >= len(tasks) or not same(tasks[i], old_items[i]):
                    raise ControlError(f"第 {i + 1} 项已经跑过，不能改")
        if isinstance(item_controls, list):
            for i, control in enumerate(item_controls[:done], 1):
                if control is not None:
                    raise ControlError(f"第 {i} 项已经跑过，不能改")
        result = deepcopy(current)
        path = [field for field in (info.get("path") or "").split(".") if field]
        if path:
            target = result
            for field in path[:-1]:
                target = target[field]
            target[path[-1]] = deepcopy(items)
        else:
            result = deepcopy(items)
        fmt = source.get("format")
        schema = load_format(Path(t["workdir"]), fmt) if fmt else None
        result = _check_result(dict(format=fmt, schema=schema), result)
        items = _plan_items(result, info)
        expression = record + ("." + info["path"] if info.get("path") else "")
        cost = next((e for e in reversed(events) if e.get("type") == "cost"
                     and e.get("source") == expression), {})
        roster = next((e for e in reversed(events) if e.get("type") == "roster"), {})
        info["budget"] = cost.get("budget")
        info["roster"] = [r["name"] for r in roster.get("roles", [])]
        preview = _plan_cost(t, info, items)
        started = done > 0 or any(e.get("type") == "task" and e.get("status") == "ok"
                                  and e.get("step", 0) > step for e in events)
        if started and (preview["status"] == "超出" or preview["not_in_roster"]):
            outside = ("；清单外的卡：" + "、".join(preview["not_in_roster"])) if preview["not_in_roster"] else ""
            raise ControlError(f"改后合计 {preview['total']}，预算 {preview['budget']}{outside}："
                               "遍历已经开始，不能再进分配调整。把别的未跑项降档，或 rewind 到任务分配重来")
        changed = not same(items, old_items)
        if changed and _alive(cfg):
            raise ControlError("后台还在跑，先 pause 等当前这步跑完再改清单")
        if item_controls is not None:
            rows = _check_item_controls(item_controls, items, info)
            # null 是不修改冻结项的设置，并非清除。
            for i in range(done):
                old_rows = cfg.get("item_controls", {}).get(record, {}).get("rows", [])
                rows[i] = deepcopy(old_rows[i]) if i < len(old_rows) else None
        else:
            old_rows = cfg.get("item_controls", {}).get(record, {}).get("rows", [])
            rows = []
            for i, item in enumerate(items):
                fingerprint = _item_key(item, info)
                row = old_rows[i] if i < len(old_rows) else None
                if row is None or row.get("key") != fingerprint:
                    row = next((r for r in old_rows if r and r.get("key") == fingerprint), None)
                # 保留原 agent，换卡后原卡模型自然失效。
                rows.append(deepcopy(row))
        trace_backup, control_backup = p.read_bytes(), cf.read_bytes()
        at = _stamp()
        revisions = cfg.setdefault("revisions", {}).setdefault(key, [])
        revisions.append(dict(rev=max((r.get("rev", 0) for r in revisions), default=0) + 1,
                              kind="plan_edit", result=result, actor=actor, at=at))
        cfg.setdefault("item_controls", {})[record] = dict(step=step, actor=actor, at=at, rows=rows)
        _log(cfg, "edit_plan", step=step, record=record, actor=actor)
        try:
            _dump(cf, cfg)
            # 活着的 worker 在下一个节点读取设置；不能由另一次回放覆盖它的记录。
            if not _alive(cfg):
                _advance(p, cfg, client, force_step=True, orders=False, raise_errors=True)
        except BaseException:
            p.write_bytes(trace_backup)
            cf.write_bytes(control_backup)
            raise
        out = status(p)
        out["cost_preview"] = preview
        return out


def approve(run, result=None, note=None, step=None, attempt=None, wait=None, client=None,
            actor="workflow_ctl", item_controls=None):
    _check_actor(actor)
    _wait_worker_exit(run)
    with _ctl_lock(run):
        p, cf, cfg, t = _open(run)
        _idle(cfg)
        # 先校验已有 pending，非法请求不能因恢复记录而写文件。
        pend = t.get("pending")
        if pend is None:
            pend = _pending(t, step)
        elif step is not None and int(step) != pend["step"]:
            _pending(dict(t, status="waiting"), step)
        _check_phase(pend, "after", attempt)
        if result is not None:
            result = _check_result(pend, result)
        info = pend.get("plan")
        if item_controls is not None and info is None:
            raise ControlError("逐项设置只能用在分配清单上")
        final = result if result is not None else pend["result"]
        source_step = pend["step"]
        if info and pend.get("item"):
            source_step = pend["item"].get("source_step")
            source = next((e for e in reversed(t.get("events", []))
                           if e.get("type") == "task" and e.get("step") == source_step
                           and e.get("status") == "ok"), None)
            if source is None:
                raise ControlError("这次运行没有可改的分配清单")
            final = source["result"]
        items = _plan_items(final, info) if info else None
        rows = _check_item_controls(item_controls, items, info) if item_controls is not None else None
        preview = _plan_cost(t, info, items) if info else None
        _check_note(note)
        pend = _pending(_settle(p, cfg, t, client), step)
        _check_phase(pend, "after", attempt)
        key = str(pend["step"])
        at = _stamp()
        current_attempt = pend.get("attempt", 1)
        if result is not None and (json.dumps(result, sort_keys=True, ensure_ascii=False)
                                   != json.dumps(pend["result"], sort_keys=True, ensure_ascii=False)):
            revisions = cfg.setdefault("revisions", {}).setdefault(key, [])
            revisions.append({"rev": max((r["rev"] for r in revisions), default=0) + 1,
                              "kind": "approve", "attempt": current_attempt, "result": result,
                              "actor": actor, "at": at, "note": note})
        if rows is not None:
            cfg.setdefault("item_controls", {})[info["record"]] = {
                "step": source_step, "actor": actor, "at": at, "rows": rows}
            _log(cfg, "item_controls", record=info["record"], step=source_step, actor=actor)
        cfg.setdefault("after", {})[key] = {"attempt": current_attempt, "action": "approve",
                                             "actor": actor, "at": at}
        _log(cfg, "approve", step=pend["step"], attempt=current_attempt, actor=actor)
        _dump(cf, cfg)
    _continue(p, cfg["mode"] == "step" if wait is None else wait, client)
    out = status(p)
    if preview is not None:
        out["cost_preview"] = preview
    return out


def reject(run, note, model=None, role=None, step=None, attempt=None, wait=False, client=None,
           actor="workflow_ctl"):
    _check_actor(actor)
    _wait_worker_exit(run)
    with _ctl_lock(run):
        p, cf, cfg, t = _open(run)
        _idle(cfg)
        pend = _pending(_settle(p, cfg, t, client), step)
        _check_phase(pend, "after", attempt)
        if not isinstance(note, str) or not note.strip():
            raise ControlError("打回要写意见")
        _check_note(note)
        current_attempt = pend.get("attempt", 1)
        maximum = cfg.get("max_attempts", 4)
        if current_attempt >= maximum:
            raise ControlError(f"第 {pend['step']} 步已经跑了 {current_attempt} 次（上限 {maximum}），"
                               "不能再打回：可以改了再通过，或者 configure(max_attempts=…) 调高")
        _check_model(model)
        _check_card(role)
        key = str(pend["step"])
        at = _stamp()
        cfg.setdefault("notes", {}).setdefault(key, []).append(
            {"kind": "reject", "text": note, "attempt": current_attempt, "actor": actor, "at": at})
        cfg.setdefault("after", {})[key] = {"attempt": current_attempt, "action": "reject",
                                             "model": model, "role": role, "actor": actor, "at": at}
        record = (pend.get("plan") or {}).get("record")
        if record is not None:
            cfg.get("item_controls", {}).pop(record, None)
        _log(cfg, "reject", step=pend["step"], attempt=current_attempt, model=model, role=role, actor=actor,
             **({"record": record} if record is not None else {}))
        _dump(cf, cfg)
    _continue(p, wait, client)
    return status(p)


def pause(run, actor="workflow_ctl"):
    _check_actor(actor)
    with _ctl_lock(run):
        p, cf, cfg, _ = _open(run)
        cfg["mode"] = "step"
        _log(cfg, "pause", actor=actor)
        _dump(cf, cfg)
    return status(p)


def resume(run, wait=False, client=None, actor="workflow_ctl"):
    _check_actor(actor)
    with _ctl_lock(run):
        p, cf, cfg, t = _open(run)
        cfg["mode"] = "auto"
        _log(cfg, "resume", actor=actor)
        _dump(cf, cfg)
    st = status(p)["status"]
    if not _alive(cfg) and st in ("waiting", "interrupted", "error", "aborted"):
        _continue(p, wait, client)
    return status(p)


def configure(run, stop_roles=None, models=None, roles=None, confirm_before=None, actor="workflow_ctl",
              confirm_after=None, max_attempts=None):
    """None = 不改；传 {} / [] = 清空。只影响还没跑的节点。"""
    _check_actor(actor)
    with _ctl_lock(run):
        p, cf, cfg, t = _open(run)
        nodes, known_roles = _trace_nodes(t)
        by, warnings = _check_maps(models, roles, nodes, known_roles)
        before = _before_setting(stop_roles, confirm_before)
        if confirm_after is not None:
            _check_rules(confirm_after)
        _check_max_attempts(max_attempts)
        if before is not None:
            cfg["confirm_before"] = before
            cfg["stop_roles"] = before
        if confirm_after is not None:
            cfg["confirm_after"] = list(confirm_after)
        if max_attempts is not None:
            cfg["max_attempts"] = max_attempts
        changed = {}
        for kind, mapping in (("models", models), ("roles", roles)):
            if mapping is not None:
                old = cfg.get(kind) or {}
                changed[kind] = {"from": old, "to": dict(mapping)}
                cfg[kind] = dict(mapping)
                cfg.setdefault("override_by", {})[kind] = by[kind]
        _log(cfg, "configure", stop_roles=before, confirm_before=before, models=models, roles=roles,
             confirm_after=confirm_after, max_attempts=max_attempts, actor=actor,
             **({"override_by": {k: by[k] for k in changed}, "changed": changed} if changed else {}),
             **({"warnings": warnings} if warnings else {}))
        _dump(cf, cfg)
    out = status(p)
    if warnings:
        out["warnings"] = warnings
    return out


def rewind(run, step, client=None, actor="workflow_ctl"):
    _check_actor(actor)
    with _ctl_lock(run):
        p, cf, cfg, _ = _open(run)
        _idle(cfg)
        step = int(step)
        if step < 1:
            raise ControlError("step 从 1 开始")
        _prune(cfg, step)
        _log(cfg, "rewind", step=step, actor=actor)
        _dump(cf, cfg)
    _advance(p, cfg, client, rewind=step, force_step=True)
    return status(p)


def abort(run, actor="workflow_ctl"):
    _check_actor(actor)
    with _ctl_lock(run):
        p, cf, cfg, t = _open(run)
        if _alive(cfg):
            pid = cfg["worker"]
            try:
                os.killpg(pid, signal.SIGTERM)
                for _ in range(50):
                    if not _alive(cfg):
                        break
                    time.sleep(0.1)
                else:
                    os.killpg(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            t = _load(p)
        for e in t.get("events", []):
            if e.get("type") == "task" and e.get("status") in ("running", "waiting"):
                e["status"] = "aborted"
        t.pop("pending", None)
        t.update(status="aborted", error=f"外部中止（{actor}）", finished=_stamp(), updated=_stamp())
        _dump(p, t)
        cfg.pop("handoff", None)            # 还没被服务接手的也作废
        _log(cfg, "abort", actor=actor)
        _dump(cf, cfg)
    return status(p)


# ---- 人工交代码：实现步骤停着时，人把改好的文件交上来，服务器写进这一步的工作目录、跑测试、
#      按实际改动生成实现记录，再走 submit（开始前）或 approve（结束后）。----

_SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", ".mypy_cache",
              ".ruff_cache", ".tox", "dist", "build", ".idea", ".vscode"}
_SECRET = re.compile(r"(^|/)(\.env(\..*)?|.*\.(pem|key|p12|pfx)|id_rsa.*|\.netrc|\.pypirc)$", re.I)
_FILE_MAX = 1024 * 1024          # 单个文件
_PULL_MAX = 20 * 1024 * 1024     # 拉取总量
_PUSH_MAX = 3 * 1024 * 1024      # 一次交的总量（查看器请求体上限 4MB）
_PUSH_FILES = 300
_TEST_TIMEOUT = 900
_TAIL = 4000


def _work_dir(t, pend):
    """这一步的工作目录（绝对路径）。只有带工作目录的角色（agentic）才有。"""
    rel = (pend or {}).get("cwd")
    if not rel:
        raise ControlError("这一步的角色没有工作目录（不是会写代码的角色），不能交代码")
    root = Path(t["workdir"])
    if not root.is_absolute():
        root = ROOT / root
    root = root.resolve()
    wd = (root / rel).resolve()
    if wd != root and root not in wd.parents:
        raise ControlError("工作目录越出了流程目录")
    return wd


def _check_rel(path):
    if not isinstance(path, str) or not path or len(path) > 400:
        raise ControlError(f"文件路径不对：{path!r}")
    if "\\" in path or path.startswith("/") or "\x00" in path or re.match(r"^[A-Za-z]:", path):
        raise ControlError(f"文件路径要用相对路径和 /：{path}")
    parts = path.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise ControlError(f"文件路径不能有空段、. 或 ..：{path}")
    if any(p in _SKIP_DIRS for p in parts[:-1]) or parts[-1] in (".git",):
        raise ControlError(f"不能改这个目录下的文件：{path}")
    if _SECRET.search(path):
        raise ControlError(f"不收密钥类文件：{path}")
    return parts


def _inside(wd, parts):
    """目标路径，逐级核对没有经过符号链接、没有越出工作目录。"""
    cur = wd
    for p in parts:
        cur = cur / p
        if cur.is_symlink():
            raise ControlError(f"路径经过符号链接，不写：{'/'.join(parts)}")
    if wd not in cur.resolve().parents:
        raise ControlError(f"路径越出工作目录：{'/'.join(parts)}")
    return cur


def _walk(wd):
    for dirpath, dirnames, filenames in os.walk(wd):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS and not d.endswith(".egg-info")
                             and not os.path.islink(os.path.join(dirpath, d)))
        for name in sorted(filenames):
            f = Path(dirpath) / name
            if not f.is_symlink():
                yield f.relative_to(wd).as_posix(), f


def workfiles(run):
    """当前停着的这一步的工作目录：文本文件全文（跳过虚拟环境、缓存、密钥、二进制和超大文件）。"""
    p, cf, cfg, t = _open(run)
    pend = t.get("pending") if t.get("status") == "waiting" else None
    if not pend:
        raise ControlError(f"现在没有停在节点上（状态 {t.get('status')}）")
    wd = _work_dir(t, pend)
    files, skipped, total = [], [], 0
    if wd.is_dir():
        for rel, f in _walk(wd):
            if _SECRET.search(rel):
                skipped.append({"path": rel, "reason": "密钥类文件"})
                continue
            size = f.stat().st_size
            if size > _FILE_MAX:
                skipped.append({"path": rel, "reason": f"超过 {_FILE_MAX // 1024} KB"})
                continue
            raw = f.read_bytes()
            try:
                text = raw.decode("utf-8")
                if "\x00" in text:
                    raise ValueError
            except ValueError:
                skipped.append({"path": rel, "reason": "二进制"})
                continue
            total += size
            if total > _PULL_MAX:
                raise ControlError(f"工作目录的文本文件超过 {_PULL_MAX // 1024 // 1024} MB，不整体拉取")
            files.append({"path": rel, "content": text})
    return {"run": _rel(p), "step": pend["step"], "attempt": pend.get("attempt", 1),
            "phase": pend.get("phase", "before"), "cwd": pend["cwd"], "files": files, "skipped": skipped}


def _line_delta(old, new):
    import difflib
    add = rem = 0
    for line in difflib.unified_diff((old or "").splitlines(), (new or "").splitlines(), lineterm="", n=0):
        if line.startswith("+") and not line.startswith("+++"):
            add += 1
        elif line.startswith("-") and not line.startswith("---"):
            rem += 1
    return add, rem


def _plan_files(wd, files):
    """核对要交的文件，算出每个文件的动作；不写盘。返回 [(rel, target, new_text_or_None, old_bytes_or_None, change)]。"""
    if not isinstance(files, list) or not files:
        raise ControlError("没有要交的文件")
    if len(files) > _PUSH_FILES:
        raise ControlError(f"一次最多交 {_PUSH_FILES} 个文件")
    seen, plan, total = set(), [], 0
    for f in files:
        if not isinstance(f, dict) or set(f) - {"path", "content"} or "path" not in f:
            raise ControlError("每个文件写成 {path, content}；删除文件 content 写 null")
        rel = f["path"]
        parts = _check_rel(rel)
        if rel in seen:
            raise ControlError(f"文件重复：{rel}")
        seen.add(rel)
        content = f.get("content")
        if content is not None and not isinstance(content, str):
            raise ControlError(f"文件内容要是文本：{rel}")
        if content is not None:
            size = len(content.encode("utf-8"))
            if size > _FILE_MAX:
                raise ControlError(f"文件超过 {_FILE_MAX // 1024} KB：{rel}")
            total += size
            if total > _PUSH_MAX:
                raise ControlError(f"一次交的文件总共不能超过 {_PUSH_MAX // 1024 // 1024} MB")
        target = _inside(wd, parts)
        if target.exists() and not target.is_file():
            raise ControlError(f"这个路径是目录：{rel}")
        old = target.read_bytes() if target.is_file() else None
        if content is None:
            if old is None:
                raise ControlError(f"要删的文件不存在：{rel}")
            rem = len(old.decode("utf-8", "replace").splitlines())
            change = {"target": rel, "action": "删除", "detail": f"删掉整个文件（{rem} 行）"}
        else:
            if old is not None and old == content.encode("utf-8"):
                continue                    # 没变
            if old is None:
                change = {"target": rel, "action": "新增", "detail": f"新文件 {len(content.splitlines())} 行"}
            else:
                add, rem = _line_delta(old.decode("utf-8", "replace"), content)
                change = {"target": rel, "action": "修改", "detail": f"+{add} −{rem} 行"}
        plan.append((rel, target, content, old, change))
    if not plan:
        raise ControlError("交的文件和服务器上的完全一样，没有改动")
    return plan


def _apply(plan):
    for rel, target, content, old, _ in plan:
        if content is None:
            target.unlink()
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content.encode("utf-8"))


def _restore(plan):
    for rel, target, content, old, _ in plan:
        try:
            if old is None:
                if target.is_file():
                    target.unlink()
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(old)
        except OSError:
            pass


def _run_tests(wd, cmd, venv, timeout=_TEST_TIMEOUT):
    from tools.llm_router import _agentic_env
    env = _agentic_env(wd, venv)
    started = time.time()
    try:
        r = subprocess.run(["bash", "-c", cmd], cwd=wd, env=env, stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout)
        out, rc = r.stdout.decode("utf-8", "replace"), r.returncode
    except subprocess.TimeoutExpired as e:
        out, rc = (e.stdout or b"").decode("utf-8", "replace") + f"\n（超过 {timeout} 秒，已停止）", None
    lines = [x for x in out.strip().splitlines() if x.strip()]
    last = lines[-1].strip() if lines else ""
    return {"rc": rc, "passed": rc == 0, "seconds": round(time.time() - started, 1),
            "tail": out[-_TAIL:], "last": last[:300]}


def _check_text(name, value, required=False, limit=4000):
    if value is None and not required:
        return None
    if not isinstance(value, str) or (required and not value.strip()):
        raise ControlError(f"{name}要写")
    if len(value) > limit:
        raise ControlError(f"{name}最多 {limit} 字")
    return value.strip()


def _accepted(cf, pend, phase):
    """submit/approve 已经把这一步记进控制文件了吗（之后的回放出错时文件不能撤）。"""
    try:
        cfg = _load(cf)
    except (OSError, ValueError):
        return False
    key = str(pend["step"])
    if phase == "before":
        return key in cfg.get("submitted", {})
    a = cfg.get("after", {}).get(key) or {}
    return a.get("action") == "approve" and a.get("attempt") == pend.get("attempt", 1)


def _unlog(cf, op, step):
    try:
        cfg = _load(cf)
    except (OSError, ValueError):
        return
    h = cfg.get("history", [])
    if h and h[-1].get("op") == op and h[-1].get("step") == step:
        h.pop()
        _dump(cf, cfg)


def submit_files(run, files, summary, open_issues=None, status="完成", step=None, attempt=None,
                 allow_fail=False, note=None, wait=None, client=None, actor="workflow_ctl"):
    """人工交代码：files = [{path, content}]（相对这一步的工作目录；删除写 content=None）。

    写进工作目录 → 跑这次流程的测试命令（test_cmd，服务器端的设置，请求里不能指定）→
    按实际改动生成实现记录（changes 由服务器算，verification 写真实的测试结果）→
    开始前确认的步骤走 submit，结束后确认的走 approve（记录里保留模型那次的改动）。
    测试没过默认撤回文件并报错（带输出尾部）；allow_fail=True 时照样交，状态写「部分完成」以下。
    任何一步出错都把文件恢复成交之前的样子。"""
    _check_actor(actor)
    summary = _check_text("摘要", summary, required=True)
    if open_issues is None:
        open_issues = []
    if (not isinstance(open_issues, list) or len(open_issues) > 50
            or any(not isinstance(x, str) or not x.strip() or len(x) > 1000 for x in open_issues)):
        raise ControlError("遗留问题要是非空字符串列表")
    if status not in ("完成", "部分完成", "无法完成"):
        raise ControlError("状态只能是 完成 / 部分完成 / 无法完成")
    _check_note(note)
    _wait_worker_exit(run)
    with _ctl_lock(run):
        p, cf, cfg, t = _open(run)
        _idle(cfg)
        t = _settle(p, cfg, t, client)
        pend = _pending(t, step)
        phase = pend.get("phase", "before")
        _check_phase(pend, phase, attempt if phase == "after" else None)
        if attempt is not None and phase == "before" and attempt != pend.get("attempt", 1):
            raise ControlError(f"这一步现在是第 {pend.get('attempt', 1)} 次，刷新后再交")
        props = (pend.get("schema") or {}).get("properties") or {}
        if not {"changes", "verification", "summary", "status"} <= set(props):
            raise ControlError(f"这一步的格式（{pend.get('format') or '无'}）不是实现记录，不能交代码")
        wd = _work_dir(t, pend)
        wd.mkdir(parents=True, exist_ok=True)
        plan = _plan_files(wd, files)
        cmd = pend.get("test_cmd")
        _apply(plan)
        try:
            if cmd:
                test = _run_tests(wd, cmd, pend.get("venv", False))
                if not test["passed"] and not allow_fail:
                    raise ControlError(f"测试没过（{'退出码 ' + str(test['rc']) if test['rc'] is not None else '超时'}），"
                                       f"文件已撤回，没有提交。输出最后：\n{test['tail'][-1500:]}")
                verification = {"executed": True, "method": cmd,
                                "result": ("通过" if test["passed"] else "失败")
                                + (f"（退出码 {test['rc']}）" if test["rc"] is not None else "（超时）")
                                + (f"：{test['last']}" if test["last"] else "")}
            else:
                test = None
                verification = {"executed": False, "method": "（这次流程没有设测试命令 test_cmd）",
                                "result": "未执行"}
            if test is not None and not test["passed"] and status == "完成":
                status = "部分完成"
            mine = [c for *_, c in plan]
            changes = list(mine)
            prev = pend.get("result") if phase == "after" else None
            if isinstance(prev, dict):
                touched = {c["target"] for c in mine}
                changes = [c for c in prev.get("changes", []) if c.get("target") not in touched] + changes
            record = {"status": status, "summary": "人工提交：" + summary,
                      "changes": changes, "error_handling": list((prev or {}).get("error_handling", [])),
                      "verification": verification, "open_issues": list(open_issues),
                      "need_architect": list((prev or {}).get("need_architect", []))}
            if isinstance(prev, dict) and prev.get("fix_for"):
                record["fix_for"] = prev["fix_for"]
            record = {k: v for k, v in record.items() if k in props}
            _check_result(pend, record)
            # 先记下这次交了哪些文件、测试结果（submit/approve 会重新读控制文件，这条会留着）
            _log(cfg, "submit_files", step=pend["step"], attempt=pend.get("attempt", 1), actor=actor,
                 files=[c["target"] for c in mine],
                 test=None if test is None else {k: test[k] for k in ("rc", "seconds", "last")})
            _dump(cf, cfg)
            if phase == "before":
                out = submit(p, record, step=pend["step"], wait=wait, client=client, actor=actor)
            else:
                out = approve(p, result=record, note=note, step=pend["step"], attempt=pend.get("attempt", 1),
                              wait=wait, client=client, actor=actor)
        except BaseException:
            if not _accepted(cf, pend, phase):
                _restore(plan)
                _unlog(cf, "submit_files", pend["step"])
            raise
    out = dict(out)
    out["submitted_files"] = {"changes": mine, "record": record,
                              "test": None if test is None else {k: test[k] for k in ("rc", "passed", "seconds", "last", "tail")}}
    return out


def list_runs(workdir):
    wd = Path(workdir)
    if not wd.is_absolute():
        wd = ROOT / wd
    out = []
    for cf in sorted((wd / "runs").glob("*.ctl")):
        trace = cf.with_name(cf.name[:-len(".ctl")] + ".json")
        if trace.is_file():
            s = status(trace)
            out.append({k: s.get(k) for k in ("run", "workflow", "status", "mode")}
                       | {"step": (s.get("pending") or {}).get("step"), "done_steps": sum(
                           1 for x in s["steps"] if x["status"] == "ok")})
    return out


def _main(argv):
    if len(argv) == 2 and argv[0] == "advance":
        trace = Path(argv[1])
        try:
            _advance(trace, _load(_side(trace, ".ctl")))
        except Exception as e:
            # 编排开始前就崩了（建不了引擎、缺 key……）：记录还停在 running，查看器上只能看到「中断」。
            # 改成 error、写明原因，修好后 resume 接着走
            import traceback
            traceback.print_exc()
            with _ctl_lock(trace):
                t = _load(trace)
                if t.get("status") == "running":
                    t.update(status="error", updated=_stamp(),
                             error=f"后台进程起不来：{type(e).__name__}: {str(e).splitlines()[0][:300] if str(e) else ''}")
                    _dump(trace, t)
            print(f"{_stamp()} 停下：error（后台进程起不来）", flush=True)
            return 1
        print(f"{_stamp()} 停下：{_load(trace).get('status')}", flush=True)
        return 0
    print("用法：python -m tools.workflow_ctl advance <runs/xxx.json>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
