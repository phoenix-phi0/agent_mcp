"""测试辅助：按资料块协议读取任务书。

本模块只按协议文字解析，不 import task_prompt.render，用来检查渲染结果。
头行正则、结束串都是协议的字面量，这里刻意不复用生产代码，避免测试和实现共用同一个错误。

协议：
- 资料块：头行 '<<<资料 origin=<o> kind=<k> entity=<e> src=<路径>:<行号> len=<N>'，
  头行换行后紧跟恰好 N 个码点的 text，再是 '\\n资料>>>\\n'。
- 需求块：头行 '<<<改动需求 len=N'，换行后 N 个码点的原文，再是 '\\n改动需求>>>\\n'。
- 不靠结束标记找块边界：按 len 取 text，之后从块尾继续找下一个行首的 '<<<资料 ' 头行。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Tuple

_DATA_HEAD = "<<<资料 "
_DATA_TAIL = "\n资料>>>\n"
_NEED_HEAD = "<<<改动需求 "
_NEED_TAIL = "\n改动需求>>>\n"

_DATA_RE = re.compile(
    r"^<<<资料 origin=(\S+) kind=(\S+) entity=(.*) src=(.*):(\d+) len=(\d+)$"
)
_NEED_RE = re.compile(r"^<<<改动需求 len=(\d+)$")


@dataclass
class FactBlock:
    origin: str
    kind: str
    entity: str
    src: str
    length: int
    text: str


def _line_start_index(prompt: str, token: str, pos: int = 0) -> int:
    """从 pos 起找第一个位于行首（文首或前一字符是换行）的 token，找不到返回 -1。"""
    i = prompt.find(token, pos)
    while i != -1 and i != 0 and prompt[i - 1] != "\n":
        i = prompt.find(token, i + 1)
    return i


def _header_line(prompt: str, start: int) -> Tuple[str, int]:
    """返回头行文字（不含换行）和 text 起点（换行之后）。"""
    nl = prompt.find("\n", start)
    if nl == -1:
        raise ValueError("头行之后没有换行")
    return prompt[start:nl], nl + 1


def _take_body(prompt: str, start: int, length: int, tail: str, what: str) -> Tuple[str, int]:
    """按 len 取 text，并校验 text 之后紧跟结束串。返回 (text, 结束串之后的位置)。"""
    text_end = start + length
    if text_end > len(prompt) or not prompt.startswith(tail, text_end):
        raise ValueError("%s：text 之后不是 %r（len=%d 与内容不符）" % (what, tail, length))
    return prompt[start:text_end], text_end + len(tail)


def _read_need(prompt: str) -> Optional[Tuple[int, int, str]]:
    """读取第一个行首的需求块，返回 (块起点, 块终点, 原文)；没有需求块返回 None。"""
    s = _line_start_index(prompt, _NEED_HEAD)
    if s == -1:
        return None
    head, body = _header_line(prompt, s)
    m = _NEED_RE.match(head)
    if not m:
        raise ValueError("需求块头行格式不对：%r" % head)
    text, end = _take_body(prompt, body, int(m.group(1)), _NEED_TAIL, "需求块")
    return s, end, text


def parse_fact_blocks(prompt: str) -> list:
    """按出现顺序返回 prompt 里全部资料块。需求块范围先整段跳过。"""
    need = _read_need(prompt)
    skip = (need[0], need[1]) if need is not None else None
    blocks = []
    pos = 0
    while True:
        s = _line_start_index(prompt, _DATA_HEAD, pos)
        if s == -1:
            break
        if skip is not None and skip[0] <= s < skip[1]:
            pos = skip[1]
            continue
        head, body = _header_line(prompt, s)
        m = _DATA_RE.match(head)
        if not m:
            raise ValueError("资料块头行格式不对：%r" % head)
        length = int(m.group(6))
        text, end = _take_body(prompt, body, length, _DATA_TAIL, "资料块")
        blocks.append(
            FactBlock(
                origin=m.group(1),
                kind=m.group(2),
                entity=m.group(3),
                src=m.group(4) + ":" + m.group(5),
                length=length,
                text=text,
            )
        )
        pos = end
    return blocks


def parse_need_block(prompt: str) -> str:
    """返回 prompt 里需求块的原文；没有需求块抛 ValueError。"""
    need = _read_need(prompt)
    if need is None:
        raise ValueError("prompt 里没有需求块")
    return need[2]


# ---------------------------------------------------------------- CLI 辅助
# parse_last_line：取 CLI 标准输出的最后一个非空行并按 JSON 解析。
# fact_traceable：检查一条资料事实能否回到 CONTRACT.json 或源文件里的出处。
# 协议字面量（CONTRACT.json 文件名）与生产代码分开写，作为独立的测试 oracle。

_CONTRACT_NAME = "CONTRACT.json"
_EOL_RE = re.compile(r"\r\n|\n|\r")
_JSON_KEY_RE = re.compile(r"(\w+)|\[(\d+)\]")
_MISSING = object()


def parse_last_line(stdout: str) -> dict:
    """取 stdout 按 '\\n' 切开后的最后一个非空行，json.loads 后返回。"""
    lines = [ln for ln in stdout.split("\n") if ln.strip()]
    return json.loads(lines[-1])


def _json_get(obj: object, ref: str) -> object:
    """按 'a.b[0].c' 形式的 JSON 路径取值；取不到返回 _MISSING，不抛。"""
    cur = obj
    for m in _JSON_KEY_RE.finditer(ref):
        name, index = m.group(1), m.group(2)
        try:
            if index is not None:
                if not isinstance(cur, list):
                    return _MISSING
                cur = cur[int(index)]
            else:
                if not isinstance(cur, dict):
                    return _MISSING
                cur = cur[name]
        except (KeyError, IndexError, TypeError):
            return _MISSING
    return cur


def _traceable_in_contract(root: Path, block: FactBlock, line: int) -> bool:
    from task_prompt import contract_adapter

    contract = contract_adapter.load_contract(root)
    if contract is None:
        return False
    data = json.loads(contract.raw)
    for ref, (ref_line, _col) in contract.positions.items():
        if ref_line != line:
            continue
        value = _json_get(data, ref)
        if isinstance(value, str) and value == block.text:
            return True
    return False


def _traceable_in_source(root: Path, block: FactBlock, line: int, path: str) -> bool:
    raw = (root / path).read_bytes().decode("utf-8")
    if raw.startswith("﻿"):
        raw = raw[1:]
    # 每行的起点：文首，以及每个行结束符之后的位置（\r\n 作为一个结束符）。
    starts = [0] + [m.end() for m in _EOL_RE.finditer(raw)]
    if line < 1 or line > len(starts):
        return False
    start = starts[line - 1]
    end = starts[line] if line < len(starts) else len(raw) + 1
    text = block.text
    for p in range(start, end):
        if raw.startswith(text, p):
            return True
    return False


def fact_traceable(root: Path, block: FactBlock) -> bool:
    """块的 text 能否在 block.src 指向的出处找到。

    CONTRACT.json：按 positions 取同一行的 JSON 路径，解码值等于 text 即可。
    其它路径：只在 src 行内的起点位置检查 text 原样出现，不从该行往后搜索。
    """
    root = Path(root)
    path, line_text = block.src.rsplit(":", 1)
    line = int(line_text)
    if path == _CONTRACT_NAME:
        return _traceable_in_contract(root, block, line)
    return _traceable_in_source(root, block, line, path)
