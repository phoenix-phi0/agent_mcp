from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Optional, Tuple

__all__ = ['ParsedSig', 'parse_signature', 'signatures_equivalent']


@dataclass(frozen=True)
class ParsedSig:
    """签名文本解析结果（字段顺序即约定顺序）。"""

    qualname: str
    params: Tuple[str, ...]
    returns: Optional[str]
    has_parens: bool
    kinds: Tuple[str, ...]
    required: Tuple[bool, ...]
    defaults: Tuple[Optional[str], ...]
    annotations: Tuple[Optional[str], ...]
    is_class: bool
    bases: Tuple[str, ...]


# 开头的可选关键字：async def / def / class，后面必须不是标识符字符。
_KEYWORD_RE = re.compile(r'(?:async\s+def|def|class)(?![A-Za-z0-9_])')
_OPENERS = '([{'
_CLOSERS = ')]}'


def _is_ident_start(ch: str) -> bool:
    return ch == '_' or 'a' <= ch <= 'z' or 'A' <= ch <= 'Z'


def _is_ident_char(ch: str) -> bool:
    return _is_ident_start(ch) or '0' <= ch <= '9'


def _skip_ws(text: str, i: int) -> int:
    while i < len(text) and text[i].isspace():
        i += 1
    return i


def _string_end(text: str, i: int) -> int:
    """text[i] 是一段字符串字面量的开引号，返回字面量结束位置（ exclusive）。

    处理单引号、双引号、三引号；反斜杠转义下一个字符；未闭合时返回
    文本末尾（单引号串遇到换行也提前结束）。
    """
    quote = text[i]
    n = len(text)
    if text.startswith(quote * 3, i):
        j = i + 3
        while j < n:
            if text[j] == '\\':
                j += 2
                continue
            if text.startswith(quote * 3, j):
                return j + 3
            j += 1
        return n
    j = i + 1
    while j < n:
        ch = text[j]
        if ch == '\\':
            j += 2
            continue
        if ch == quote:
            return j + 1
        if ch == '\n' or ch == '\r':
            return j
        j += 1
    return n


def _matching_paren(text: str, open_i: int) -> Optional[int]:
    """返回与 text[open_i] 处 '(' 配平的 ')' 下标；不配平返回 None。"""
    depth = 0
    i = open_i
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == '"' or ch == "'":
            i = _string_end(text, i)
            continue
        if ch == '(':
            depth += 1
        elif ch == ')':
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return None


def _split_top_level(text: str) -> List[str]:
    """按顶层逗号切分：跳过 ()[]{} 嵌套和字符串字面量内的逗号。"""
    parts: List[str] = []
    depth = 0
    start = 0
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == '"' or ch == "'":
            i = _string_end(text, i)
            continue
        if ch in _OPENERS:
            depth += 1
        elif ch in _CLOSERS:
            if depth > 0:
                depth -= 1
        elif ch == ',' and depth == 0:
            parts.append(text[start:i])
            start = i + 1
        i += 1
    parts.append(text[start:])
    return parts


def _top_level_find(text: str, target: str) -> Optional[int]:
    """返回 target 首次出现在顶层（括号深度 0、字符串外）的下标；没有返回 None。"""
    depth = 0
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == '"' or ch == "'":
            i = _string_end(text, i)
            continue
        if ch in _OPENERS:
            depth += 1
        elif ch in _CLOSERS:
            if depth > 0:
                depth -= 1
        elif ch == target and depth == 0:
            return i
        i += 1
    return None


