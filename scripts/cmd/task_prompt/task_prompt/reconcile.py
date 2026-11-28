from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from task_prompt import config
from task_prompt.models import (
    STATE_EVIDENCE, STATE_NA, STATE_UNKNOWN,
    CodeSymbol, DriftItem, Evidence, MissingItem, RulingItem, TaskFacts,
)
from task_prompt.signatures import parse_signature, signatures_equivalent

RETURN_DIMS = ('returns',)
CHANGE_OPS = ('add', 'delete', 'replace')
AFTER_KINDS = ('requirement', 'ruling', 'contract', 'returns_only', 'unknown')


# ---------------------------------------------------------------- 数据类

@dataclass(frozen=True)
class ChangeRef:
    dim: str
    op: str
    fields: tuple[str, ...]
    line: int

    def __post_init__(self) -> None:
        if self.dim not in RETURN_DIMS:
            raise ValueError('invalid change dim: %r' % (self.dim,))
        if self.op not in CHANGE_OPS:
            raise ValueError('invalid change op: %r' % (self.op,))


@dataclass(frozen=True)
class SigDecl:
    start_line: int
    end_line: int
    text: str


@dataclass(frozen=True)
class RulingState:
    index: int
    fact: TaskFacts
    is_global: bool
    applies: tuple[str, ...]
    mentioned: tuple[str, ...]
    superseded_for: tuple[str, ...]

    def targets(self) -> tuple[str, ...]:
        covered = set(self.superseded_for)
        return tuple(sorted(e for e in set(self.mentioned) if e not in covered))

    def is_superseded(self) -> bool:
        return bool(self.mentioned) and set(self.mentioned) <= set(self.superseded_for)


@dataclass(frozen=True)
class SymbolPair:
    entity: str
    before: Optional[TaskFacts]
    after_kind: str
    after: Optional[TaskFacts]
    after_line: int
    after_end_line: int
    contract_ref: Optional[TaskFacts]
    changes: tuple[ChangeRef, ...]

    def __post_init__(self) -> None:
        if self.after_kind not in AFTER_KINDS:
            raise ValueError('invalid after_kind: %r' % (self.after_kind,))


@dataclass(frozen=True)
class Aspect:
    entity: str
    input: str
    output: str
    exception: str
    examples: str


@dataclass
class Reconciliation:
    pairs: List[SymbolPair] = field(default_factory=list)
    drift: List[DriftItem] = field(default_factory=list)
    missing: List[MissingItem] = field(default_factory=list)
    rulings: List[TaskFacts] = field(default_factory=list)
    superseded: List[TaskFacts] = field(default_factory=list)
    ruling_states: List[RulingState] = field(default_factory=list)
    mentioned_entities: Set[str] = field(default_factory=set)
    aspects: List[Aspect] = field(default_factory=list)


# ---------------------------------------------------------------- 内部工具

def _rx(name: str, flags: int = re.ASCII) -> 're.Pattern[str]':
    # 每次按 config 当前值编译（re 自带缓存），便于测试 monkeypatch。
    # 标识符一律按 ASCII 理解，避免把紧挨的中文并进记号。
    return re.compile(getattr(config, name), flags)


def _line_of(text: str, pos: int) -> int:
    return text.count('\n', 0, pos) + 1


def _norm_refs(refs: Iterable[Tuple[str, Optional[str], str]]) -> List[Tuple[str, Optional[str], str]]:
    seen = set()
    out = []
    for entity, path, qualname in refs:
        key = (entity, path, qualname)
        if key in seen or not qualname:
            continue
        seen.add(key)
        out.append(key)
    return out


def _qual_entities(t: str, cands: List[Tuple[str, str]]) -> Set[str]:
    """记号 t 对候选 (entity, qualname) 的匹配：后缀最长优先，无结果再按末段。"""
    best = -1
    ents: Set[str] = set()
    for entity, qn in cands:
        if t == qn or t.endswith('.' + qn):
            if len(qn) > best:
                best = len(qn)
                ents = {entity}
            elif len(qn) == best:
                ents.add(entity)
    if ents:
        return ents
    if '.' not in t:
        return {entity for entity, qn in cands if qn.rsplit('.', 1)[-1] == t}
    return set()


