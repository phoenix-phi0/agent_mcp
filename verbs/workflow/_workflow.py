# -*- coding: utf-8 -*-
"""缩进式多角色任务编排，由 workflow 包的「编排执行」动词调用。"""
import hashlib
import json
import os
import re
import time
from pathlib import Path

from tools.dsl_core import DSLError, Unexpanded, split_items, to_text
from tools.wf_plan import cost_summary

_TASK_FIELDS = {"任务", "角色", "文本", "记录", "格式", "指令", "确认"}
# 确认 之后 / 之前 / 前后：受控运行到这个节点一定停下等人确认（和启动时的 confirm_after / confirm_before 同样效果，
# 写在流程里不用每次启动时传）。之后：跑完停下，人 approve 往下走、reject 带意见重做这一步；之前：开始前停下等 execute。
_CONFIRM = {"之后": "after", "后": "after", "之前": "before", "前": "before", "前后": "both"}
# 指令 命令名 键=值 …：这一步由内置的机器人（ROBOT）跑命令表里的命令，不用写角色、不调模型。
# 值可以写 {变量}（整个值是一个变量时保留结构）；值里不能有空格，有空格的先放进变量
_COMMAND = re.compile(r"^([a-z][a-z0-9_]*)((?:\s+[A-Za-z_]\w*=\S+)*)\s*$")
ROBOT = "ROBOT"
_JUMP = re.compile(r"^跳转\s+(\w+)\s+最大\s+(\d+)(?:\s+(用完继续))?\s*$")
_LABEL = re.compile(r"^标记\s*:\s*(\w+)\s*$")
_EACH = re.compile(r"^遍历\s+(\w+)\s+于\s+(.+)$")
_STORE = re.compile(r"^存储\s+(\w+)\s+(.+)$")
_CLEAR = re.compile(r"^清空\s+(\w+)\s*$")      # 清空 x：x 设成空列表（遍历里每一项重新收集）
_REF = re.compile(r"^[\w]+(?:\.[\w]+)*$")
# 文本 / 存储 可以写几项拼成一个对象：文本 module built arch.stack，存储 built name=module.name api=mcheck.interfaces_actual
# 每项是「引用」或「键=引用」（引用可带花括号），对象的键是引用原样或等号前的名字
# 引用后面可以跟 [字段,字段]：对象只留这几个字段，对象列表每一项只留这几个字段，如 modules=arch.modules[name,provides]
_PICK = re.compile(r"^(?:([A-Za-z_]\w*)=)?(?:\{([\w]+(?:\.[\w]+)*)\}|([\w]+(?:\.[\w]+)*))(?:\[(\w+(?:,\w+)*)\])?$")
# 角色清单 roster ENGINEER_LITE ENGINEER …：读这些卡的成本和说明，存成列表给派活的节点看
# 也可以写变量：角色清单 roster {roles}，入口脚本里 设 roles = A,B,C（逗号或空格分隔）
_ROSTER = re.compile(r"^角色清单\s+(\w+)\s+([A-Za-z{][\w ,{}]*)$")
_CARD = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
# 成本合计 spent assignment.tasks [预算 {budget}]：按每项的 agent 查卡的成本加总，和预算比
_COST = re.compile(r"^成本合计\s+(\w+)\s+(\S+)(?:\s+预算\s+(\S+))?\s*$")


def parse(script):
    rows = []
    for n, raw in enumerate(script.splitlines(), 1):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if "\t" in raw[:len(raw) - len(raw.lstrip())]:
            raise DSLError(f"第 {n} 行：缩进请使用空格")
        rows.append((len(raw) - len(raw.lstrip()), raw.strip(), n))
    if rows and rows[0][0]:
        raise DSLError(f"第 {rows[0][2]} 行：顶层语句不能缩进")

    def block(pos, level):
        out = []
        while pos < len(rows) and rows[pos][0] == level:
            _, line, n = rows[pos]
            pos += 1
            children = []
            if pos < len(rows) and rows[pos][0] > level:
                children, pos = block(pos, rows[pos][0])
            out.append((line, n, children))
        if pos < len(rows) and rows[pos][0] > level:
            raise DSLError(f"第 {rows[pos][2]} 行：缩进层级不一致")
        return out, pos

    return block(0, 0)[0] if rows else []


