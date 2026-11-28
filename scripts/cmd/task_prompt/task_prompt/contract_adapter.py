from __future__ import annotations

import json
import os
import re
from bisect import bisect_right
from dataclasses import dataclass, field
from json.decoder import scanstring
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from task_prompt import ast_adapter
from task_prompt import config
from task_prompt import models
from task_prompt import scope
from task_prompt import signatures
from task_prompt.models import MissingItem, ToolError


@dataclass
class ContractItem:
    """provides 或 uses 的一项。"""

    kind: str = ""
    label: str = ""
    signature: str = ""
    behavior: str = ""
    errors: list[str] = field(default_factory=list)
    path: str = ""


@dataclass
class ContractModule:
    name: str
    files: list[str]
    provides: list[ContractItem] = field(default_factory=list)
    uses: list[ContractItem] = field(default_factory=list)


@dataclass
class Note:
    index: int
    text: str
    symbol: Optional[str]
    path: str


@dataclass
class Contract:
    raw: str
    modules: list[ContractModule] = field(default_factory=list)
    notes: list[Note] = field(default_factory=list)
    positions: dict[str, tuple[int, int]] = field(default_factory=dict)
    aliases: dict[str, list[str]] = field(default_factory=dict)


def _invalid(reason: str) -> ToolError:
    return ToolError("CONTRACT_INVALID", "%s: %s" % (config.CONTRACT_FILENAME, reason))


# ---------------------------------------------------------------- positions

_WS = " \t\n\r"
_SCALAR = re.compile(r"[^\s,\]\}\[\{:\"]+")


class _Scanner:
    """小型递归下降扫描器：只为字符串值记录 路径 -> (行, 列)。

    输入必须已经能被 json.loads 解析；重复键以后者为准（后者的子树整体
    覆盖前者），与 json.loads 一致。
    """

    def __init__(self, text: str) -> None:
        self.text = text
        self.pos = 0
        self.line_starts = [0]
        for i, ch in enumerate(text):
            if ch == "\n":
                self.line_starts.append(i + 1)

    def _where(self, offset: int) -> tuple[int, int]:
        line = bisect_right(self.line_starts, offset)
        return line, offset - self.line_starts[line - 1]

    def _skip_ws(self) -> None:
        text = self.text
        n = len(text)
        while self.pos < n and text[self.pos] in _WS:
            self.pos += 1

    def scan(self) -> dict[str, tuple[int, int]]:
        self._skip_ws()
        out = self._value("")
        self._skip_ws()
        if self.pos != len(self.text):
            raise ValueError("trailing data")
        return out

    def _value(self, path: str) -> dict[str, tuple[int, int]]:
        text = self.text
        if self.pos >= len(text):
            raise ValueError("unexpected end")
        ch = text[self.pos]
        if ch == "{":
            return self._object(path)
        if ch == "[":
            return self._array(path)
        if ch == '"':
            start = self.pos
            _, end = scanstring(text, start + 1)
            self.pos = end
            return {path: self._where(start)}
        m = _SCALAR.match(text, self.pos)
        if not m:
            raise ValueError("bad value")
        self.pos = m.end()
        return {}

    def _object(self, path: str) -> dict[str, tuple[int, int]]:
        text = self.text
        self.pos += 1
        children: dict[str, dict[str, tuple[int, int]]] = {}
        self._skip_ws()
        if text[self.pos] == "}":
            self.pos += 1
            return {}
        while True:
            self._skip_ws()
            if text[self.pos] != '"':
                raise ValueError("expected key")
            key, end = scanstring(text, self.pos + 1)
            self.pos = end
            self._skip_ws()
            if text[self.pos] != ":":
                raise ValueError("expected colon")
            self.pos += 1
            self._skip_ws()
            # 同名键：后出现的整体覆盖先出现的
            children.pop(key, None)
            children[key] = self._value("%s.%s" % (path, key) if path else key)
            self._skip_ws()
            sep = text[self.pos]
            self.pos += 1
            if sep == "}":
                break
            if sep != ",":
                raise ValueError("expected comma")
        out: dict[str, tuple[int, int]] = {}
        for sub in children.values():
            out.update(sub)
        return out

    def _array(self, path: str) -> dict[str, tuple[int, int]]:
        text = self.text
        self.pos += 1
        out: dict[str, tuple[int, int]] = {}
        self._skip_ws()
        if text[self.pos] == "]":
            self.pos += 1
            return out
        index = 0
        while True:
            self._skip_ws()
            out.update(self._value("%s[%d]" % (path, index)))
            index += 1
            self._skip_ws()
            sep = text[self.pos]
            self.pos += 1
            if sep == "]":
                break
            if sep != ",":
                raise ValueError("expected comma")
        return out


