"""两级禁传规则：对相对路径（或归档成员名）判级。

只看名字，不碰文件系统。规则只在本模块一处定义。
"""

from __future__ import annotations

import fnmatch
import re

from exprun.errors import ExprunError

FORBIDDEN = "forbidden"
CONTROLLED = "controlled"
OK = "ok"

_SEP_RE = re.compile(r"[/\\]")

# 永久禁传：任一段匹配（段已转小写）
_FORBIDDEN_SEG_PATTERNS: tuple[str, ...] = ("*_answers*",)
# 永久禁传：任一段以此前缀开头
_FORBIDDEN_SEG_PREFIXES: tuple[str, ...] = ("bucket_b",)
# 永久禁传：任一段等于此值，或文件名包含此子串
_FORBIDDEN_T240 = "t240"
# 永久禁传：任一目录段等于此值（目录下任何文件）
_FORBIDDEN_DIR = ".kaggle"
# 永久禁传：文件名匹配
_FORBIDDEN_NAME_PATTERNS: tuple[str, ...] = (
    ".env",
    ".env.*",
    ".netrc",
    "*.pem",
    "*.key",
    "id_rsa*",
    "id_ed25519*",
    "*credential*",
    "*secret*",
    "*token*",
    "kaggle.json",
)

# 受控：任一段等于此值
_CONTROLLED_SEGS: tuple[str, ...] = ("holdout", "holdout2")
# 受控：文件名匹配
_CONTROLLED_NAME_PATTERNS: tuple[str, ...] = ("bucket_a*.jsonl", "h800*.jsonl")


def classify(rel_posix_path: str) -> str:
    """对一条相对路径（或归档成员名）判级，返回 'forbidden'、'controlled' 或 'ok'。

    同时命中两级时返回 'forbidden'。匹配不区分大小写，路径同时按 '/' 与
    反斜杠拆段（过滤空段），最后一段当文件名。含不可编码字符（如孤立代理字符）
    时抛 ExprunError('INPUT_INVALID', {'field': 'path'})。
    """
    try:
        rel_posix_path.encode("utf-8")
    except UnicodeEncodeError:
        raise ExprunError("INPUT_INVALID", {"field": "path"}) from None

    segs = [s for s in _SEP_RE.split(rel_posix_path.lower()) if s]
    if not segs:
        return OK
    name = segs[-1]
    dirs = segs[:-1]

    if _is_forbidden(segs, dirs, name):
        return FORBIDDEN
    if _is_controlled(segs, name):
        return CONTROLLED
    return OK


def _is_forbidden(segs: list[str], dirs: list[str], name: str) -> bool:
    for seg in segs:
        if any(fnmatch.fnmatchcase(seg, p) for p in _FORBIDDEN_SEG_PATTERNS):
            return True
        if any(seg.startswith(prefix) for prefix in _FORBIDDEN_SEG_PREFIXES):
            return True
        if seg == _FORBIDDEN_T240:
            return True
    if _FORBIDDEN_T240 in name:
        return True
    if _FORBIDDEN_DIR in dirs:
        return True
    return any(fnmatch.fnmatchcase(name, p) for p in _FORBIDDEN_NAME_PATTERNS)


def _is_controlled(segs: list[str], name: str) -> bool:
    if any(seg in _CONTROLLED_SEGS for seg in segs):
        return True
    return any(fnmatch.fnmatchcase(name, p) for p in _CONTROLLED_NAME_PATTERNS)
