from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

from task_prompt import ast_adapter
from task_prompt import config
from task_prompt import contract_adapter
from task_prompt import lessons as lessons_mod
from task_prompt import reconcile as reconcile_mod
from task_prompt import render as render_mod
from task_prompt import scope as scope_mod
from task_prompt import text_lint
from task_prompt.models import MissingItem, TaskFacts, ToolError

_AST_REASONS = {
    'not_python': '不是 Python 文件，未做 ast 扫描',
    'syntax_error': '语法错误，无法解析',
    'decode_error': '不是合法的 UTF-8 文本，无法解析',
    'read_error': '读取失败，无法解析',
}


def _merge_aliases(contract) -> Dict[str, List[str]]:
    """config.IDENTIFIER_ALIASES 与 contract.aliases 按规范名合并别名（去重保序）。"""
    merged: Dict[str, List[str]] = {}
    sources: List[Mapping[str, Sequence[str]]] = [config.IDENTIFIER_ALIASES]
    if contract is not None:
        sources.append(contract.aliases)
    for source in sources:
        for name, aliases in source.items():
            bucket = merged.setdefault(name, [])
            for alias in aliases:
                if alias not in bucket:
                    bucket.append(alias)
    return merged


def _merge_missing(*lists: Sequence[MissingItem]) -> List[MissingItem]:
    """按 key 升序合并；同 key 阻塞项优先，只留一条。"""
    chosen: Dict[str, MissingItem] = {}
    for items in lists:
        for item in items:
            old = chosen.get(item.key)
            if old is None or (item.blocking and not old.blocking):
                chosen[item.key] = item
    return [chosen[key] for key in sorted(chosen)]


def _blocked_result(missing: Sequence[MissingItem], change_text: str,
                    aliases: Mapping[str, Sequence[str]]) -> Dict[str, Any]:
    """有阻塞项时不渲染的返回。lint 只含 change_text 部分。"""
    lint = text_lint.lint_text(change_text, 'change_text', aliases)
    return {
        'ok': True,
        'ready': False,
        'prompt': '',
        'facts_count': 0,
        'missing': [m.to_dict() for m in _merge_missing(missing)],
        'lint': [item.to_dict() for item in lint],
        'drift': [],
        'cut': {},
    }


def _run_full(root, scope_result, scans, symbols, evidence, ast_missing,
              change_text, aliases, max_asserts, max_chars) -> Dict[str, Any]:
    """非阻塞的完整流程（步骤 7–10）。"""
    # (7) 事实 = 被选文件 ast 事实 + 约定事实；需求原文原样传入
    ast_facts: List[TaskFacts] = []
    for path in scope_result.files:
        scan = scans.get(path)
        if scan is not None and scan.error is None:
            ast_facts.extend(scan.facts)
    facts = ast_facts + list(evidence.facts)
    rec = reconcile_mod.reconcile(
        change_text, scope_result.files, symbols, facts, evidence)
    # (8)
    missing = _merge_missing(scope_result.notes, ast_missing, rec.missing)
    aspects = [a for a in rec.aspects if a.entity in rec.mentioned_entities]
    partial: Dict[str, tuple] = {}
    for state in rec.ruling_states:
        if state.superseded_for and state.fact in rec.rulings:
            partial[state.fact.entity] = tuple(sorted(state.superseded_for))
    rendered = render_mod.render_prompt(render_mod.RenderInput(
        change_text=change_text,
        files=list(scope_result.files),
        modules=list(evidence.module_names),
        pairs=rec.pairs,
        drift=rec.drift,
        missing=missing,
        rulings=rec.rulings,
        superseded=rec.superseded,
        facts=facts,
        mentioned_entities=set(rec.mentioned_entities),
        max_asserts=max_asserts,
        max_chars=max_chars,
        aspects=aspects,
        partial_superseded=partial,
    ))
    if rendered.required_overflow:
        missing = _merge_missing(missing, [MissingItem(
            'required_overflow',
            '必写部分（目标、范围、验收条件、阻塞项、三态）超过 max_chars',
            True)])
    # (9)
    lint = list(text_lint.lint_text(change_text, 'change_text', aliases))
    for label, text in rendered.authored:
        lint.extend(text_lint.lint_text(text, label, aliases))
    # (10)
    facts_count = (len(ast_facts) + len(evidence.facts)
                   + len(rec.rulings) + len(rec.superseded))
    return {
        'ok': True,
        'ready': not any(m.blocking for m in missing),
        'prompt': rendered.prompt,
        'facts_count': facts_count,
        'missing': [m.to_dict() for m in missing],
        'lint': [item.to_dict() for item in lint],
        'drift': [d.to_dict() for d in rec.drift],
        'cut': dict(rendered.cut),
    }


