import { t } from './i18n.js';

const DIRECT = new Set(['id', 'href', 'type', 'name', 'for', 'placeholder', 'role', 'rows', 'title', 'min', 'max']);
const BOOL = new Set(['hidden', 'disabled', 'checked', 'required', 'novalidate', 'value', 'selected']);

export function h(tag, attrs, ...children) {
  const el = window.document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k === 'class') {
      if (v) el.className = v;
    } else if (k.startsWith('data-') || k.startsWith('aria-') || DIRECT.has(k)) {
      if (v !== null && v !== undefined && v !== false) el.setAttribute(k, v === true ? '' : String(v));
    } else if (k.startsWith('on') && typeof v === 'function') {
      el.addEventListener(k.slice(2), v);
    } else if (BOOL.has(k)) {
      if (k === 'value') {
        if (v !== null && v !== undefined) el.value = v;
      } else if (v) {
        el[k] = true;
        if (k === 'novalidate' || k === 'required' || k === 'hidden') el.setAttribute(k, '');
      }
    } else if (v !== null && v !== undefined && v !== false) {
      el.setAttribute(k, v === true ? '' : String(v));
    }
  }
  const add = (c) => {
    if (c === null || c === undefined || c === false) return;
    if (Array.isArray(c)) c.forEach(add);
    else if (typeof c === 'string' || typeof c === 'number') el.appendChild(window.document.createTextNode(String(c)));
    else el.appendChild(c);
  };
  children.forEach(add);
  return el;
}

export function clear(el) {
  while (el.firstChild) el.removeChild(el.firstChild);
}

export function showMessage(kind, text) {
  const m = window.document.getElementById('message');
  if (!m) return;
  m.textContent = text;
  m.setAttribute('data-kind', kind);
  m.removeAttribute('hidden');
}

export function clearMessage() {
  const m = window.document.getElementById('message');
  if (!m) return;
  m.textContent = '';
  m.setAttribute('hidden', '');
  m.removeAttribute('data-kind');
}

const STATUS_KEYS = new Set(['outside', 'running', 'waiting', 'done', 'error', 'aborted', 'interrupted']);
export function statusLabel(status) {
  return STATUS_KEYS.has(status) ? t('status.' + status) : status;
}

// 步骤名（流程里的固定名字，不译）→ 显示用的动作
export const STEP_VERB = { '发言': '发言', '追问': '回答追问', '主持判断': '判断', '会议结论': '写结论' };
const STEP_VERB_KEY = { '发言': 'verb.speech', '追问': 'verb.reply', '主持判断': 'verb.check', '会议结论': 'verb.decision' };
export function stepVerb(name) {
  return STEP_VERB_KEY[name] ? t(STEP_VERB_KEY[name]) : name;
}

export function turnLine(status, cur, { me, write, error } = {}) {
  switch (status) {
    case 'running':
      return { state: 'running', text: cur ? t('turn.running', { role: cur.role, verb: stepVerb(cur.name) }) : t('turn.runningAny') };
    case 'waiting': {
      const c = cur || {};
      if (write && c.role === me && (c.reason === undefined || c.reason === null || c.reason === 'human')) {
        return { state: 'waiting-me', text: t('turn.waitingMe', { role: c.role, verb: stepVerb(c.name) }) };
      }
      return { state: 'waiting-other', text: t('turn.waitingOther', { role: c.role, verb: stepVerb(c.name) }) };
    }
    case 'done': return { state: 'done', text: t('turn.done') };
    case 'outside': return { state: 'outside', text: t('turn.outside') };
    case 'error': return { state: 'error', text: t('turn.error', { error: error || t('turn.unknownError') }) };
    case 'aborted': return { state: 'aborted', text: t('turn.aborted') };
    case 'interrupted': return { state: 'interrupted', text: t('turn.interrupted') };
    default: return { state: status, text: statusLabel(status) };
  }
}

export function formatTime(iso) {
  if (!iso) return '';
  const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2}))?(?:\.\d+)?(Z|[+-]\d{2}:?\d{2})?$/.exec(iso);
  if (!m) return iso;
  let tz = m[7] || 'Z';
  if (/^[+-]\d{4}$/.test(tz)) tz = tz.slice(0, 3) + ':' + tz.slice(3);
  const d = new Date(`${m[1]}-${m[2]}-${m[3]}T${m[4]}:${m[5]}:${m[6] || '00'}${tz}`);
  if (isNaN(d.getTime())) return iso;
  const p = (n) => String(n).padStart(2, '0');
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}