def _path_matches(path: Optional[str], p: str) -> bool:
    if path is None:
        return False
    return path == p or path.endswith('/' + p)


@dataclass
class _Hit:
    start: int
    end: int
    token: str
    entities: Set[str]
    from_path: bool


def _scan(text: str, refs: List[Tuple[str, Optional[str], str]]) -> List[_Hit]:
    cands = sorted(set((entity, qn) for entity, _p, qn in refs))
    hits: List[_Hit] = []
    spans: List[Tuple[int, int]] = []
    for m in _rx('PATH_REF_PATTERN').finditer(text):
        p = m.group(1)
        while p.startswith('./'):
            p = p[2:]
        q = m.group(2).rstrip('.')
        if not q:
            continue
        # 路径整段后缀匹配；有路径与写法完全相同的就只取它们
        exact = [r for r in refs if r[1] == p]
        pool = exact if exact else [r for r in refs if _path_matches(r[1], p)]
        pcands = sorted(set((entity, qn) for entity, _path, qn in pool))
        qstart = m.start(2)
        hits.append(_Hit(qstart, qstart + len(q), q, _qual_entities(q, pcands), True))
        spans.append((m.start(), m.end()))
    for m in _rx('TOKEN_PATTERN').finditer(text):
        if any(s <= m.start() < e for s, e in spans):
            continue
        hits.append(_Hit(m.start(), m.end(), m.group(0),
                         _qual_entities(m.group(0), cands), False))
    hits.sort(key=lambda h: h.start)
    return hits


# ---------------------------------------------------------------- 提及

def mentioned_symbols(
    text: str, refs: Iterable[Tuple[str, Optional[str], str]]
) -> Tuple[Set[str], List[MissingItem]]:
    refs_l = _norm_refs(refs)
    mentioned: Set[str] = set()
    ambiguous: Dict[str, MissingItem] = {}
    for h in _scan(text, refs_l):
        if len(h.entities) == 1:
            mentioned |= h.entities
        elif len(h.entities) > 1 and not h.from_path:
            key = 'ambiguous_mention:' + h.token
            if key not in ambiguous:
                ambiguous[key] = MissingItem(
                    key, '需求写的名字对应多个符号，请改用「路径::限定名」', False)
    return mentioned, [ambiguous[k] for k in sorted(ambiguous)]


# ---------------------------------------------------------------- 签名声明

_PARAM_RE = re.compile(
    r'(?:\*|/|\*{0,2}[A-Za-z_]\w*'
    r'(?:\s*:\s*[^=]+?)?'
    r'(?:\s*=\s*.+)?)',
    re.DOTALL | re.ASCII)
_LEADING_RE = re.compile(r'^(?:[\s\-*>#`]|\d+[.)、]\s*)+')
_DEF_RE = re.compile(r'(?:async\s+def|def|class)\s', re.ASCII)
_ANN_STOP = set(',;:!?`，。；：！？、（）「」『』《》“”‘’')


def _match_paren(text: str, open_i: int, max_lines: int) -> Optional[int]:
    pairs = {')': '(', ']': '[', '}': '{'}
    stack: List[str] = []
    lines = 1
    i = open_i
    n = len(text)
    while i < n:
        c = text[i]
        if c == '\n':
            lines += 1
            if lines > max_lines:
                return None
        elif c in '\'"':
            j = i + 1
            while j < n and text[j] not in (c, '\n'):
                if text[j] == '\\':
                    j += 1
                j += 1
            if j < n and text[j] == c:
                lines += text.count('\n', i, j)
                if lines > max_lines:
                    return None
                i = j
        elif c in '([{':
            stack.append(c)
        elif c in ')]}':
            if not stack or stack[-1] != pairs[c]:
                return None
            stack.pop()
            if not stack:
                return i
        i += 1
    return None


def _split_params(inner: str) -> List[str]:
    parts: List[str] = []
    depth = 0
    cur: List[str] = []
    i = 0
    n = len(inner)
    while i < n:
        c = inner[i]
        if c in '\'"':
            j = i + 1
            while j < n and inner[j] not in (c, '\n'):
                if inner[j] == '\\':
                    j += 1
                j += 1
            if j < n and inner[j] == c:
                cur.append(inner[i:j + 1])
                i = j + 1
                continue
        if c in '([{':
            depth += 1
        elif c in ')]}':
            depth -= 1
        if c == ',' and depth == 0:
            parts.append(''.join(cur))
            cur = []
        else:
            cur.append(c)
        i += 1
    parts.append(''.join(cur))
    return parts