def _normalize(text: str) -> str:
    """去掉字面量以外的全部空白；字符串字面量（含前缀、引号、内容）原样保留。"""
    out: List[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == '"' or ch == "'":
            end = _string_end(text, i)
            out.append(text[i:end])
            i = end
            continue
        if ch.isspace():
            i += 1
            continue
        out.append(ch)
        i += 1
    return ''.join(out)


def _parse_qualname(text: str, i: int) -> Optional[Tuple[str, int]]:
    """从 text[i] 起解析点分标识符，返回 (名字, 结束下标)；解析不到返回 None。"""
    n = len(text)
    if i >= n or not _is_ident_start(text[i]):
        return None
    j = i
    while j < n and _is_ident_char(text[j]):
        j += 1
    while j + 1 < n and text[j] == '.' and _is_ident_start(text[j + 1]):
        j += 1
        while j < n and _is_ident_char(text[j]):
            j += 1
    return text[i:j], j


def _parse_params(inner: str) -> Optional[Tuple[Tuple[str, ...], Tuple[str, ...], Tuple[bool, ...], Tuple[Optional[str], ...], Tuple[Optional[str], ...]]]:
    """解析括号内的参数表，返回 (params, kinds, required, defaults, annotations)。

    某段参数解析不出合法名字时返回 None。空段（末尾逗号后）忽略。
    """
    params: List[str] = []
    kinds: List[str] = []
    required: List[bool] = []
    defaults: List[Optional[str]] = []
    annotations: List[Optional[str]] = []
    kw_only = False
    for raw in _split_top_level(inner):
        seg = raw.strip()
        if not seg:
            continue
        if seg == '/':
            # '/' 之前的参数改为仅位置参数。
            for idx, kind in enumerate(kinds):
                if kind == 'pos_or_kw':
                    kinds[idx] = 'pos_only'
            continue
        if seg == '*':
            kw_only = True
            continue
        eq = _top_level_find(seg, '=')
        if eq is not None:
            name_ann = seg[:eq]
            default = _normalize(seg[eq + 1:])
        else:
            name_ann = seg
            default = None
        colon = _top_level_find(name_ann, ':')
        if colon is not None:
            name_raw = name_ann[:colon]
            annotation = _normalize(name_ann[colon + 1:])
            if annotation == '':
                annotation = None
        else:
            name_raw = name_ann
            annotation = None
        name_raw = name_raw.strip()
        if name_raw.startswith('**'):
            stars = '**'
            bare = name_raw[2:].strip()
        elif name_raw.startswith('*'):
            stars = '*'
            bare = name_raw[1:].strip()
        else:
            stars = ''
            bare = name_raw
        if not bare or not _is_ident_start(bare[0]):
            return None
        for ch in bare:
            if not _is_ident_char(ch):
                return None
        if stars == '**':
            pname = '**' + bare
            kind = 'var_kw'
            req = False
        elif stars == '*':
            pname = '*' + bare
            kind = 'var_pos'
            req = False
            kw_only = True
        else:
            pname = bare
            kind = 'kw_only' if kw_only else 'pos_or_kw'
            req = default is None
        # 去掉开头的 self/cls（只看第一个参数）。
        if not params and stars == '' and pname in ('self', 'cls'):
            continue
        params.append(pname)
        kinds.append(kind)
        required.append(req)
        defaults.append(default)
        annotations.append(annotation)
    return (
        tuple(params),
        tuple(kinds),
        tuple(required),
        tuple(defaults),
        tuple(annotations),
    )


def parse_signature(text: str) -> Optional[ParsedSig]:
    """解析签名文本；无法识别返回 None。

    接受 ast 头部（def/async def/class 开头，末尾可带冒号，可多行）
    和自由文本签名（如 'UserService.login(a: str) -> dict'，无括号的
    类名也行）。括号不配平、首个记号不是标识符、名字后不是
    end / ':' / '(' 时返回 None。
    """
    if not isinstance(text, str):
        return None
    i = _skip_ws(text, 0)
    if i >= len(text):
        return None
    is_class = False
    match = _KEYWORD_RE.match(text, i)
    if match is not None:
        is_class = match.group(0) == 'class'
        i = _skip_ws(text, match.end())
    parsed = _parse_qualname(text, i)
    if parsed is None:
        return None
    qualname, i = parsed
    i = _skip_ws(text, i)
    if i >= len(text) or text[i] == ':':
        return ParsedSig(
            qualname, (), None, False, (), (), (), (), is_class, (),
        )
    if text[i] != '(':
        return None
    close = _matching_paren(text, i)
    if close is None:
        return None
    inner = text[i + 1:close]
    if is_class:
        bases = tuple(
            base
            for base in (
                _normalize(seg) for seg in _split_top_level(inner) if seg.strip()
            )
            if base
        )
        return ParsedSig(
            qualname, (), None, True, (), (), (), (), True, bases,
        )
    parsed_params = _parse_params(inner)
    if parsed_params is None:
        return None
    params, kinds, required, defaults, annotations = parsed_params
    returns: Optional[str] = None
    j = _skip_ws(text, close + 1)
    if text.startswith('->', j):
        rest = text[j + 2:]
        # 返回标注到头部冒号（首个顶层 ':'）为止；没有冒号则到末尾。
        colon = _top_level_find(rest, ':')
        if colon is not None:
            rest = rest[:colon]
        returns = _normalize(rest)
        if returns == '':
            returns = None
    return ParsedSig(
        qualname, params, returns, True, kinds, required, defaults,
        annotations, False, (),
    )


def signatures_equivalent(a: str, b: str) -> bool | None:
    """比较两段签名文本是否等价；无法比较返回 None。

    判断顺序：先看两边能否解析，再看 class 头部，最后按函数式写法
    比较。qualname 不参与比较。不抛异常，没有错误码。

    - 任一边 parse_signature 为 None → None。
    - 一边是 class 头部、另一边不是 → None。
    - 两边都是 class 头部 → bases 相等为 True，否则 False。
    - 两边都是函数式写法：任一边没有括号 → None；否则 params、
      kinds、required 须完全相等；同一下标位置的默认值在两边都
      存在且都不是 '...' 时须相等；同一下标位置的标注在两边都
      存在时须相等；两边都有 returns 时 returns 须相等。
    """
    left = parse_signature(a)
    right = parse_signature(b)
    if left is None or right is None:
        return None
    if left.is_class != right.is_class:
        return None
    if left.is_class:
        return left.bases == right.bases
    if not left.has_parens or not right.has_parens:
        return None
    if left.params != right.params:
        return False
    if left.kinds != right.kinds:
        return False
    if left.required != right.required:
        return False
    for default_left, default_right in zip(left.defaults, right.defaults):
        if (
            default_left is not None
            and default_right is not None
            and default_left != '...'
            and default_right != '...'
            and default_left != default_right
        ):
            return False
    for ann_left, ann_right in zip(left.annotations, right.annotations):
        if (
            ann_left is not None
            and ann_right is not None
            and ann_left != ann_right
        ):
            return False
    if (
        left.returns is not None
        and right.returns is not None
        and left.returns != right.returns
    ):
        return False
    return True