def scan_positions(text: str) -> dict[str, tuple[int, int]]:
    """text（换行已统一成 \\n 的合法 JSON）里每个字符串值的 路径 -> (行, 列)。"""
    return _Scanner(text).scan()


# ---------------------------------------------------------------- validation


def _is_str_list(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(x, str) for x in value)


def _check_file_pattern(item: Any, where: str) -> str:
    if not isinstance(item, str):
        raise _invalid("%s must be a string" % where)
    if not item.strip():
        raise _invalid("%s is blank" % where)
    if "\x00" in item:
        raise _invalid("%s contains NUL" % where)
    if item.startswith("/"):
        raise _invalid("%s is an absolute path" % where)
    if any(seg == ".." for seg in item.split("/")):
        raise _invalid("%s contains a '..' segment" % where)
    return item


def _parse_items(raw_items: Any, where: str, label_key: str) -> list[ContractItem]:
    if raw_items is None:
        return []
    if not isinstance(raw_items, list):
        raise _invalid("%s must be a list" % where)
    items: list[ContractItem] = []
    for j, entry in enumerate(raw_items):
        path = "%s[%d]" % (where, j)
        if not isinstance(entry, dict):
            raise _invalid("%s must be an object" % path)
        if not isinstance(entry.get("signature"), str):
            raise _invalid("%s.signature must be a string" % path)
        for key in ("kind", label_key, "behavior"):
            if key in entry and not isinstance(entry[key], str):
                raise _invalid("%s.%s must be a string" % (path, key))
        if "errors" in entry and not _is_str_list(entry["errors"]):
            raise _invalid("%s.errors must be a list of strings" % path)
        items.append(
            ContractItem(
                kind=entry.get("kind", ""),
                label=entry.get(label_key, ""),
                signature=entry["signature"],
                behavior=entry.get("behavior", ""),
                errors=list(entry.get("errors", [])),
                path=path,
            )
        )
    return items


def _parse_modules(data: dict) -> list[ContractModule]:
    arch = data.get("architecture")
    if not isinstance(arch, dict) or not isinstance(arch.get("modules"), list):
        raise _invalid("architecture.modules must be a list")
    modules: list[ContractModule] = []
    for i, mod in enumerate(arch["modules"]):
        where = "architecture.modules[%d]" % i
        if not isinstance(mod, dict):
            raise _invalid("%s must be an object" % where)
        if not isinstance(mod.get("name"), str):
            raise _invalid("%s.name must be a string" % where)
        files = mod.get("files")
        if not isinstance(files, list):
            raise _invalid("%s.files must be a list" % where)
        checked = [
            _check_file_pattern(f, "%s.files[%d]" % (where, k))
            for k, f in enumerate(files)
        ]
        modules.append(
            ContractModule(
                name=mod["name"],
                files=checked,
                provides=_parse_items(mod.get("provides"), where + ".provides", "name"),
                uses=_parse_items(mod.get("uses"), where + ".uses", "ref"),
            )
        )
    return modules


def _parse_notes(data: dict) -> list[Note]:
    raw_notes = data.get("contract_notes", [])
    if not isinstance(raw_notes, list):
        raise _invalid("contract_notes must be a list")
    notes: list[Note] = []
    for i, entry in enumerate(raw_notes):
        path = "contract_notes[%d]" % i
        if isinstance(entry, str):
            notes.append(Note(i, entry, None, path))
        elif isinstance(entry, dict):
            if not isinstance(entry.get("text"), str):
                raise _invalid("%s.text must be a string" % path)
            symbol = entry.get("symbol")
            if "symbol" in entry and not isinstance(symbol, str):
                raise _invalid("%s.symbol must be a string" % path)
            notes.append(Note(i, entry["text"], symbol, path + ".text"))
        else:
            raise _invalid("%s must be a string or object" % path)
    return notes


def _parse_aliases(data: dict) -> dict[str, list[str]]:
    aliases = data.get("identifier_aliases", {})
    if not isinstance(aliases, dict) or not all(
        isinstance(k, str) and _is_str_list(v) for k, v in aliases.items()
    ):
        raise _invalid("identifier_aliases must be a dict of string lists")
    return {k: list(v) for k, v in aliases.items()}