def _params_look_declared(inner: str) -> bool:
    parts = [p.strip() for p in _split_params(inner)]
    # 允许末尾逗号；中间的空参数不是声明
    if parts and parts[-1] == '':
        parts.pop()
    for p in parts:
        if not p or _PARAM_RE.fullmatch(p) is None:
            return False
    return True


def _annotation_end(text: str, k: int) -> int:
    """从 k 起取 '->' 之后的标注，返回结束下标（等于 k 表示没有标注）。"""
    n = len(text)
    depth = 0
    j = k
    while j < n:
        c = text[j]
        if c in '([{':
            depth += 1
        elif c in ')]}':
            if depth == 0:
                break
            depth -= 1
        elif depth == 0:
            if c.isspace() or c in _ANN_STOP:
                break
            if c == '.' and not (j + 1 < n and (text[j + 1].isalnum() or text[j + 1] == '_')):
                break
        j += 1
    if depth > 0:
        return k
    return j


def _marker_pos(prefix_lower: str, markers: Iterable[str]) -> int:
    best = -1
    for mk in markers:
        pos = prefix_lower.rfind(mk.lower())
        if pos > best:
            best = pos
    return best


def find_signature_decl(
    text: str, entity: str, refs: Iterable[Tuple[str, Optional[str], str]]
) -> Optional[SigDecl]:
    refs_l = _norm_refs(refs)
    n = len(text)
    max_lines = config.MAX_SIGNATURE_LINES
    for h in _scan(text, refs_l):
        if h.entities != {entity}:
            continue
        p = h.end
        while p < n and text[p].isspace():
            p += 1
        if p >= n or text[p] != '(':
            continue
        close = _match_paren(text, p, max_lines)
        if close is None:
            continue
        if not _params_look_declared(text[p + 1:close]):
            continue
        # '->' 标注
        q = close + 1
        while q < n and text[q] in ' \t':
            q += 1
        has_arrow = text.startswith('->', q)
        decl_end = close + 1
        if has_arrow:
            k = q + 2
            while k < n and text[k] in ' \t':
                k += 1
            ann_end = _annotation_end(text, k)
            if ann_end > k:
                decl_end = ann_end
        # 判定是否为声明
        line_start = text.rfind('\n', 0, h.start) + 1
        prefix = text[line_start:h.start].lower()
        sig_pos = _marker_pos(prefix, config.SIGNATURE_MARKERS)
        call_pos = _marker_pos(prefix, config.CALL_EXAMPLE_MARKERS)
        if sig_pos >= 0 or call_pos >= 0:
            is_decl = sig_pos > call_pos
        else:
            line_end = text.find('\n', line_start)
            if line_end < 0:
                line_end = n
            lead = _LEADING_RE.sub('', text[line_start:line_end])
            if _DEF_RE.match(lead) or has_arrow:
                is_decl = True
            else:
                close_line_end = text.find('\n', close)
                if close_line_end < 0:
                    close_line_end = n
                after = text[close + 1:close_line_end].lower()
                is_decl = any(mk.lower() in after for mk in
                              tuple(config.SIGNATURE_MARKERS) + tuple(config.SIGNATURE_AFTER_MARKERS))
        if not is_decl:
            continue
        decl_text = h.token + text[p:decl_end]
        ps = parse_signature(decl_text)
        if ps is None or not ps.has_parens:
            continue
        start_line = _line_of(text, h.start)
        return SigDecl(start_line, start_line + decl_text.count('\n'), decl_text)
    return None


def find_signature_in_text(
    text: str, entity: str, refs: Iterable[Tuple[str, Optional[str], str]]
) -> Optional[Tuple[int, int]]:
    d = find_signature_decl(text, entity, refs)
    if d is None:
        return None
    return (d.start_line, d.end_line)


# ---------------------------------------------------------------- 错误码

