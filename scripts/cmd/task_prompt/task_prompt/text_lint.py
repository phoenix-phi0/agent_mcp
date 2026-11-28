from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from task_prompt import config
from task_prompt.models import LintItem

_SURROGATE_RE = re.compile('[\ud800-\udfff]')
_ASCII_IDENT_RE = re.compile(r'[A-Za-z_]\w*', re.ASCII)


def _orphan_otherwise_lines(lines: list[str], excluded: set[int]) -> list[int]:
    """返回出现孤立「否则」的行号（从 1 起，去重升序）。

    「否则」之前的同句文字、以及上一个非空句子都不含条件词才算孤立。
    引用区域的行视为空行：不检查，也不当作「上一句」。
    """
    word = config.OTHERWISE_WORD
    if not word:
        return []
    split = re.compile(config.SENTENCE_SPLIT_PATTERN)
    patterns = [re.compile(p, re.IGNORECASE) for p in config.CONDITION_PATTERNS]

    def has_condition(part: str) -> bool:
        return any(p.search(part) for p in patterns)

    result: set[int] = set()
    previous = ''  # 上一个非空句子
    for no, line in enumerate(lines, 1):
        if no in excluded:
            continue
        for sentence in split.split(line):
            if not sentence.strip():
                continue
            start = sentence.find(word)
            while start != -1:
                if not has_condition(sentence[:start]) and not has_condition(
                    previous
                ):
                    result.add(no)
                start = sentence.find(word, start + len(word))
            previous = sentence
    return sorted(result)


def _excluded_lines(lines: list[str]) -> set[int]:
    """引用区域的行号（从 1 起）：'>' 开头的行和 quote 围栏块。"""
    fence_open = re.compile(
        r'^[ \t]*```' + re.escape(config.QUOTE_FENCE_INFO) + r'[ \t\r]*$'
    )
    excluded: set[int] = set()
    in_fence = False
    for no, line in enumerate(lines, 1):
        if in_fence:
            excluded.add(no)
            if line.lstrip().startswith('```'):
                in_fence = False
            continue
        if fence_open.match(line):
            excluded.add(no)
            in_fence = True
        elif line.startswith('>'):
            excluded.add(no)
    return excluded


def _alias_regex(alias: str) -> re.Pattern:
    if _ASCII_IDENT_RE.fullmatch(alias):
        return re.compile(
            r'(?<![A-Za-z0-9_])' + re.escape(alias) + r'(?![A-Za-z0-9_])'
        )
    return re.compile(re.escape(alias))


def lint_text(
    text: str,
    label: str = 'change_text',
    aliases: Mapping[str, Sequence[str]] | None = None,
) -> list[LintItem]:
    if not text:
        return []
    if aliases is None:
        aliases = config.IDENTIFIER_ALIASES
    lines = text.split('\n')
    excluded = _excluded_lines(lines)

    alias_pairs = []
    for canonical, names in aliases.items():
        if isinstance(names, str):
            names = (names,)
        for name in names:
            if isinstance(name, str) and name:
                alias_pairs.append((name, canonical, _alias_regex(name)))

    found: set[tuple[int, str]] = set()
    for no, line in enumerate(lines, 1):
        if _SURROGATE_RE.search(line):
            found.add((no, 'lone_surrogate'))
        if no in excluded:
            continue
        for word in config.VAGUE_WORDS:
            if word in line:
                found.add((no, 'vague_word:' + word))
        for name, canonical, regex in alias_pairs:
            if regex.search(line):
                found.add((no, 'alias:%s->%s' % (name, canonical)))
    for no in _orphan_otherwise_lines(lines, excluded):
        found.add((no, 'orphan_otherwise'))

    return [
        LintItem(rule, '%s:%d' % (label, no)) for no, rule in sorted(found)
    ]