def load_contract(root: Path) -> Optional[Contract]:
    """加载并校验 root/CONTRACT.json；不存在返回 None，损坏抛 CONTRACT_INVALID。"""
    root = Path(root)
    if not os.path.lexists(root / config.CONTRACT_FILENAME):
        return None
    try:
        text = scope.read_text_raw(root, config.CONTRACT_FILENAME)
    except UnicodeDecodeError:
        raise _invalid("not valid UTF-8") from None
    except ValueError:
        raise _invalid("path escapes root or changed during read") from None
    except OSError:
        raise _invalid("unreadable") from None
    if text.startswith("﻿"):
        raise _invalid("BOM is not allowed")
    raw = text.replace("\r\n", "\n").replace("\r", "\n")
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        raise _invalid("not valid JSON") from None
    if not isinstance(data, dict):
        raise _invalid("top level must be an object")
    modules = _parse_modules(data)
    notes = _parse_notes(data)
    aliases = _parse_aliases(data)
    try:
        positions = scan_positions(raw)
    except (ValueError, IndexError, RecursionError):
        raise _invalid("cannot locate fields") from None
    return Contract(
        raw=raw,
        modules=modules,
        notes=notes,
        positions=positions,
        aliases=aliases,
    )


# ------------------------------------------------------- module ownership

_UNSCANNABLE_ERRORS = ("syntax_error", "decode_error", "read_error", "outside_root")
_BLOCKED_PREFIXES = ("files:escape:", "files:unreadable:")


class _ModuleView:
    """一个模块的展开结果（每个模块只算一次）、成员判定和补扫结果。"""

    def __init__(self, root: Path, module: ContractModule) -> None:
        self.module = module
        self.patterns = [scope.normalize_pattern(f) for f in module.files]
        try:
            self.exp = scope.resolve_files(root, self.patterns)
        except ToolError:
            # 展开不可用：按空 files、空 existing 处理，成员判定只靠 matches_any
            self.exp = scope.ScopeResult(files=[], existing=[], notes=[], blocked=[])
        self._files = frozenset(self.exp.files)
        # 补扫后填充（供声明符号核对使用）
        self.py_files: list[str] = []
        self.scannable: list[tuple[str, dict[str, str]]] = []
        self.unscannable: list[str] = []

    def is_member(self, path: str) -> bool:
        return path in self._files or scope.matches_any(path, self.patterns)

    def scan(
        self,
        root: Path,
        scans: Mapping[str, ast_adapter.FileScan],
        fetched: dict[str, ast_adapter.FileScan],
    ) -> list[MissingItem]:
        """取 exp.existing 的扫描结果（不在 scans 里的补扫），返回阻塞项。"""
        name = self.module.name
        existing = list(self.exp.existing)
        results: dict[str, ast_adapter.FileScan] = {}
        need: list[str] = []
        for path in existing:
            if path in scans:
                results[path] = scans[path]
            elif path in fetched:
                results[path] = fetched[path]
            else:
                need.append(path)
        if need:
            got = ast_adapter.scan_files(root, need)
            for path in need:
                if path in got:
                    fetched[path] = got[path]
                    results[path] = got[path]
        blocked: list[MissingItem] = []
        for j, path in enumerate(existing):
            result = results.get(path)
            if result is None or result.error == "not_python":
                continue
            self.py_files.append(path)
            if result.error is None:
                self.scannable.append((path, result.symbols))
            elif result.error in _UNSCANNABLE_ERRORS:
                self.unscannable.append(path)
                if result.error == "outside_root":
                    blocked.append(
                        MissingItem(
                            "module_files:escape:%s:%d" % (name, j),
                            "模块 %s 的第 %d 个文件读取时越出 root" % (name, j),
                            True,
                        )
                    )
        return blocked

    def expansion_blocked(self) -> list[MissingItem]:
        name = self.module.name
        return [
            MissingItem(
                "module_files:%s:%s" % (item.key, name),
                "模块 %s 的 files 展开时越出 root 或目录无法读取" % name,
                True,
            )
            for item in self.exp.blocked
            if item.key.startswith(_BLOCKED_PREFIXES)
        ]


def _module_views(root: Path, contract: Contract) -> list[_ModuleView]:
    root = Path(root)
    return [_ModuleView(root, module) for module in contract.modules]


def modules_for_files(
    root: Path, contract: Contract, selected: Sequence[str]
) -> list[ContractModule]:
    """至少有一个 selected 路径属于它的模块，保持 contract 里的顺序。"""
    return [
        view.module
        for view in _module_views(root, contract)
        if any(view.is_member(p) for p in selected)
    ]


def _scanned_views(
    root: Path,
    contract: Contract,
    scans: Mapping[str, ast_adapter.FileScan],
) -> tuple[list[_ModuleView], dict[str, MissingItem]]:
    """展开并补扫每个模块；返回视图和阻塞项（按 key 去重）。"""
    root = Path(root)
    views = _module_views(root, contract)
    missing: dict[str, MissingItem] = {}
    fetched: dict[str, ast_adapter.FileScan] = {}
    for view in views:
        for item in view.expansion_blocked():
            missing[item.key] = item
        for item in view.scan(root, scans, fetched):
            missing[item.key] = item
    return views, missing