def _sentences(text: str) -> List[Tuple[int, str]]:
    """按 SENTENCE_SPLIT_PATTERN 分句，返回 (句首偏移, 句子)。"""
    out: List[Tuple[int, str]] = []
    pos = 0
    for m in re.finditer(config.SENTENCE_SPLIT_PATTERN, text):
        out.append((pos, text[pos:m.start()]))
        pos = m.end()
    out.append((pos, text[pos:]))
    return out


def classify_error_codes(text: str) -> Tuple[List[str], List[str]]:
    allowed: Set[str] = set()
    forbidden: Set[str] = set()
    code_rx = re.compile(config.ERROR_CODE_PATTERN)
    for _off, sentence in _sentences(text):
        codes = list(code_rx.finditer(sentence))
        if not codes:
            continue
        low = sentence.lower()
        if any(mk.lower() in low for mk in config.EXAMPLE_CLAUSE_MARKERS):
            continue
        marker_ends = []
        for mk in config.FORBID_MARKERS:
            start = 0
            while True:
                i = sentence.find(mk, start)
                if i < 0:
                    break
                marker_ends.append(i + len(mk))
                start = i + 1
        for m in codes:
            if any(e <= m.start() <= e + config.FORBID_WINDOW for e in marker_ends):
                forbidden.add(m.group(0))
            else:
                allowed.add(m.group(0))
    return sorted(allowed), sorted(forbidden)


# ---------------------------------------------------------------- 返回字段变更

def return_changes(
    text: str, entity: str, refs: Iterable[Tuple[str, Optional[str], str]]
) -> List[ChangeRef]:
    refs_l = _norm_refs(refs)
    add_rx = _rx('RETURN_ADD_PATTERN')
    del_rx = _rx('RETURN_DELETE_PATTERN')
    rep_rx = _rx('RETURN_REPLACE_PATTERN')
    ident_rx = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')
    out: List[ChangeRef] = []
    for off, sentence in _sentences(text):
        if not any(mk in sentence for mk in config.RETURN_MARKERS):
            continue
        if entity not in mentioned_symbols(sentence, refs_l)[0]:
            continue
        for m in add_rx.finditer(sentence):
            out.append(ChangeRef('returns', 'add', (m.group(1),),
                                 _line_of(text, off + m.start())))
        for m in del_rx.finditer(sentence):
            out.append(ChangeRef('returns', 'delete', (m.group(1),),
                                 _line_of(text, off + m.start())))
        for m in rep_rx.finditer(sentence):
            names = tuple(sorted(set(ident_rx.findall(m.group(1)))))
            if names:
                out.append(ChangeRef('returns', 'replace', names,
                                     _line_of(text, off + m.start())))
    out.sort(key=lambda c: (c.line, c.op))
    return out


# ---------------------------------------------------------------- 裁决的符号级状态

Ref = Tuple[str, Optional[str], str]


def _supersede_declarations(change_text: str, refs: List[Ref]) -> List[Tuple[Set[int], Set[str]]]:
    """需求里的肯定取代声明：[(序号集合, 句内提到的符号集合)]。"""
    neg_rx = re.compile(config.SUPERSEDE_NEGATION_PATTERN)
    ref_rx = re.compile(config.RULING_REF_PATTERN)
    out: List[Tuple[Set[int], Set[str]]] = []
    for _off, sentence in _sentences(change_text):
        affirmative = False
        for phrase in config.SUPERSEDE_PHRASES:
            start = 0
            while True:
                i = sentence.find(phrase, start)
                if i < 0:
                    break
                if neg_rx.search(sentence[:i]) is None:
                    affirmative = True
                start = i + 1
        if not affirmative:
            continue
        idx = set(int(m.group(1)) for m in ref_rx.finditer(sentence))
        syms = mentioned_symbols(sentence, refs)[0]
        out.append((idx, syms))
    return out


def _covers(decl: Tuple[Set[int], Set[str]], index: int, entity: str) -> bool:
    idx, syms = decl
    if not idx and not syms:
        return False
    if idx and index not in idx:
        return False
    return entity in syms or (bool(idx) and not syms)