def _scope_labels(nodes):
    """标记可以写在任何一层（最外层、如果、遍历的子块里），名字全脚本唯一。
    跳转只能跳到同一层或外层的标记：从外面跳进一个子块，循环变量、第几项都说不清，解析时就拒。
    返回 标记名 → 所在层的深度。"""
    labels = {}

    def scan(block, level):
        for line, n, children in block:
            m = _LABEL.fullmatch(line)
            if m:
                if children or m[1] in labels:
                    raise DSLError(f"第 {n} 行：标记重复或带有子块：{m[1]}")
                labels[m[1]] = level
            elif children and (line.startswith("如果 ") or _EACH.fullmatch(line)):
                scan(children, level + 1)

    scan(nodes, 0)

    # 标记都登记完了再核对跳转：每个跳转只能看见自己这一层和外层的标记
    def check(block, visible):
        here = {m[1] for line, _, _ in block for m in [_LABEL.fullmatch(line)] if m}
        visible = visible | here
        for line, n, children in block:
            j = _JUMP.fullmatch(line)
            if j and j[1] in labels and j[1] not in visible:
                raise DSLError(f"第 {n} 行：跳转 {j[1]} 只能跳到同一层或外层的标记，不能跳进别的子块")
            if children and (line.startswith("如果 ") or _EACH.fullmatch(line)):
                check(children, visible)

    check(nodes, set())
    return labels


def _plans(nodes):
    """收集遍历清单及匹配的成本表达式，不依赖运行时变量。"""
    plans, costs = {}, []

    def tasks(block):
        for line, n, children in block:
            if _EACH.fullmatch(line):
                continue  # 内层遍历有自己的逐项变量
            if line.startswith("如果 "):
                yield from tasks(children)
            elif children:
                yield line, {row.partition(" ")[0]: row.partition(" ")[2].strip()
                             for row, _, _ in children}

    def scan(block):
        for line, n, children in block:
            each = _EACH.fullmatch(line)
            if each:
                root, _, path = each[2].strip().partition(".")
                info = dict(path=path or None, each_line=n, var=each[1], nodes=[],
                            agent_field=None, content_field=None)
                for name, fields in tasks(children):
                    info["nodes"].append(name)
                    for field, target in (("角色", "agent_field"), ("任务", "content_field")):
                        value = fields.get(field, "")
                        # 任务 task.content，或 任务 {task.content}后面再接固定的说明
                        m = (re.fullmatch(re.escape(each[1]) + r"\.(\w+)", value)
                             or re.match(r"\{" + re.escape(each[1]) + r"\.(\w+)\}", value))
                        if m:
                            info[target] = m[1]
                plans[root] = info
            cost = _COST.fullmatch(line)
            if cost:
                costs.append(cost)
            scan(children)

    scan(nodes)
    for cost in costs:
        root, _, path = cost[2].partition(".")
        info = plans.get(root)
        if info is not None and info["path"] == (path or None):
            info.update(cost_target=cost[1], budget_expr=cost[3])
    return plans