def _apply_lessons(result: Dict[str, Any], lessons: str, lessons_dir,
                   files: Sequence[str], change_text: str,
                   max_chars: int) -> Dict[str, Any]:
    """经验库追加（步骤 10 之后）：只在 run() 里调，_run_full 的签名不动，
    旧测试里 10 参数的 fake_full 才能继续用。"""
    directory = (lessons_dir if lessons_dir is not None
                 else lessons_mod.default_lessons_dir())
    entries, lessons_missing = lessons_mod.load_entries(directory)
    chosen = lessons_mod.select_hits(entries, lessons, files, change_text)
    if lessons_missing:
        missing = _merge_missing(
            [MissingItem(m['key'], m.get('reason', ''),
                         bool(m.get('blocking', False)))
             for m in result['missing']], lessons_missing)
        result['missing'] = [m.to_dict() for m in missing]
        result['ready'] = not any(m.blocking for m in missing)
    if result['prompt']:
        new_prompt, used, dropped = lessons_mod.apply_to_prompt(
            result['prompt'], chosen, max_chars)
        result['prompt'] = new_prompt
        if dropped:
            cut = dict(result['cut'])
            cut['lessons'] = cut.get('lessons', 0) + dropped
            result['cut'] = cut
    else:
        used = []
    result['lessons'] = used
    return result


def run(root: Path, files: Sequence[str], change_text: str,
        max_asserts: int = 3, max_chars: int = 6000,
        lessons: str = 'off', lessons_dir: Optional[str] = None) -> Dict[str, Any]:
    if lessons not in lessons_mod.LESSONS_MODES:
        raise ToolError('ARGS_INVALID', '--lessons 只能是 off/active/all')
    # (1)
    if not os.path.isdir(root):
        raise ToolError('ROOT_INVALID', 'root 不是目录')
    # (2) 约定损坏先于 files 校验
    contract = contract_adapter.load_contract(root)
    aliases = _merge_aliases(contract)

    def blocked(missing, change_text, aliases):
        result = _blocked_result(missing, change_text, aliases)
        if lessons != 'off':
            result['lessons'] = []
        return result
    # (3)
    scope_result = scope_mod.resolve_files(root, files)
    # (4)
    need_missing: List[MissingItem] = []
    if change_text.strip() == '':
        need_missing.append(MissingItem('change_text', '没有改动需求', True))
    if scope_result.blocked or need_missing:
        return blocked(
            list(scope_result.notes) + list(scope_result.blocked) + need_missing,
            change_text, aliases)
    # (5)
    scans = ast_adapter.scan_files(root, scope_result.files)
    ast_missing: List[MissingItem] = []
    escape_missing: List[MissingItem] = []
    for index, path in enumerate(scope_result.files):
        scan = scans.get(path)
        if scan is None or scan.error is None or scan.error == 'not_found':
            continue
        if scan.error == 'outside_root':
            escape_missing.append(MissingItem(
                'ast:escape:%d' % index, '第 %d 个文件读取时越出 root' % index, True))
            continue
        reason = _AST_REASONS.get(scan.error)
        if reason is not None:
            ast_missing.append(MissingItem('ast:' + path, reason, False))
    if escape_missing:
        return blocked(
            list(scope_result.notes) + ast_missing + escape_missing,
            change_text, aliases)
    # (6)
    symbols = ast_adapter.code_symbols(scans)
    evidence = contract_adapter.build_evidence(root, contract, scope_result.files, scans)
    if any(m.blocking for m in evidence.missing):
        return blocked(
            list(scope_result.notes) + ast_missing + list(evidence.missing),
            change_text, aliases)
    if lessons == 'off':
        return _run_full(root, scope_result, scans, symbols, evidence, ast_missing,
                         change_text, aliases, max_asserts, max_chars)
    # 经验库开着：先给命中的经验留出位置，再按剩下的篇幅渲染基础任务书。
    # 否则可选事实会先把 max_chars 填满，经验一条也放不进去（事实多的任务上实测如此）。
    # 留位置后连必写部分都放不下（required_overflow）时，退回用完整 max_chars 渲染，经验照旧按剩余篇幅丢。
    directory = (lessons_dir if lessons_dir is not None
                 else lessons_mod.default_lessons_dir())
    entries, _ = lessons_mod.load_entries(directory)
    hits = lessons_mod.select_hits(entries, lessons, scope_result.files, change_text)
    reserve = 0
    if hits:
        # 以换行结尾的 prompt 追加整节多出 len(整节) + 2 字；用 'x\n' 量出来，量法和 apply_to_prompt 一致
        probe, _, _ = lessons_mod.apply_to_prompt('x\n', hits, 10 ** 9)
        reserve = len(probe) - 2
    result = None
    if 0 < reserve < max_chars:
        result = _run_full(root, scope_result, scans, symbols, evidence, ast_missing,
                           change_text, aliases, max_asserts, max_chars - reserve)
        if any(m['key'] == 'required_overflow' for m in result['missing']):
            result = None
    if result is None:
        result = _run_full(root, scope_result, scans, symbols, evidence, ast_missing,
                           change_text, aliases, max_asserts, max_chars)
    return _apply_lessons(result, lessons, lessons_dir,
                          scope_result.files, change_text, max_chars)