def _ruling_states(
    change_text: str,
    rulings: Sequence[RulingItem],
    refs: List[Ref],
    mentioned: Set[str],
) -> List[RulingState]:
    decls = _supersede_declarations(change_text, refs)
    states: List[RulingState] = []
    for r in sorted(rulings, key=lambda x: x.index):
        text = r.symbol if r.symbol is not None else r.fact.text
        applies = mentioned_symbols(text, refs)[0]
        if applies:
            is_global = False
            app = tuple(sorted(applies))
            ment = tuple(sorted(applies & mentioned))
        elif r.symbol is not None:
            continue
        else:
            is_global = True
            app = ()
            ment = tuple(sorted(mentioned))
        sup = tuple(e for e in ment if any(_covers(d, r.index, e) for d in decls))
        states.append(RulingState(r.index, r.fact, is_global, app, ment, sup))
    return states


# ---------------------------------------------------------------- pairs / drift

def _src_line(src: str) -> int:
    tail = src.rsplit(':', 1)[-1]
    return int(tail) if tail.isdigit() else 1


def _first_mention_line(text: str, entity: str, refs: List[Ref]) -> int:
    for h in _scan(text, refs):
        if h.entities == {entity}:
            return _line_of(text, h.start)
    return 1


def _contract_ref(entity: str, declared: Sequence) -> Optional[TaskFacts]:
    same = [d for d in declared if d.entity == entity]
    for d in same:
        if d.status == 'resolved':
            return d.signature_fact
    if len(same) == 1 and same[0].status in ('unresolved', 'no_code'):
        return same[0].signature_fact
    return None


def _build_pairs(
    change_text: str,
    mentioned: Set[str],
    code_sig: Dict[str, Optional[TaskFacts]],
    states: List[RulingState],
    evidence: Evidence,
    refs: List[Ref],
) -> Tuple[List[SymbolPair], List[MissingItem]]:
    pairs: List[SymbolPair] = []
    missing: List[MissingItem] = []
    for s in sorted(mentioned):
        before = code_sig.get(s)
        cref = _contract_ref(s, evidence.declared)
        changes = tuple(return_changes(change_text, s, refs))
        kind = 'unknown'
        after: Optional[TaskFacts] = None
        a_line = a_end = 1
        decl = find_signature_decl(change_text, s, refs)
        if decl is not None:
            kind, a_line, a_end = 'requirement', decl.start_line, decl.end_line
        else:
            for st in states:
                if s not in st.targets():
                    continue
                if find_signature_decl(st.fact.text, s, refs) is not None:
                    kind, after = 'ruling', st.fact
                    a_line = a_end = _src_line(st.fact.src)
                    break
        if kind == 'unknown':
            if cref is not None and (
                    before is None
                    or signatures_equivalent(before.text, cref.text) is False):
                kind, after = 'contract', cref
                a_line = a_end = _src_line(cref.src)
            elif changes:
                kind = 'returns_only'
                a_line = a_end = changes[0].line
            else:
                a_line = a_end = _first_mention_line(change_text, s, refs)
                missing.append(MissingItem(
                    'after:' + s, '需求没有给出变更后的完整签名，目标签名未知', False))
        pairs.append(SymbolPair(s, before, kind, after, a_line, a_end, cref, changes))
    return pairs, missing


def _build_drift(
    mentioned: Set[str],
    code_sig: Dict[str, Optional[TaskFacts]],
    evidence: Evidence,
) -> List[DriftItem]:
    out: List[DriftItem] = []
    for d in sorted(evidence.declared, key=lambda x: x.entity):
        if d.entity in mentioned:
            continue
        sf = d.signature_fact
        item: Optional[DriftItem] = None
        if d.status == 'resolved':
            code = code_sig.get(d.entity)
            if code is not None and \
                    signatures_equivalent(sf.text, code.text) is False:
                item = DriftItem(d.entity, 'signature_mismatch',
                                 sf.text, sf.src, code.text, code.src)
        elif d.status == 'unresolved':
            item = DriftItem(d.entity, 'symbol_missing', sf.text, sf.src, '', '')
        if item is not None and item not in out:
            out.append(item)
    return out


# ---------------------------------------------------------------- 第3项占位钩子

_IDENT_RE = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')


def _all_facts(facts: Sequence[TaskFacts], evidence: Evidence) -> List[TaskFacts]:
    out: List[TaskFacts] = list(facts)
    for f in evidence.facts:
        if f not in out:
            out.append(f)
    return out


