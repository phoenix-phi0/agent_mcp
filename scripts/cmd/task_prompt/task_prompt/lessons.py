"""经验库：读 entries/*.md，按需挑条目追加到任务书末尾。

条目文件第一行是一行 JSON（id、version、kind、applies_to、priority、
status、source、guards），第二行起是正文。目录默认由本文件 __file__
往上推四级（仓库根）下的 workflow_demo/prompts/entries，--lessons-dir
可指定别的目录（测试用）。
"""
from __future__ import annotations

import fnmatch
import json
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from task_prompt.models import MissingItem

MAX_ENTRIES = 8
MAX_SECTION_CHARS = 3000
SECTION_HEADING = '## 通用经验（来自经验库，供参考）'
VALID_STATUSES = ('draft', 'active', 'retired')
LESSONS_MODES = ('off', 'active', 'all')


def default_lessons_dir() -> Path:
    """仓库根下的 workflow_demo/prompts/entries。"""
    root = Path(__file__).resolve().parents[4]
    return root / 'workflow_demo' / 'prompts' / 'entries'


def _parse_entry(path: Path) -> Tuple[Optional[Dict[str, object]], Optional[str]]:
    """解析一条目文件；坏了返回 (None, 原因)。"""
    try:
        text = path.read_text(encoding='utf-8')
    except (OSError, ValueError):
        return None, '读不出或不是 UTF-8'
    head, _sep, rest = text.partition('\n')
    if not head.strip():
        return None, '第一行不是 JSON'
    try:
        meta = json.loads(head)
    except ValueError:
        return None, '第一行不是 JSON'
    if not isinstance(meta, dict):
        return None, '第一行不是 JSON'
    entry_id = meta.get('id')
    status = meta.get('status')
    applies = meta.get('applies_to')
    if not isinstance(entry_id, str) or not entry_id:
        return None, '缺 id/status/applies_to'
    if not isinstance(status, str) or not status:
        return None, '缺 id/status/applies_to'
    if status not in VALID_STATUSES:
        return None, 'status 不认识'
    if not isinstance(applies, dict):
        return None, '缺 id/status/applies_to'
    body = rest.strip()
    if not body:
        return None, '正文为空'
    paths = applies.get('paths') or []
    keywords = applies.get('keywords') or []
    if not isinstance(paths, list):
        paths = []
    if not isinstance(keywords, list):
        keywords = []
    priority = meta.get('priority', 3)
    try:
        priority = int(priority)
    except (TypeError, ValueError):
        priority = 3
    return {
        'id': entry_id,
        'kind': meta.get('kind') or '',
        'priority': priority,
        'status': status,
        'paths': [str(p) for p in paths],
        'keywords': [str(k) for k in keywords],
        'body': body,
    }, None


def load_entries(directory) -> Tuple[List[Dict[str, object]], List[MissingItem]]:
    """读目录下全部 *.md（按文件名排序）；坏条目跳过并记 missing。"""
    directory = Path(directory)
    if not directory.is_dir():
        return [], [MissingItem('lessons:dir', '经验库目录不存在', False)]
    entries: List[Dict[str, object]] = []
    missing: List[MissingItem] = []
    for path in sorted(directory.glob('*.md'), key=lambda p: p.name):
        entry, problem = _parse_entry(path)
        if problem is not None:
            missing.append(MissingItem('lessons:' + path.name, problem, False))
        else:
            entries.append(entry)
    return entries, missing


def _applies(entry: Dict[str, object], files: Sequence[str],
             change_text: str) -> bool:
    """一条适用 = paths 和 keywords 都为空；或某通配匹配某被选文件；
    或某关键词是需求原文的子串。"""
    paths = entry['paths']
    keywords = entry['keywords']
    if not paths and not keywords:
        return True
    for pattern in paths:
        for f in files:
            if fnmatch.fnmatchcase(f, pattern):
                return True
    for keyword in keywords:
        if keyword and keyword in change_text:
            return True
    return False


def select_hits(entries: Sequence[Dict[str, object]], mode: str,
                files: Sequence[str],
                change_text: str) -> List[Dict[str, object]]:
    """按 mode 过滤 status，挑出全部适用的条目（不限条数），priority
    升序、同 priority 按 id 升序。off 返回空列表。"""
    if mode == 'off':
        return []
    wanted = {'active': ('active',), 'all': ('active', 'draft')}[mode]
    chosen = [e for e in entries
              if e['status'] in wanted and _applies(e, files, change_text)]
    chosen.sort(key=lambda e: (e['priority'], e['id']))
    return chosen


def select_entries(entries: Sequence[Dict[str, object]], mode: str,
                   files: Sequence[str],
                   change_text: str) -> List[Dict[str, object]]:
    """select_hits 的前 8 条。要把超出 8 条的数量算进丢弃数，应把
    select_hits 的完整结果交给 apply_to_prompt。"""
    return select_hits(entries, mode, files, change_text)[:MAX_ENTRIES]


def _entry_text(entry: Dict[str, object]) -> str:
    return '### %s（%s）\n%s' % (entry['id'], entry['kind'], entry['body'])


def _build_section(entries: Sequence[Dict[str, object]]) -> str:
    """整节文字（不含尾换行）：标题行 + 条目，条目之间空一行。"""
    return SECTION_HEADING + '\n' + '\n\n'.join(
        _entry_text(e) for e in entries)


def _join_prompt(prompt: str, section: str) -> str:
    """把整节接到 prompt 末尾，前面空一行；返回的新 prompt 以换行结尾。"""
    if prompt.endswith('\n'):
        return prompt + '\n' + section + '\n'
    return prompt + '\n\n' + section + '\n'


def apply_to_prompt(prompt: str, entries: Sequence[Dict[str, object]],
                    max_chars: int) -> Tuple[str, List[str], int]:
    """把命中的条目（已排序，可多于 8 条）追加到 prompt。返回
    (新 prompt, 用上的 id 列表, 命中但没放进去的条数)。

    从排序靠后的整条往前丢，不截半条，依次满足：最多 8 条；追加的整节
    （标题到结尾换行）不超过 3000 字；整个 prompt 不超过 max_chars。
    三种原因丢掉的条数累计在一起。经验库只会让 prompt 变长，不会改基础
    任务书的任何字：基础 prompt 自己已超过 max_chars（必写部分超限，
    ready 已是 False）时一条也放不进去，prompt 原样返回，命中条数全部
    算丢弃；这种情况下返回值比 max_chars 长的部分全部来自基础任务书，
    不是经验库造成的。基础 prompt 没超限时，返回值一定不超过 max_chars。
    """
    if not prompt or not entries:
        return prompt, [], 0
    hits = list(entries)
    if len(prompt) > max_chars:
        return prompt, [], len(hits)
    used = hits[:MAX_ENTRIES]
    while used:
        section = _build_section(used)
        if len(section) + 1 <= MAX_SECTION_CHARS:
            candidate = _join_prompt(prompt, section)
            if len(candidate) <= max_chars:
                return candidate, [e['id'] for e in used], len(hits) - len(used)
        used.pop()
    return prompt, [], len(hits)
