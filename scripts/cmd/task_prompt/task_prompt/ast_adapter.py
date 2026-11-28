from __future__ import annotations

import ast
import bisect
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

from task_prompt import scope
from task_prompt.models import CodeSymbol, TaskFacts, entity_id

# 事实种类的排序顺序（同一行内）
KIND_ORDER = ('signature', 'docstring', 'example', 'raise', 'import')

_NEWLINE_RE = re.compile(r'\r\n|\r|\n')
_BOM = '﻿'


@dataclass
class FileScan:
    path: str
    facts: List[TaskFacts] = field(default_factory=list)
    symbols: Dict[str, str] = field(default_factory=dict)
    error: Optional[str] = None


class LineTable:
    """行以 \\n、\\r\\n、\\r 分隔（与 ast 一致，不用 str.splitlines）。"""

    def __init__(self, text: str) -> None:
        self.text = text
        starts = [0]
        ends: List[int] = []  # 每行内容的结束偏移（不含行结束符）
        for m in _NEWLINE_RE.finditer(text):
            ends.append(m.start())
            starts.append(m.end())
        ends.append(len(text))
        self.starts = starts
        self.ends = ends

    def offset_of(self, lineno: int, col_offset: int) -> int:
        """ast 的（行号, UTF-8 字节列偏移）转整个文本里的字符偏移。"""
        idx = lineno - 1
        if idx < 0:
            idx = 0
        if idx >= len(self.starts):
            return len(self.text)
        start = self.starts[idx]
        line = self.text[start:self.ends[idx]]
        raw = line.encode('utf-8', 'surrogatepass')
        return start + len(raw[:col_offset].decode('utf-8', 'ignore'))

    def line_of(self, offset: int) -> int:
        """字符偏移转行号（从 1 起）。"""
        return bisect.bisect_right(self.starts, offset)


_QUOTES = ('"', "'")
_OPEN = '([{'
_CLOSE = ')]}'


def header_text(text: str, start_offset: int) -> str:
    """从 def/async def/class 起点扫到首个括号深度为 0 的 ':'（含）。

    跳过字符串字面量（任意前缀、三引号、反斜杠转义）和 # 注释。
    """
    n = len(text)
    i = start_offset
    depth = 0
    while i < n:
        c = text[i]
        if c in _QUOTES:
            if text.startswith(c * 3, i):
                end = i + 3
                while end < n:
                    if text[end] == '\\':
                        end += 2
                        continue
                    if text.startswith(c * 3, end):
                        end += 3
                        break
                    end += 1
                else:
                    end = n
                i = min(end, n)
            else:
                end = i + 1
                while end < n:
                    ch = text[end]
                    if ch == '\\':
                        end += 3 if text.startswith('\r\n', end + 1) else 2
                        continue
                    if ch == c or ch in '\r\n':
                        end += 1
                        break
                    end += 1
                i = min(end, n)
            continue
        if c == '#':
            while i < n and text[i] not in '\r\n':
                i += 1
            continue
        if c in _OPEN:
            depth += 1
        elif c in _CLOSE:
            if depth > 0:
                depth -= 1
        elif c == ':' and depth == 0:
            return text[start_offset:i + 1]
        i += 1
    # 没找到（不应出现在能解析的源码里）：退回到起点所在行的内容
    m = _NEWLINE_RE.search(text, start_offset)
    return text[start_offset:m.start() if m else n]


def _collect(body: Sequence[ast.stmt], prefix: str,
             out: List[Tuple[str, str, ast.AST]]) -> None:
    for node in body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.append((prefix + node.name, 'function', node))
        elif isinstance(node, ast.ClassDef):
            q = prefix + node.name
            out.append((q, 'class', node))
            _collect(node.body, q + '.', out)


_FUNC_TYPES = (ast.FunctionDef, ast.AsyncFunctionDef)
_DEF_TYPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def _segment(text: str, table: LineTable, node: ast.AST) -> str:
    """节点在原文上的源码片段（不转换换行，列偏移按 UTF-8 字节转字符）。"""
    start = table.offset_of(node.lineno, node.col_offset)
    end = table.offset_of(node.end_lineno, node.end_col_offset)
    return text[start:end]


def _docstring_node(node: ast.AST) -> Optional[ast.Expr]:
    body = getattr(node, 'body', None)
    if not body:
        return None
    first = body[0]
    if (isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
            and isinstance(first.value.value, str)):
        return first
    return None


_PREFIX_RE = re.compile(r'[A-Za-z]*')


def _doc_body_end(seg: str) -> int:
    """docstring 片段里结束引号之前的偏移。"""
    i = _PREFIX_RE.match(seg).end()
    q = seg[i:i + 1]
    qlen = 3 if (q and seg.startswith(q * 3, i) and len(seg) - i >= 6) else 1
    return max(len(seg) - qlen, i)