def _sentences_mentioning(text: str, entity: str, refs: List[Ref]) -> List[str]:
    return [s for _off, s in _sentences(text)
            if entity in mentioned_symbols(s, refs)[0]]


def _requirement_codes(
    change_text: str, entity: str, facts: Sequence[TaskFacts],
    evidence: Evidence, refs: List[Ref],
) -> Set[str]:
    code_rx = re.compile(config.ERROR_CODE_PATTERN)
    codes: Set[str] = set(classify_error_codes(
        '。'.join(_sentences_mentioning(change_text, entity, refs)))[0])
    for d in evidence.declared:
        if d.entity == entity:
            for f in d.error_facts:
                codes.update(m.group(0) for m in code_rx.finditer(f.text))
    for f in facts:
        if f.kind == 'raise' and f.entity == entity:
            codes.update(m.group(0) for m in code_rx.finditer(f.text))
    return codes


def _conflicts(change_text, states, symbols, facts, evidence, refs) -> List[MissingItem]:
    out: List[MissingItem] = []
    allf = _all_facts(facts, evidence)
    code_rx = re.compile(config.ERROR_CODE_PATTERN)
    ret_rule_rx = _rx('RETURN_RULE_PATTERN')
    keep_rx = _rx('PARAM_KEEP_PATTERN')
    del_rx = _rx('PARAM_DELETE_BOUND_PATTERN')
    for st in states:
        targets = st.targets()
        if not targets:
            continue
        rtext = st.fact.text
        src = st.fact.src
        idx = st.index
        has_codes = code_rx.search(rtext) is not None
        rset: Set[str] = set()
        for m in ret_rule_rx.finditer(rtext):
            rset |= set(_IDENT_RE.findall(m.group(1)))
        rule_matches = ret_rule_rx.search(rtext) is not None
        keep: Set[str] = set(m.group(1) for m in keep_rx.finditer(rtext))
        allow, forbid = classify_error_codes(rtext) if has_codes else ([], [])
        sig_applies = False
        for s in targets:
            d_r = find_signature_decl(rtext, s, refs)
            d_q = find_signature_decl(change_text, s, refs)
            if d_r is not None:
                sig_applies = True
            # 错误码
            if has_codes:
                e = _requirement_codes(change_text, s, allf, evidence, refs)
                bad: Set[str] = set()
                if allow:
                    bad |= e - set(allow)
                bad |= e & set(forbid)
                if bad:
                    out.append(MissingItem(
                        'conflict:%d:%s' % (idx, s),
                        '错误码 %s 与裁决（%s）规定的许可 %s 禁止 %s 冲突，且需求未写明取代裁决[%d]'
                        % (','.join(sorted(bad)), src, ','.join(allow), ','.join(forbid), idx),
                        True))
            # 返回字段
            if rset:
                parts: List[str] = []
                for c in return_changes(change_text, s, refs):
                    if c.op == 'add':
                        diff = set(c.fields) - rset
                    elif c.op == 'delete':
                        diff = set(c.fields) & rset
                    else:
                        diff = set(c.fields) ^ rset
                    if diff:
                        parts.append('%s %s' % (c.op, ','.join(sorted(diff))))
                if parts:
                    out.append(MissingItem(
                        'conflict:%d:%s:returns' % (idx, s),
                        '返回字段变更（%s）与裁决（%s）规定的 %s 冲突，且需求未写明取代裁决[%d]'
                        % ('；'.join(parts), src, ','.join(sorted(rset)), idx),
                        True))
            # 签名
            if d_r is not None and d_q is not None and \
                    signatures_equivalent(d_r.text, d_q.text) is False:
                out.append(MissingItem(
                    'conflict:%d:%s:signature' % (idx, s),
                    '需求给出的签名与裁决（%s）规定的签名不一致，且需求未写明取代裁决[%d]'
                    % (src, idx), True))
            # 参数
            if keep:
                q: Set[str] = set()
                for sentence in _sentences_mentioning(change_text, s, refs):
                    for m in del_rx.finditer(sentence):
                        # 句中写了「<符号> 的 <参数>」时，所删参数按该符号绑定：符号不是 s 就不算删 s 的参数
                        if m.group(1) is not None and \
                                s not in mentioned_symbols(m.group(1), refs)[0]:
                            continue
                        q.add(m.group(2))
                if d_q is not None:
                    ps = parse_signature(d_q.text)
                    if ps is not None:
                        have = set(p.lstrip('*') for p in ps.params)
                        q |= set(k for k in keep if k not in have)
                both = keep & q
                if both:
                    out.append(MissingItem(
                        'conflict:%d:%s:params' % (idx, s),
                        '参数 %s 须保留（裁决 %s），需求却删除了它，且需求未写明取代裁决[%d]'
                        % (','.join(sorted(both)), src, idx), True))
        if not has_codes and not rule_matches and not sig_applies and not keep:
            out.append(MissingItem(
                'ruling_unchecked:%d' % idx,
                '裁决 %d 不是可自动核对的写法，请人工核对需求是否与它冲突' % idx, False))
    return out