def _item_key(item, plan_info):
    field = (plan_info or {}).get("content_field")
    # 内容字段缺失或为空时退回整项，免得各项指纹相同、逐项设置串到别的项上
    if field and isinstance(item, dict) and item.get(field) not in (None, ""):
        text = to_text(item.get(field))
    else:
        text = json.dumps(item, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha1(text.encode("utf-8", errors="surrogatepass")).hexdigest()[:12]


class _Trace:
    """编排过程记录。每走一步追加一条事件，立刻整份写回 JSON（先写临时文件再替换），
    所以中途出错、进程被杀，已经走过的步骤也留在文件里。空跑（dry_run）不写文件。

    文件：<工作目录>/runs/<YYYYmmdd-HHMMSS>-<脚本名>.json，同一秒重名加 -2、-3。
    """

    def __init__(self, engine, name, script, path=None, keep=None):
        self.path = None
        self._t0 = time.time()
        refs = sorted(set(re.findall(r"\{(\w+)\}", script)))
        self.data = {
            "workflow": name, "workdir": str(engine.workdir), "status": "running",
            "started": _stamp(), "finished": None, "seconds": None, "error": None,
            "inputs": {k: engine.lookup(k) for k in refs if engine.lookup(k) is not None},
            "script": script, "pid": os.getpid(), "updated": None, "events": []}
        if keep:
            # 回放：同一份文件从头重写，开始时间沿用，记一次第几回继续
            self.data["started"] = keep.get("started", self.data["started"])
            self.data["resumes"] = keep.get("resumes", 0) + 1
        if path is not None:
            self.path = Path(path)
        elif not getattr(engine, "dry_run", False):
            folder = Path(engine.workdir) / "runs"
            folder.mkdir(parents=True, exist_ok=True)
            base = time.strftime("%Y%m%d-%H%M%S") + "-" + re.sub(r"[^\w.-]", "_", name)
            path, i = folder / f"{base}.json", 1
            while path.exists():
                i += 1
                path = folder / f"{base}-{i}.json"
            self.path = path
        self.save()

    def add(self, **event):
        event = {"seq": len(self.data["events"]) + 1, **event}
        self.data["events"].append(event)
        self.save()
        return event

    def update(self, event, **fields):
        """原地改一条已经写进去的事件（任务从 running 变成 ok/error 时用）。"""
        event.update(fields)
        self.save()
        return event

    def finish(self, status, error=None):
        self.data.update(status=status, error=error, finished=_stamp(),
                         seconds=round(time.time() - self._t0, 1))
        self.save()

    def save(self):
        if self.path is None:
            return
        self.data["updated"] = _stamp()
        # 已经花掉的成本：真跑过（成功或失败）的任务节点按卡的 cost 加总。回放的事件是原样搬回来的，
        # 带着当初的 cost，照算（那次确实花了）；外部交的结果没有 cost，不算
        costs = [e["cost"] for e in self.data["events"]
                 if e.get("type") == "task" and e.get("status") in ("ok", "error", "review", "rejected")
                 and isinstance(e.get("cost"), (int, float))]
        if costs:
            self.data["cost_spent"] = round(sum(costs), 3)
        # 实际费用：claude 自己报的（按 API 标价估算；Max 订阅不按这个计费），加上工具内部的花费。
        # 只有 claude 后端有；goose（GLM）的拿不到，计为未知
        usd = [e["usage"]["total_usd"] for e in self.data["events"]
               if e.get("type") == "task" and isinstance(e.get("usage"), dict)
               and isinstance(e["usage"].get("total_usd"), (int, float))]
        if usd:
            self.data["usd_spent"] = round(sum(usd), 4)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2, default=str),
                       encoding="utf-8")
        os.replace(tmp, self.path)