def _examples(seg: str) -> List[Tuple[int, str]]:
    """docstring 片段里每个 '>>>' → （片段内偏移, text）。"""
    body = seg[:_doc_body_end(seg)]
    out: List[Tuple[int, str]] = []
    p = body.find('>>>')
    while p != -1:
        nl = _NEWLINE_RE.search(body, p)
        cur_end = nl.start() if nl else len(body)
        while nl is not None:
            pos = nl.end()
            nl2 = _NEWLINE_RE.search(body, pos)
            lend = nl2.start() if nl2 else len(body)
            line = body[pos:lend]
            if line.strip() == '' or line.lstrip().startswith('>>>'):
                break
            cur_end = lend
            nl = nl2
        out.append((p, body[p:cur_end]))
        p = body.find('>>>', p + 3)
    return out


def _walk_imports(node: ast.AST, owner: str, owners: Dict[int, str],
                  emit) -> None:
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.expr):
            continue
        if isinstance(child, (ast.Import, ast.ImportFrom)):
            emit(child, owner)
            continue
        sub = owners.get(id(child), owner) if isinstance(child, _DEF_TYPES) else owner
        _walk_imports(child, sub, owners, emit)


def _walk_raises(node: ast.AST, emit) -> None:
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.expr,) + _DEF_TYPES):
            continue
        if isinstance(child, ast.Raise):
            emit(child)
            continue
        _walk_raises(child, emit)


def _scan_text(path: str, text: str) -> FileScan:
    tree = ast.parse(text)
    table = LineTable(text)
    items: List[Tuple[str, str, ast.AST]] = []
    _collect(tree.body, '', items)
    symbols: Dict[str, str] = {}
    keyed: List[Tuple[int, int, int, TaskFacts]] = []
    seq = 0

    def add(lineno: int, kind: str, fact: TaskFacts) -> None:
        nonlocal seq
        keyed.append((lineno, KIND_ORDER.index(kind), seq, fact))
        seq += 1

    def make(kind: str, entity: str, ftext: str, lineno: int) -> None:
        add(lineno, kind, TaskFacts(
            kind=kind, entity=entity, text=ftext,
            src='%s:%d' % (path, lineno), origin='ast'))

    owners: Dict[int, str] = {}
    for qualname, kind, node in items:
        symbols[qualname] = kind
        entity = entity_id(path, qualname)
        owners[id(node)] = entity
        start = table.offset_of(node.lineno, node.col_offset)
        make('signature', entity, header_text(text, start), node.lineno)
        doc = _docstring_node(node)
        if doc is not None:
            seg = _segment(text, table, doc)
            make('docstring', entity, seg, doc.lineno)
            for p, ex in _examples(seg):
                line = doc.lineno + len(_NEWLINE_RE.findall(seg[:p]))
                make('example', entity, ex, line)
        if kind == 'function':
            _walk_raises(node, lambda r, e=entity: make(
                'raise', e, _segment(text, table, r), r.lineno))

    _walk_imports(tree, entity_id(path, '<module>'), owners,
                  lambda s, owner: make(
                      'import', owner, _segment(text, table, s), s.lineno))
    keyed.sort(key=lambda t: (t[0], t[1], t[2]))
    return FileScan(path=path, facts=[t[3] for t in keyed], symbols=symbols,
                    error=None)


def _scan_one(root: Path, rel: str) -> FileScan:
    if not isinstance(rel, str) or not rel.endswith('.py'):
        return FileScan(rel, [], {}, 'not_python')
    if not os.path.lexists(os.path.join(str(root), rel)):
        return FileScan(rel, [], {}, 'not_found')
    try:
        text = scope.read_text_raw(root, rel)
    except UnicodeDecodeError:
        return FileScan(rel, [], {}, 'decode_error')
    except ValueError:
        return FileScan(rel, [], {}, 'outside_root')
    except OSError:
        return FileScan(rel, [], {}, 'read_error')
    except Exception:
        return FileScan(rel, [], {}, 'read_error')
    if text.startswith(_BOM):
        text = text[1:]
    try:
        return _scan_text(rel, text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return FileScan(rel, [], {}, 'syntax_error')


def scan_files(root: Path, rel_paths: Sequence[str]) -> Dict[str, FileScan]:
    result: Dict[str, FileScan] = {}
    for rel in rel_paths:
        if not isinstance(rel, str) or rel in result:
            continue  # 非字符串路径不能当键，忽略（不抛异常）
        result[rel] = _scan_one(root, rel)
    return {k: result[k] for k in sorted(result, key=lambda x: str(x))}


def code_symbols(scans: Mapping[str, FileScan]) -> List[CodeSymbol]:
    out: List[CodeSymbol] = []
    for scan in scans.values():
        if scan.error is not None:
            continue
        sigs = {f.entity: f for f in scan.facts if f.kind == 'signature'}
        for qualname, kind in scan.symbols.items():
            entity = entity_id(scan.path, qualname)
            out.append(CodeSymbol(path=scan.path, qualname=qualname, kind=kind,
                                  entity=entity, signature=sigs.get(entity)))
    out.sort(key=lambda s: s.entity)
    return out