def _unowned_items(evidence) -> List[MissingItem]:
    return [MissingItem('module:' + p, '文件不属于 CONTRACT.json 里任何模块', False)
            for p in evidence.unowned]


# ---------------------------------------------------------------- 三态

_QUOTE_OPEN_RE = re.compile(r'^\s*[rRuUbBfF]{0,2}(?:\'\'\'|"""|\'|")')
_CLAUSE_STRIP = ' \t\r\n.:：。'


def _strip_delims(text: str) -> str:
    m = _QUOTE_OPEN_RE.match(text)
    if m:
        text = text[m.end():]
        t = text.rstrip()
        for q in ("'''", '"""', "'", '"'):
            if t.endswith(q):
                text = t[:-len(q)]
                break
    return text


def _clauses(text: str) -> List[str]:
    out: List[str] = []
    for raw in re.split(config.CLAUSE_SPLIT_PATTERN, text):
        c = ' '.join(raw.strip(_CLAUSE_STRIP).split())
        c = c.strip(_CLAUSE_STRIP)
        for prefix in config.NA_CLAUSE_PREFIXES:
            if c.startswith(prefix):
                c = c[len(prefix):].strip()
                break
        if c:
            out.append(c)
    return out


def _has_return_word(clause: str) -> bool:
    neg = re.compile(config.NEGATED_RETURN_PATTERN)
    for mk in config.RETURN_MARKERS:
        start = 0
        while True:
            i = clause.find(mk, start)
            if i < 0:
                break
            if neg.search(clause[:i]) is None:
                return True
            start = i + 1
    return False


def _has_example_text(text: str) -> bool:
    if re.search(config.EXAMPLE_CONTENT_PATTERN, text) is not None:
        return True
    return '>>>' in text


def _aspect_texts(entity: str, allf: List[TaskFacts]) -> List[str]:
    out: List[str] = []
    for f in allf:
        if f.entity != entity:
            continue
        if f.kind == 'docstring':
            out.append(_strip_delims(f.text))
        elif f.kind == 'contract_behavior':
            out.append(f.text)
    return out


