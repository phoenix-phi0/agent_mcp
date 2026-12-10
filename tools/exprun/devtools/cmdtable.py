"""命令表片段合并与按表渲染工具（测试与合并前检查用）。"""

from __future__ import annotations

import copy
import fnmatch
import json
import pathlib
import re
import shlex
import sys
from typing import Any

_DEFAULT_EXPRUN_PY = "/workspace/agent_mcp/workflow_demo/work/exprun2/exprun.py"
_DEFAULT_STATE_DIR = "/workspace/agent_mcp/workflow_demo/work/exprun2/.exprun_state"


def _rewrite_step(step: str, exprun_py: pathlib.Path, state_dir: pathlib.Path) -> str:
    """将命令模板中固定的 exprun.py 路径与 --state-dir 替换为传入值。"""
    py_q = shlex.quote(str(exprun_py))
    sd_q = shlex.quote(str(state_dir))
    if _DEFAULT_EXPRUN_PY in step or _DEFAULT_STATE_DIR in step:
        return step.replace(_DEFAULT_EXPRUN_PY, py_q).replace(_DEFAULT_STATE_DIR, sd_q)
    tokens = shlex.split(step)
    if tokens and tokens[0].endswith("exprun.py"):
        tokens[0] = str(exprun_py)
    for i in range(len(tokens) - 1):
        if tokens[i] == "--state-dir":
            tokens[i + 1] = str(state_dir)
            break
    return " ".join(shlex.quote(t) for t in tokens)