def _stamp():
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def run(engine, script, call_agent, name="workflow", describe=None, load_format=None,
        check_format=None, card_info=None):
    """engine._wf_control 有值时，每个任务节点怎么跑由外部决定（见 tools/workflow_ctl.py）：
    回放记录里的结果、用外部交来的结果、按默认或覆盖的模型/角色卡跑，或者停下等待。"""
    nodes = parse(script)
    plans = _plans(nodes)
    producer = {}
    each_stack = []
    ctl = getattr(engine, "_wf_control", None)
    if ctl is not None:
        ctl.claim()
    trace = _Trace(engine, name, script, path=ctl.path if ctl else None,
                   keep=ctl.old if ctl else None)
    if ctl is not None:
        ctl.attach(trace)
    steps = [0]
    allowed_roles = []        # 最近一次「角色清单」的卡名；成本合计用它挡住清单外的卡
    engine.store("workflow_trace", str(trace.path) if trace.path else "")
    labels = _scope_labels(nodes)       # 标记名 → 所在层的深度（最外层 0）
    jumps = {}
    depth = [0]                         # 正在执行的那一层的深度
    each_depths = []                    # 和 each_stack 对齐：每个遍历的子块在第几层

    def run_block(block, level):
        """一层语句按顺序执行。跳转的目标在这一层就在这里接住，否则往外抛给外层。"""
        here = {m[1]: i for i, (line, _, _) in enumerate(block) for m in [_LABEL.fullmatch(line)] if m}
        pc = 0
        while pc < len(block):
            depth.append(level)
            try:
                execute([block[pc]])
            except _Jump as jump:
                if jump.target not in here:
                    raise
                pc = here[jump.target]
                continue
            finally:
                depth.pop()
            pc += 1

    def resolve(raw):
        raw = raw.strip()
        if raw.startswith("{") and raw.endswith("}") and raw.count("{") == 1:
            value = engine.lookup(raw[1:-1])
            if value is not None:
                return value
        if _REF.fullmatch(raw):
            value = engine.lookup(raw)
            if value is not None:
                return value
        return engine.expand(raw)

    def pick(raw, n, what):
        """几项拼成对象；不是这种写法返回 None（按原来的单值处理）"""
        tokens = raw.split()
        found = [_PICK.fullmatch(t) for t in tokens]
        if not tokens or not all(found):
            return None
        named = any(m[1] or m[4] for m in found)
        if len(tokens) < 2 and not named:
            return None
        values = [engine.lookup(m[2] or m[3]) for m in found]
        if not named and all(v is None for v in values):
            return None  # 一项都取不到：是普通的几个词，不是引用
        out = {}
        for m, v in zip(found, values):
            ref = m[2] or m[3]
            key = m[1] or ref
            if key in out:
                raise DSLError(f"第 {n} 行：{what}里 {key} 写了两次")
            if v is None:
                raise DSLError(f"第 {n} 行：{what}里的 {ref} 没有值")
            if m[4]:
                keys = m[4].split(",")

                def only(x, ref=ref):
                    if not isinstance(x, dict):
                        raise DSLError(f"第 {n} 行：{what}里的 {ref}[…] 只能用在对象或对象列表上")
                    return {k: x[k] for k in keys if k in x}
                v = [only(x) for x in v] if isinstance(v, list) else only(v)
            out[key] = v
        return out

    def execute(nodes):
        for line, n, children in nodes:
            engine._at = n - 1
            if engine.usage.limited:
                spent = engine.usage.over()
                if spent:
                    raise DSLError(f"第 {n} 行：预算用完：{spent}")
            if _LABEL.fullmatch(line):
                if children:
                    raise DSLError(f"第 {n} 行：标记不能带子块")
                continue
            m = _JUMP.fullmatch(line)
            if m:
                if children:
                    raise DSLError(f"第 {n} 行：跳转不能带子块")
                target, max_count = m[1], int(m[2])
                if target not in labels or not 1 <= max_count <= 1000:
                    raise DSLError(f"第 {n} 行：跳转目标或最大次数无效")
                # 次数按「目标所在那一层」的每一轮分开算：遍历里的返工循环，每一项各自最多 max 次。
                # 包住目标那一层的遍历才算进去；目标在遍历外面时，跳过去就离开了遍历，不按项分开。
                key = (n,) + tuple((e["each_line"], e["index"]) for e, d in zip(each_stack, each_depths)
                                   if d <= labels[target])
                jumps[key] = jumps.get(key, 0) + 1
                exhausted = jumps[key] > max_count
                if exhausted and not m[3]:
                    raise DSLError(f"第 {n} 行：跳转 {target} 超过最大 {max_count} 次")
                event = dict(type="jump_exhausted" if exhausted else "jump",
                             line=n, target=target, count=jumps[key], max=max_count)
                if len(key) > 1:
                    event["item"] = {"index": each_stack[-1]["index"], "total": each_stack[-1]["total"]}
                trace.add(**event)
                if exhausted:
                    continue
                raise _Jump(target)
            if line.startswith("如果 "):
                if not children:
                    raise DSLError(f"第 {n} 行：如果缺少子块")
                cond = re.sub(r"(?<![\w{])([A-Za-z_][\w]*(?:\.[\w]+)+)(?![\w}])",
                              lambda x: "{" + x[1] + "}", line[3:])
                ok = bool(engine._eval_condition(cond, n - 1))
                trace.add(type="if", line=n, cond=line[3:].strip(), value=ok)
                if ok:
                    run_block(children, depth[-1] + 1)
                continue
            m = _EACH.fullmatch(line)
            if m:
                if not children:
                    raise DSLError(f"第 {n} 行：遍历缺少子块")
                items = resolve(m[2])
                if isinstance(items, str) and not isinstance(items, Unexpanded):
                    items = split_items(items)       # 「A,B,C」这样的逗号串当列表（如参会名单）
                if not isinstance(items, list):
                    raise DSLError(f"第 {n} 行：遍历需要列表：{m[2]}")
                root, _, path = m[2].strip().partition(".")
                src = producer.get(root)
                source = {"source_step": src[0]} if src else {}
                trace.add(type="each", line=n, var=m[1], source=m[2].strip(), count=len(items),
                          record=root, path=path or None, **source)
                for i, item in enumerate(items, 1):
                    each_stack.append(dict(index=i, total=len(items), each_line=n, record=root,
                                           source_step=src[0] if src else None,
                                           key=_item_key(item, plans.get(root))))
                    each_depths.append(depth[-1] + 1)
                    try:
                        engine.store(m[1], item)
                        run_block(children, depth[-1] + 1)
                    finally:
                        each_stack.pop()
                        each_depths.pop()
                continue
            m = _CLEAR.fullmatch(line)
            if m:
                if children:
                    raise DSLError(f"第 {n} 行：清空不能带子块")
                engine.store(m[1], [])
                trace.add(type="clear", line=n, target=m[1])
                continue
            m = _STORE.fullmatch(line)
            if m:
                if children:
                    raise DSLError(f"第 {n} 行：存储不能带子块")
                old = engine.lookup(m[1])
                if old is None:
                    old = []
                    engine.store(m[1], old)
                if not isinstance(old, list):
                    raise DSLError(f"第 {n} 行：{m[1]} 不是列表")
                value = pick(m[2], n, "存储")
                old.append(resolve(m[2]) if value is None else value)
                trace.add(type="store", line=n, target=m[1], size=len(old))
                continue
            m = _ROSTER.fullmatch(line) or _COST.fullmatch(line)
            if m:
                if children:
                    raise DSLError(f"第 {n} 行：{line.split()[0]}不能带子块")
                if card_info is None:
                    raise DSLError(f"第 {n} 行：这个执行器不支持{line.split()[0]}")

                def card(role):
                    try:
                        info = card_info(engine, role)
                    except DSLError as e:
                        raise DSLError(f"第 {n} 行：{e}") from e
                    if info.get("cost") is None:
                        raise DSLError(f"第 {n} 行：角色 {role} 没有配置 cost")
                    return info

                if line.startswith("角色清单"):
                    names = [x for x in re.split(r"[,\s]+", to_text(engine.expand(m[2]))) if x]
                    bad = [x for x in names if not _CARD.fullmatch(x)]
                    if bad or not names:
                        raise DSLError(f"第 {n} 行：角色清单无效（变量没设？）：{m[2]} → {names}")
                    if len(set(names)) != len(names):
                        raise DSLError(f"第 {n} 行：角色清单里有重复的角色")
                    roster = [{k: v for k, v in card(x).items() if k != "model"} for x in names]
                    allowed_roles[:] = names
                    engine.store(m[1], roster)
                    trace.add(type="roster", line=n, target=m[1], roles=roster)
                    continue
                items = resolve(m[2])
                if not isinstance(items, list) or not all(isinstance(x, dict) for x in items):
                    raise DSLError(f"第 {n} 行：成本合计需要对象列表：{m[2]}")
                budget = None
                if m[3]:
                    raw = resolve(m[3])
                    try:
                        budget = float(raw)
                    except (TypeError, ValueError):
                        raise DSLError(f"第 {n} 行：预算不是数字：{raw!r}") from None
                    if budget.is_integer():
                        budget = int(budget)
                def checked_items():
                    for i, item in enumerate(items, 1):
                        role = item.get("agent")
                        if not isinstance(role, str) or not role:
                            raise DSLError(f"第 {n} 行：第 {i} 项没有 agent")
                        yield item

                summary = cost_summary(checked_items(), budget, allowed_roles, lambda role: card(role)["cost"])
                rows = summary["tasks"]
                total = summary["total"]
                outside = summary.get("not_in_roster", [])
                engine.store(m[1], summary)
                root = m[2].strip().partition(".")[0]
                rev = producer.get(root, (None, 0))[1]
                trace.add(type="cost", line=n, target=m[1], source=m[2].strip(), total=total,
                          budget=budget, status=summary["status"], not_in_roster=outside or None,
                          by_role={r["agent"]: sum(x["cost"] for x in rows if x["agent"] == r["agent"])
                                   for r in rows}, **({"list_rev": rev} if rev else {}))
                continue
            if children:
                fields, child_line_of = {}, {}
                for child_line, child_n, grandchildren in children:
                    key, sep, value = child_line.partition(" ")
                    if grandchildren or not sep or key not in _TASK_FIELDS or key in fields:
                        raise DSLError(f"第 {child_n} 行：任务块只能包含任务、角色、文本、记录、格式、指令各一项")
                    fields[key] = value.strip()
                    child_line_of[key] = child_n
                command = None
                if fields.get("指令"):
                    cm = _COMMAND.fullmatch(fields["指令"])
                    if not cm:
                        raise DSLError(f"第 {child_line_of['指令']} 行：指令写成「指令 命令名 键=值 …」，"
                                       f"值里不能有空格：{fields['指令']}")
                    if fields.get("角色") and fields["角色"] != ROBOT:
                        raise DSLError(f"第 {n} 行：写了指令的节点由机器人执行，不写角色")
                    args = {}
                    for pair in cm[2].split():
                        k, _, v = pair.partition("=")
                        if k in args:
                            raise DSLError(f"第 {child_line_of['指令']} 行：指令参数 {k} 写了两次")
                        args[k] = v
                    command = {"name": cm[1], "args": args}
                    fields["角色"] = ROBOT
                if not all(fields.get(x) for x in ("角色", "记录")):
                    raise DSLError(f"第 {n} 行：任务块需要角色（或指令）、记录")
                confirm_node = None
                if "确认" in fields:
                    confirm_node = _CONFIRM.get(fields["确认"])
                    if confirm_node is None:
                        raise DSLError(f"第 {child_line_of['确认']} 行：确认只能写 之后、之前 或 前后：{fields['确认']}")
                record = fields["记录"]
                if not _REF.fullmatch(record) or "." in record:
                    raise DSLError(f"第 {n} 行：记录名无效：{record}")
                task, role = to_text(resolve(fields.get("任务", line))), to_text(resolve(fields["角色"]))
                context = None
                if fields.get("文本"):
                    context = pick(fields["文本"], child_line_of["文本"], "文本")
                    if context is None:
                        context = resolve(fields["文本"])
                fmt = None
                if fields.get("格式"):
                    if load_format is None:
                        raise DSLError(f"第 {n} 行：这个执行器不支持「格式」")
                    fmt = load_format(engine, fields["格式"])
                steps[0] += 1
                request = dict(step=steps[0], line=n, name=line, role=role, task=task,
                               context=context, record=record)
                if fmt:
                    request["format"] = fmt[0]
                if each_stack:
                    request["item"] = dict(each_stack[-1])
                event_request = dict(request)
                if each_stack:
                    event_request["item"] = {k: v for k, v in request["item"].items() if k != "key"}
                # 只在用到时才多传参数：别的执行器（测试里的假 call_agent）签名不用跟着改
                extra = {"node": line, "fmt": fmt} if fmt else {}
                if command:
                    request["command"] = command
                    event_request["command"] = command
                    extra["command"] = command
                if confirm_node:
                    request["confirm_node"] = confirm_node
                decision = ctl.decide(request) if ctl is not None else {"action": "run"}
                action = decision["action"]
                # 这一步以前失败或被打回的尝试原样留在记录里。
                carry = decision.get("carry", decision.get("failed", []))
                for failed in carry:
                    trace.add(**{k: v for k, v in failed.items() if k != "seq"})
                metadata = {}
                if ctl is not None:
                    metadata["attempt"] = decision.get("attempt", len(carry) + 1)
                    if decision.get("notes"):
                        metadata["notes"] = decision["notes"]
                        extra["notes"] = decision["notes"]
                    if decision.get("confirm"):
                        metadata["confirm"] = decision["confirm"]
                    if "previous" in decision:
                        extra["previous"] = decision["previous"]

                def pending_context(pending):
                    if "item" in request:
                        pending["item"] = dict(event_request["item"])
                    root = request.get("item", {}).get("record", record)
                    info = plans.get(root)
                    if info is not None:
                        budget = None
                        if info.get("budget_expr"):
                            try:
                                budget = float(resolve(info["budget_expr"]))
                                if budget.is_integer():
                                    budget = int(budget)
                            except (TypeError, ValueError, LookupError):
                                pass  # 来源节点停下时预算可能尚未定义
                        pending["plan"] = dict(info, record=root, budget=budget,
                                               roster=list(allowed_roles), cost_target=info.get("cost_target"))

                def stop(use_role, use_model, last_error=None):
                    """停在这一步等外部：记一条 waiting 事件，pending 里放完整请求。"""
                    pending = dict(request, card=use_role, phase="before",
                                   reason="error" if last_error else decision.get("reason") or "step",
                                   attempt=metadata["attempt"] + (1 if last_error else 0),
                                   max_attempts=decision.get("max_attempts", 4),
                                   notes=decision.get("notes", []))
                    if last_error:
                        pending["last_error"] = last_error
                    if decision.get("override"):
                        pending["override"] = decision["override"]
                    if describe is not None:
                        try:
                            pending.update(describe(engine, use_role, task, context, model=use_model, **extra))
                        except Exception as e:      # 卡坏了也照样停下，让外部看到原因、换卡
                            pending["card_error"] = str(e)
                    pending_context(pending)
                    trace.add(type="task", **event_request, status="waiting", attempt=pending["attempt"])
                    trace.data.update(status="waiting", pending=pending)
                    trace.save()
                    raise ctl.pause()

                def stop_after(event):
                    """review 本身就是停点：保留结果，不 store，也不另记 waiting 事件。"""
                    pending = dict(request, card=event.get("role", role), phase="after",
                                   result=event["result"], attempt=event.get("attempt", 1),
                                   max_attempts=decision.get("max_attempts", 4), model=event.get("model"),
                                   reason=decision.get("reason"), notes=decision.get("notes", []))
                    if describe is not None:
                        try:
                            pending.update(describe(engine, pending["card"], task, context,
                                                    model=pending["model"], **extra))
                        except Exception as e:
                            pending["card_error"] = str(e)
                    pending_context(pending)
                    trace.data.update(status="waiting", pending=pending)
                    trace.save()
                    raise ctl.pause()

                if action == "hold":
                    event = trace.add(**{k: v for k, v in decision["event"].items() if k != "seq"})
                    stop_after(event)
                if action in ("replay", "release"):
                    old = {k: v for k, v in decision["event"].items() if k != "seq"}
                    result = decision.get("result", old["result"])
                    if decision.get("revise"):
                        old.update(result=result, **decision["revise"])
                    if action == "release":
                        old.update(status="ok", result=result,
                                   confirm=old.get("confirm", []) + decision.get("confirm", []))
                    trace.add(**old)
                    engine.store(record, result)
                    producer[record] = (steps[0], max((r["rev"] for r in old.get("revisions", [])), default=0))
                    continue
                if action == "result":
                    bad = check_format(fmt, decision["result"]) if fmt and check_format else []
                    if bad:
                        raise DSLError(f"第 {n} 行：外部交的结果不符合格式 {fmt[0]}：" + "；".join(bad[:5]))
                    trace.add(type="task", **event_request, started=_stamp(), status="ok", source="external",
                              model="external", seconds=0.0, result=decision["result"],
                              actor=decision.get("actor", "workflow_ctl"), **metadata)
                    engine.store(record, decision["result"])
                    producer[record] = (steps[0], 0)
                    continue
                use_role = decision.get("role") or role
                use_model = decision.get("model")
                if action == "wait":
                    stop(use_role, use_model)
                if action != "run":
                    raise DSLError(f"第 {n} 行：外部控制给了未知动作：{action}")
                t0, started = time.time(), _stamp()
                event = dict(type="task", **event_request, started=started, **metadata)
                if use_role != role:
                    event.update(role=use_role, default_role=role)
                if decision.get("by"):
                    event["source"] = decision["by"]
                if use_model:
                    event["model_override"] = use_model
                if decision.get("override"):
                    # 实际用的卡、模型和来源（execute / item / node / role …，见 workflow_ctl._Control._source）
                    event["override"] = decision["override"]
                # 先写一条进行中的事件：查看器在调用期间就能看到停在哪一步
                ev = trace.add(**event, status="running")
                engine._wf_last_call = {}
                engine._wf_on_call = lambda meta: trace.update(ev, **meta)
                try:
                    kw = dict(extra, model=use_model) if use_model else extra
                    result = call_agent(engine, use_role, task, context, **kw)
                except Exception as e:
                    trace.update(ev, **getattr(engine, "_wf_last_call", {}), status="error",
                                 error=str(e), seconds=round(time.time() - t0, 1))
                    if ctl is not None:
                        # 受控时节点失败不结束编排：停在这一步，外部决定重试、换模型换卡还是手交结果
                        stop(use_role, use_model, last_error=str(e))
                    raise
                finally:
                    engine._wf_on_call = None
                review = ctl is not None and decision.get("after", False)
                review_meta = {"notes": decision.get("notes", []), "confirm": decision.get("confirm", [])} if review else {}
                trace.update(ev, **getattr(engine, "_wf_last_call", {}), status="review" if review else "ok",
                             result=result, seconds=round(time.time() - t0, 1), **review_meta)
                if review:
                    stop_after(ev)
                engine.store(record, result)
                producer[record] = (steps[0], 0)
                continue
            raise DSLError(f"第 {n} 行：看不懂的编排语句：{line}")

    class _Jump(Exception):
        def __init__(self, target):
            self.target = target

    try:
        run_block(nodes, 0)
    except BaseException as e:
        if getattr(e, "wf_pause", False):
            raise
        trace.finish("error", f"{type(e).__name__}: {e}")
        raise
    trace.data.pop("pending", None)
    trace.finish("done")
    return "\n".join(engine.output)