def _aspects(selected, symbols, facts, evidence, mentioned):
    allf = _all_facts(facts, evidence)
    chosen = set(selected)
    funcs: Dict[str, CodeSymbol] = {}
    for c in symbols:
        if c.kind == 'function' and c.path in chosen and c.entity not in funcs:
            funcs[c.entity] = c
    names = sorted(funcs)
    if mentioned:
        names = [n for n in names if n in mentioned]
    na_all = (tuple(config.NA_INPUT_PHRASES) + tuple(config.NA_OUTPUT_PHRASES)
              + tuple(config.NA_EXCEPTION_PHRASES) + tuple(config.NA_EXAMPLE_PHRASES))
    aspects: List[Aspect] = []
    missing: List[MissingItem] = []
    for ent in names:
        sym = funcs[ent]
        texts = _aspect_texts(ent, allf)
        clauses = [c for t in texts for c in _clauses(t)]
        ps = parse_signature(sym.signature.text) if sym.signature is not None else None
        ret_word = any(_has_return_word(c) for c in clauses if c not in na_all)

        def declared(phrases) -> bool:
            return any(c in phrases for c in clauses)

        reasons: Dict[str, str] = {}
        # input
        has_params = ps is not None and len(ps.params) > 0
        if declared(config.NA_INPUT_PHRASES):
            if has_params:
                inp, reasons['input'] = STATE_UNKNOWN, 'input证据矛盾'
            else:
                inp = STATE_NA
        elif ps is not None and ps.has_parens:
            inp = STATE_EVIDENCE
        else:
            inp, reasons['input'] = STATE_UNKNOWN, 'input未知'
        # output
        ret = ps.returns if ps is not None else None
        strong = (ret is not None and ret != 'None') or ret_word
        if declared(config.NA_OUTPUT_PHRASES):
            if strong:
                out_s, reasons['output'] = STATE_UNKNOWN, 'output证据矛盾'
            else:
                out_s = STATE_NA
        elif ret is not None or ret_word:
            out_s = STATE_EVIDENCE
        else:
            out_s, reasons['output'] = STATE_UNKNOWN, 'output未知'
        # exception
        decl = declared(config.NA_EXCEPTION_PHRASES)
        ev = any(f.entity == ent and f.kind in ('raise', 'contract_error') for f in allf) \
            or any(d.entity == ent and d.error_facts for d in evidence.declared)
        if ev and decl:
            exc, reasons['exception'] = STATE_UNKNOWN, 'exception证据矛盾'
        elif ev:
            exc = STATE_EVIDENCE
        elif decl:
            exc = STATE_NA
        else:
            exc, reasons['exception'] = STATE_UNKNOWN, '未见直接 raise（不等于不抛异常）'
        # examples
        decl = declared(config.NA_EXAMPLE_PHRASES)
        ev = any(f.entity == ent and f.kind == 'example' for f in allf) \
            or any(_has_example_text(t) for t in texts)
        if ev and decl:
            exm, reasons['examples'] = STATE_UNKNOWN, 'examples证据矛盾'
        elif ev:
            exm = STATE_EVIDENCE
        elif decl:
            exm = STATE_NA
        else:
            exm, reasons['examples'] = STATE_UNKNOWN, 'examples未知'
        aspects.append(Aspect(ent, inp, out_s, exc, exm))
        for dim in ('input', 'output', 'exception', 'examples'):
            if dim in reasons:
                missing.append(MissingItem('%s:%s' % (ent, dim), reasons[dim], False))
    return aspects, missing


# ---------------------------------------------------------------- 主干

def reconcile(
    change_text: str,
    selected: Sequence[str],
    symbols: Sequence[CodeSymbol],
    facts: Sequence[TaskFacts],
    evidence: Evidence,
) -> Reconciliation:
    refs: List[Ref] = [(c.entity, c.path, c.qualname) for c in symbols]
    for d in evidence.declared:
        if d.status in ('unresolved', 'no_code') and d.qualname is not None:
            refs.append((d.entity, None, d.qualname))
    refs = _norm_refs(refs)

    mentioned, ambiguous = mentioned_symbols(change_text, refs)
    states = _ruling_states(change_text, evidence.rulings, refs, mentioned)

    code_sig: Dict[str, Optional[TaskFacts]] = {}
    for c in symbols:
        if code_sig.get(c.entity) is None:
            code_sig[c.entity] = c.signature

    pairs, after_missing = _build_pairs(
        change_text, mentioned, code_sig, states, evidence, refs)
    drift = _build_drift(mentioned, code_sig, evidence)

    missing: List[MissingItem] = list(ambiguous) + after_missing
    missing += _conflicts(change_text, states, symbols, facts, evidence, refs)
    missing += _unowned_items(evidence)
    aspects, aspect_missing = _aspects(selected, symbols, facts, evidence, mentioned)
    missing += aspect_missing
    missing += evidence.missing
    uniq: List[MissingItem] = []
    for m in missing:
        if m not in uniq:
            uniq.append(m)
    uniq.sort(key=lambda m: m.key)

    return Reconciliation(
        pairs=pairs,
        drift=drift,
        missing=uniq,
        rulings=[st.fact for st in states if not st.is_superseded()],
        superseded=[st.fact for st in states if st.is_superseded()],
        ruling_states=states,
        mentioned_entities=set(mentioned),
        aspects=list(aspects),
    )
