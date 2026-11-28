from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, List, Optional

from task_prompt import config

# 事实 kind 的取值（所有来源共用这套语义）
VALID_KINDS = frozenset([
    'signature', 'docstring', 'raise', 'import', 'example',
    'contract_signature', 'contract_behavior', 'contract_error', 'contract_use',
    'note',
])
# origin 是开放的小写标识符，各来源自取名
ORIGIN_PATTERN = re.compile(r'[a-z][a-z0-9_]*')
CODE_SYMBOL_KINDS = frozenset(['function', 'class'])
DRIFT_KINDS = frozenset(['signature_mismatch', 'symbol_missing'])
DECLARED_STATUSES = frozenset([
    'resolved', 'unresolved', 'ambiguous', 'no_code', 'unchecked', 'unscanned',
])

# 三态常量
STATE_EVIDENCE = '有证据'
STATE_NA = '明确不适用'
STATE_UNKNOWN = '未知'
STATES = (STATE_EVIDENCE, STATE_NA, STATE_UNKNOWN)


@dataclass(frozen=True)
class TaskFacts:
    kind: str
    entity: str
    text: str
    src: str
    origin: str
    ref: str = ''

    def __post_init__(self) -> None:
        if self.kind not in VALID_KINDS:
            raise ValueError('invalid fact kind: %r' % (self.kind,))
        if not isinstance(self.origin, str) or ORIGIN_PATTERN.fullmatch(self.origin) is None:
            raise ValueError('invalid fact origin: %r' % (self.origin,))


@dataclass(frozen=True)
class MissingItem:
    key: str
    reason: str
    blocking: bool

    def to_dict(self) -> Dict[str, object]:
        return {'key': self.key, 'reason': self.reason, 'blocking': self.blocking}


@dataclass(frozen=True)
class LintItem:
    rule: str
    where: str

    def to_dict(self) -> Dict[str, str]:
        return {'rule': self.rule, 'where': self.where}


@dataclass(frozen=True)
class DriftItem:
    entity: str
    kind: str
    contract_text: str
    contract_src: str
    code_text: str
    code_src: str

    def __post_init__(self) -> None:
        if self.kind not in DRIFT_KINDS:
            raise ValueError('invalid drift kind: %r' % (self.kind,))

    def to_dict(self) -> Dict[str, str]:
        return {
            'entity': self.entity,
            'kind': self.kind,
            'contract_text': self.contract_text,
            'contract_src': self.contract_src,
            'code_text': self.code_text,
            'code_src': self.code_src,
        }


class ToolError(Exception):
    """命令整体失败（输出 ok=false）。code 不做校验。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message

    def __str__(self) -> str:
        return self.message


@dataclass(frozen=True)
class CodeSymbol:
    path: str
    qualname: str
    kind: str
    entity: str
    signature: Optional[TaskFacts]

    def __post_init__(self) -> None:
        if self.kind not in CODE_SYMBOL_KINDS:
            raise ValueError('invalid code symbol kind: %r' % (self.kind,))


@dataclass
class Declared:
    entity: str
    path: Optional[str]
    qualname: Optional[str]
    label: str
    module: str
    status: str
    signature_fact: TaskFacts
    error_facts: List[TaskFacts]

    def __post_init__(self) -> None:
        if self.status not in DECLARED_STATUSES:
            raise ValueError('invalid declared status: %r' % (self.status,))


@dataclass
class RulingItem:
    index: int
    symbol: Optional[str]
    fact: TaskFacts


@dataclass
class Evidence:
    facts: List[TaskFacts]
    declared: List[Declared]
    rulings: List[RulingItem]
    missing: List[MissingItem]
    module_names: List[str]
    unowned: List[str]


def empty_evidence() -> Evidence:
    return Evidence(
        facts=[],
        declared=[],
        rulings=[],
        missing=[],
        module_names=[],
        unowned=[],
    )


# kind -> CATEGORY_ORDER 下标：类别字符串只取 config.CATEGORY_ORDER 的值，
# 不在别处重复写字面量。
_KIND_CATEGORY_INDEX = {
    'docstring': 0,
    'raise': 0,
    'contract_behavior': 0,
    'contract_error': 0,
    'signature': 1,
    'contract_signature': 1,
    'example': 2,
    'import': 3,
    'contract_use': 3,
}


def entity_id(path: str, qualname: str) -> str:
    """返回 path + '::' + qualname。"""
    return path + '::' + qualname


def category_of(kind: str) -> str | None:
    """把事实 kind 映射到可选部分类别；note 和其他值返回 None。

    类别字符串取自 config.CATEGORY_ORDER：'算法细节/行为'、'输入输出'、
    '例子'、'后置条件'。
    """
    index = _KIND_CATEGORY_INDEX.get(kind)
    if index is None:
        return None
    return config.CATEGORY_ORDER[index]


# json_safe_line 要转义的字符：孤立代理字符（U+D800–U+DFFF）、U+0085、
# U+2028、U+2029。
_UNSAFE_LINE_CHARS = re.compile('[\ud800-\udfff\x85\u2028\u2029]')


def json_safe_line(line: str) -> str:
    """只用于已序列化的 JSON 行：把孤立代理字符和 U+0085/U+2028/U+2029
    替换为小写六字符 \\uXXXX 转义；其余字符不变；无需转义时返回原对象。"""
    if _UNSAFE_LINE_CHARS.search(line) is None:
        return line
    return _UNSAFE_LINE_CHARS.sub(
        lambda m: '\\u%04x' % ord(m.group(0)), line)
