"""`.wf` 流程文件静态解析器（只做静态解析，不执行任何节点）。"""

from __future__ import annotations

import pathlib
import re
from typing import Any

_TASK_FIELDS = {"任务", "角色", "文本", "记录", "格式", "指令", "确认"}
_CONFIRM = {"之后": "after", "后": "after", "之前": "before", "前": "before", "前后": "both"}
_COMMAND = re.compile(r"^([a-z][a-z0-9_]*)((?:\s+[A-Za-z_]\w*=\S+)*)\s*$")
_ROBOT = "ROBOT"
_JUMP = re.compile(r"^跳转\s+(\w+)\s+最大\s+(\d+)(?:\s+(用完继续))?\s*$")
_LABEL = re.compile(r"^标记\s*:\s*(\w+)\s*$")
_EACH = re.compile(r"^遍历\s+(\w+)\s+于\s+(.+)$")
_STORE = re.compile(r"^存储\s+(\w+)\s+(.+)$")
_CLEAR = re.compile(r"^清空\s+(\w+)\s*$")
_REF = re.compile(r"^[\w]+(?:\.[\w]+)*$")
_ROSTER = re.compile(r"^角色清单\s+(\w+)\s+([A-Za-z{][\w ,{}]*)$")
_COST = re.compile(r"^成本合计\s+(\w+)\s+(\S+)(?:\s+预算\s+(\S+))?\s*$")


def _parse_blocks(script: str) -> list[tuple[str, int, list[Any]]]:
    rows: list[tuple[int, str, int]] = []
    for n, raw in enumerate(script.splitlines(), 1):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if "\t" in raw[: len(raw) - len(raw.lstrip())]:
            raise ValueError(f"第 {n} 行：缩进请使用空格")
        rows.append((len(raw) - len(raw.lstrip()), raw.strip(), n))
    if not rows:
        raise ValueError("流程文件为空")
    if rows[0][0]:
        raise ValueError(f"第 {rows[0][2]} 行：顶层语句不能缩进")

    def block(pos: int, level: int) -> tuple[list[tuple[str, int, list[Any]]], int]:
        out: list[tuple[str, int, list[Any]]] = []
        while pos < len(rows) and rows[pos][0] == level:
            _, line, n = rows[pos]
            pos += 1
            children: list[tuple[str, int, list[Any]]] = []
            if pos < len(rows) and rows[pos][0] > level:
                children, pos = block(pos, rows[pos][0])
            out.append((line, n, children))
        if pos < len(rows) and rows[pos][0] > level:
            raise ValueError(f"第 {rows[pos][2]} 行：缩进层级不一致")
        return out, pos

    parsed, _ = block(0, 0)
    return parsed


def _collect_and_check_labels(nodes: list[tuple[str, int, list[Any]]]) -> dict[str, int]:
    labels: dict[str, int] = {}

    def scan(block: list[tuple[str, int, list[Any]]], level: int) -> None:
        for line, n, children in block:
            m = _LABEL.fullmatch(line)
            if m:
                if children or m[1] in labels:
                    raise ValueError(f"第 {n} 行：标记重复或带有子块：{m[1]}")
                labels[m[1]] = level
            elif line.startswith("标记"):
                raise ValueError(f"第 {n} 行：标记语法无效：{line}")
            elif children and (line.startswith("如果 ") or _EACH.fullmatch(line)):
                scan(children, level + 1)

    scan(nodes, 0)

    def check(block: list[tuple[str, int, list[Any]]], visible: set[str]) -> None:
        here = {m[1] for line, _, _ in block for m in [_LABEL.fullmatch(line)] if m}
        visible = visible | here
        for line, n, children in block:
            if line.startswith("跳转"):
                j = _JUMP.fullmatch(line)
                if not j or children:
                    raise ValueError(f"第 {n} 行：跳转语法无效：{line}")
                target, max_count = j[1], int(j[2])
                if target not in labels:
                    raise ValueError(f"第 {n} 行：跳转指向不存在的标记：{target}")
                if target not in visible:
                    raise ValueError(f"第 {n} 行：跳转 {target} 只能跳到同一层或外层的标记")
                if not 1 <= max_count <= 1000:
                    raise ValueError(f"第 {n} 行：跳转最大次数无效：{max_count}")
            elif children and (line.startswith("如果 ") or _EACH.fullmatch(line)):
                check(children, visible)

    check(nodes, set())
    return labels