def _src(contract: Contract, ref: str) -> str:
    return "%s:%d" % (config.CONTRACT_FILENAME, contract.positions[ref][0])


def _contract_fact(
    contract: Contract, kind: str, entity: str, text: str, ref: str
) -> models.TaskFacts:
    return models.TaskFacts(
        kind=kind,
        entity=entity,
        text=text,
        src=_src(contract, ref),
        origin="contract",
        ref=ref,
    )


def _declare(
    contract: Contract,
    view: _ModuleView,
    item: ContractItem,
    missing: dict[str, MissingItem],
) -> tuple[models.Declared, list[models.TaskFacts]]:
    """provides 的一项 -> Declared 和它的事实（signature, behavior, errors）。"""
    name = view.module.name
    parsed = signatures.parse_signature(item.signature)
    qualname = parsed.qualname if parsed is not None else None
    path: Optional[str] = None
    status = "unchecked"
    if item.kind in config.CALLABLE_CONTRACT_KINDS and qualname:
        if not view.py_files:
            status = "no_code"
        else:
            holders = [p for p, syms in view.scannable if qualname in syms]
            if len(holders) == 1:
                status = "resolved"
                path = holders[0]
            elif len(holders) > 1:
                status = "ambiguous"
                key = "ambiguous:%s::%s" % (name, qualname)
                missing[key] = MissingItem(
                    key, "约定符号在多个文件中重名，未核对签名", False
                )
            elif view.unscannable:
                status = "unscanned"
                key = "unscanned:%s::%s" % (name, qualname)
                missing[key] = MissingItem(
                    key, "模块里有文件无法扫描，未核对约定符号", False
                )
            else:
                status = "unresolved"
    if path is not None and qualname:
        entity = models.entity_id(path, qualname)
    else:
        entity = "module:%s::%s" % (
            name,
            qualname or item.label or item.signature.strip(),
        )
    facts = [
        _contract_fact(
            contract, "contract_signature", entity, item.signature,
            item.path + ".signature",
        )
    ]
    if item.behavior:
        facts.append(
            _contract_fact(
                contract, "contract_behavior", entity, item.behavior,
                item.path + ".behavior",
            )
        )
    error_facts = [
        _contract_fact(
            contract, "contract_error", entity, text, "%s.errors[%d]" % (item.path, k)
        )
        for k, text in enumerate(item.errors)
    ]
    facts.extend(error_facts)
    declared = models.Declared(
        entity=entity,
        path=path,
        qualname=qualname,
        label=item.label,
        module=name,
        status=status,
        signature_fact=facts[0],
        error_facts=error_facts,
    )
    return declared, facts


def _use_fact(
    contract: Contract, module_name: str, item: ContractItem
) -> models.TaskFacts:
    parsed = signatures.parse_signature(item.signature)
    name = item.label or (parsed.qualname if parsed is not None else "")
    name = name or item.signature.strip()
    return _contract_fact(
        contract,
        "contract_use",
        "module:%s::uses:%s" % (module_name, name),
        item.signature,
        item.path + ".signature",
    )


def build_evidence(
    root: Path,
    contract: Optional[Contract],
    selected: Sequence[str],
    scans: Mapping[str, ast_adapter.FileScan],
) -> models.Evidence:
    """约定 -> 统一 Evidence：归属、补扫、阻塞项、声明符号、事实和裁决。"""
    if contract is None:
        return models.empty_evidence()
    views, missing = _scanned_views(root, contract, scans)
    evidence = models.empty_evidence()
    evidence.module_names = sorted(
        {v.module.name for v in views if any(v.is_member(p) for p in selected)}
    )
    evidence.unowned = sorted(
        {p for p in selected if not any(v.is_member(p) for v in views)}
    )
    for view in views:
        for item in view.module.provides:
            declared, facts = _declare(contract, view, item, missing)
            evidence.declared.append(declared)
            evidence.facts.extend(facts)
        for item in view.module.uses:
            evidence.facts.append(_use_fact(contract, view.module.name, item))
    for note in sorted(contract.notes, key=lambda n: n.index):
        fact = models.TaskFacts(
            kind="note",
            entity="%s::note[%d]" % (config.CONTRACT_FILENAME, note.index),
            text=note.text,
            src=_src(contract, note.path),
            origin="contract",
            ref=note.path,
        )
        evidence.rulings.append(models.RulingItem(note.index, note.symbol, fact))
    evidence.missing = [missing[k] for k in sorted(missing)]
    return evidence