def build_temp_table(
    base_table: pathlib.Path,
    fragment: pathlib.Path,
    state_dir: pathlib.Path,
    exprun_py: pathlib.Path,
    out: pathlib.Path,
) -> dict:
    """只读 base_table 与 fragment，合并并替换 exprun.py 与 state_dir 后写到 out。"""
    base_path = pathlib.Path(base_table)
    frag_path = pathlib.Path(fragment)
    out_path = pathlib.Path(out)
    if out_path.resolve() == base_path.resolve():
        raise ValueError("out cannot be the same file as base_table")

    table: dict[str, Any] = json.loads(base_path.read_text(encoding="utf-8"))
    frag: dict[str, Any] = json.loads(frag_path.read_text(encoding="utf-8"))

    commands: list[dict[str, Any]] = table.setdefault("commands", [])
    existing_names = {cmd["name"] for cmd in commands}

    entries: dict[str, dict[str, Any]] = frag.get("entries", {})
    for entry_name, entry in entries.items():
        if entry_name in existing_names:
            raise ValueError(f"duplicate command name: {entry_name}")
        existing_names.add(entry_name)
        copied = copy.deepcopy(entry)
        copied["steps"] = [
            _rewrite_step(s, pathlib.Path(exprun_py), pathlib.Path(state_dir))
            for s in copied.get("steps", [])
        ]
        commands.append(copied)

    callers = table.setdefault("callers", {})
    workflow_cfg = callers.setdefault("workflow", {})
    allow: list[str] = workflow_cfg.setdefault("allow", [])
    allow_set = set(allow)
    for name in frag.get("workflow_allow", []):
        if name not in allow_set:
            allow.append(name)
            allow_set.add(name)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(table, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return table


def _validate_path(value: Any, spec: dict[str, Any], cwd: pathlib.Path, name: str) -> str:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ValueError(f"{name}: expected nonempty path")
    p = pathlib.Path(value)
    if ".." in p.parts:
        raise ValueError(f"{name}: .. is forbidden")
    resolved = (cwd / p).resolve()
    if any(
        fnmatch.fnmatchcase(str(resolved), pattern)
        or fnmatch.fnmatchcase(resolved.name, pattern)
        for pattern in spec.get("deny", [])
    ):
        raise ValueError(f"{name}: path is denied")
    roots = [pathlib.Path(x).resolve() for x in spec.get("roots", [str(cwd)])]
    if not any(resolved == root or root in resolved.parents for root in roots):
        raise ValueError(f"{name}: path must be under an allowed root")
    patterns = spec.get("glob", "*")
    if isinstance(patterns, str):
        patterns = [patterns]
    candidates = [
        resolved.relative_to(root).as_posix()
        for root in roots
        if resolved == root or root in resolved.parents
    ]
    if not any(
        fnmatch.fnmatchcase(s, pattern)
        or ("**/" in pattern and fnmatch.fnmatchcase(s, pattern.replace("**/", "")))
        for s in candidates
        for pattern in patterns
    ):
        raise ValueError(f"{name}: path must match {patterns}")
    return str(resolved)


def _validate_text(value: Any, spec: dict[str, Any], name: str) -> None:
    max_len = spec.get("max_len", 8000)
    if not isinstance(value, str) or len(value) > max_len or "\x00" in value:
        raise ValueError(f"{name}: expected text max_len={max_len}")
    if "pattern" in spec and re.fullmatch(spec["pattern"], value) is None:
        raise ValueError(f"{name}: expected format {spec['pattern']}")


def _validate_params(command: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    """按 tools/cmd.py:276-308 规则校验并归一化参数。"""
    if not isinstance(params, dict):
        raise ValueError("params: expected object")
    specs: dict[str, dict[str, Any]] = command.get("params", {})
    unknown = set(params) - set(specs)
    if unknown:
        raise ValueError(f"{sorted(unknown)[0]}: unknown parameter")

    cwd = pathlib.Path(command.get("cwd", ".")).resolve()
    values: dict[str, Any] = {}
    for name, spec in specs.items():
        if name not in params:
            if "default" in spec:
                value = spec["default"]
            elif spec.get("required"):
                raise ValueError(f"{name}: required")
            else:
                continue
        else:
            value = params[name]

        typ = spec["type"]
        if typ in ("path_list", "text_list") and isinstance(value, str):
            value = [value]
        if typ == "path":
            value = _validate_path(value, spec, cwd, name)
        elif typ == "path_list":
            if not isinstance(value, list) or (spec.get("required") and not value):
                raise ValueError(
                    f"{name}: expected {'nonempty ' if spec.get('required') else ''}path list"
                )
            if len(value) > spec.get("max_items", 100000):
                raise ValueError(f"{name}: too many paths")
            value = [_validate_path(v, spec, cwd, name) for v in value]
        elif typ == "int":
            if (
                type(value) is not int
                or value < spec.get("min", -sys.maxsize)
                or value > spec.get("max", sys.maxsize)
            ):
                raise ValueError(
                    f"{name}: expected integer in {spec.get('min', '-∞')}..{spec.get('max', '∞')}"
                )
        elif typ == "enum":
            if not isinstance(value, str) or value not in spec["values"]:
                raise ValueError(f"{name}: expected one of {spec['values']}")
        elif typ == "text":
            _validate_text(value, spec, name)
        elif typ == "text_list":
            most = spec.get("max_items", 20)
            if (
                not isinstance(value, list)
                or (spec.get("required") and not value)
                or len(value) > most
            ):
                raise ValueError(
                    f"{name}: expected {'nonempty ' if spec.get('required') else ''}text list max_items={most}"
                )
            for item in value:
                _validate_text(item, spec, name)
        elif typ == "bool":
            if type(value) is not bool:
                raise ValueError(f"{name}: expected bool")
        elif typ == "object":
            if not isinstance(value, dict):
                raise ValueError(f"{name}: expected object")
        else:
            raise ValueError(f"{name}: unsupported type {typ}")
        values[name] = value
    return values


def render_command(table: dict, name: str, params: dict) -> list[str]:
    """按命令表规则校验参数并渲染为 argv 列表（不执行）。"""
    command = next(
        (c for c in table.get("commands", []) if c.get("name") == name),
        None,
    )
    if command is None:
        raise KeyError(name)

    values = _validate_params(command, params)
    specs: dict[str, dict[str, Any]] = command.get("params", {})
    steps = command.get("steps", [])
    if not steps:
        raise ValueError(f"{name}: command has no steps")

    tokens = shlex.split(steps[0])
    argv: list[str] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if (
            i + 1 < len(tokens)
            and tok.startswith("--")
            and tokens[i + 1].startswith("{")
            and tokens[i + 1].endswith("}")
        ):
            key = tokens[i + 1][1:-1]
            if key in specs:
                if key not in values:
                    i += 2
                    continue
                val = values[key]
                if specs[key]["type"] == "bool":
                    if val:
                        argv.append(tok)
                elif isinstance(val, list):
                    argv.append(tok)
                    argv.extend(str(x) for x in val)
                else:
                    argv.append(tok)
                    argv.append(str(val))
                i += 2
                continue
        if tok.startswith("{") and tok.endswith("}"):
            key = tok[1:-1]
            if key in specs:
                if key in values:
                    val = values[key]
                    if isinstance(val, list):
                        argv.extend(str(x) for x in val)
                    else:
                        argv.append(str(val))
                i += 1
                continue
        argv.append(tok)
        i += 1
    return argv