def _parse_task_node(
    line: str, n: int, children: list[tuple[str, int, list[Any]]]
) -> dict[str, Any]:
    fields: dict[str, str] = {}
    child_line_of: dict[str, int] = {}
    for child_line, child_n, grandchildren in children:
        key, sep, value = child_line.partition(" ")
        if grandchildren or not sep or key not in _TASK_FIELDS or key in fields:
            raise ValueError(f"第 {child_n} 行：任务块只能包含任务、角色、文本、记录、格式、指令、确认各一项")
        fields[key] = value.strip()
        child_line_of[key] = child_n

    command_name: str | None = None
    if "指令" in fields:
        cm = _COMMAND.fullmatch(fields["指令"])
        if not cm:
            raise ValueError(f"第 {child_line_of['指令']} 行：指令格式无效：{fields['指令']}")
        if fields.get("角色") and fields["角色"] != _ROBOT:
            raise ValueError(f"第 {n} 行：写了指令的节点由机器人执行，不写角色")
        seen_args: set[str] = set()
        for pair in cm[2].split():
            k, _, _ = pair.partition("=")
            if k in seen_args:
                raise ValueError(f"第 {child_line_of['指令']} 行：指令参数 {k} 写了两次")
            seen_args.add(k)
        command_name = cm[1]
        fields["角色"] = _ROBOT

    if not all(fields.get(x) for x in ("角色", "记录")):
        raise ValueError(f"第 {n} 行：任务块需要角色（或指令）与记录")

    if "确认" in fields and fields["确认"] not in _CONFIRM:
        raise ValueError(f"第 {child_line_of['确认']} 行：确认只能写 之后、之前 或 前后：{fields['确认']}")

    record = fields["记录"]
    if not _REF.fullmatch(record) or "." in record:
        raise ValueError(f"第 {n} 行：记录名无效：{record}")

    role = fields["角色"]
    if command_name is not None:
        kind = "command"
    elif role == "HUMAN":
        kind = "human"
    else:
        kind = "agent"

    return {
        "kind": kind,
        "command": command_name,
        "format": fields.get("格式") or None,
        "next": [],
    }


def _dedupe(items: list[Any]) -> list[Any]:
    seen: set[Any] = set()
    out: list[Any] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def load_wf(path: pathlib.Path) -> dict:
    """静态解析 .wf 文件并返回控制流图，不执行任何节点。"""
    wf_path = pathlib.Path(path)
    try:
        script = wf_path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"无法按 UTF-8 解码流程文件：{wf_path}") from exc

    ast = _parse_blocks(script)
    _collect_and_check_labels(ast)

    nodes: dict[str, dict[str, Any]] = {}
    raw_next: dict[str, list[Any]] = {}
    sym_targets: dict[tuple[str, Any], list[Any]] = {}

    def build_block(block: list[tuple[str, int, list[Any]]], cont: list[Any]) -> list[Any]:
        cur = cont
        for line, n, children in reversed(block):
            m_label = _LABEL.fullmatch(line)
            if m_label:
                sym_targets[("LABEL", m_label[1])] = cur
                continue
            m_jump = _JUMP.fullmatch(line)
            if m_jump:
                targets: list[Any] = [("LABEL", m_jump[1])]
                if m_jump[3]:
                    targets.extend(cur)
                cur = _dedupe(targets)
                continue
            if line.startswith("如果"):
                if not line.startswith("如果 ") or not line[3:].strip():
                    raise ValueError(f"第 {n} 行：如果条件不能为空")
                if not children:
                    raise ValueError(f"第 {n} 行：如果缺少子块")
                body_entry = build_block(children, cur)
                cur = _dedupe(body_entry + cur)
                continue
            m_each = _EACH.fullmatch(line)
            if m_each:
                if not children:
                    raise ValueError(f"第 {n} 行：遍历缺少子块")
                each_sym = ("EACH_CONT", n)
                body_entry = build_block(children, [each_sym])
                sym_targets[each_sym] = _dedupe(body_entry + cur)
                cur = _dedupe(body_entry + cur)
                continue
            if line.startswith("遍历"):
                raise ValueError(f"第 {n} 行：遍历语法无效：{line}")
            if _CLEAR.fullmatch(line) or _STORE.fullmatch(line) or _ROSTER.fullmatch(line) or _COST.fullmatch(line):
                if children:
                    raise ValueError(f"第 {n} 行：{line.split()[0]}不能带子块")
                continue
            if children:
                node_id = f"L{n}:{line}"
                nodes[node_id] = _parse_task_node(line, n, children)
                raw_next[node_id] = cur
                cur = [node_id]
                continue
            raise ValueError(f"第 {n} 行：看不懂的编排语句：{line}")
        return cur

    top_entry = build_block(ast, [])

    def resolve_targets(targets: list[Any], visiting: set[Any] | None = None) -> list[str]:
        if visiting is None:
            visiting = set()
        out: list[str] = []
        for t in targets:
            if isinstance(t, str):
                out.append(t)
            else:
                if t in visiting:
                    continue
                visiting.add(t)
                out.extend(resolve_targets(sym_targets.get(t, []), visiting))
                visiting.remove(t)
        return _dedupe(out)

    start_candidates = resolve_targets(top_entry)
    if not start_candidates:
        raise ValueError("流程文件中没有可执行节点")

    for node_id in nodes:
        nodes[node_id]["next"] = resolve_targets(raw_next[node_id])

    return {"start": start_candidates[0], "nodes": nodes}
