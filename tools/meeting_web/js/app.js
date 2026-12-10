import { isWritable, getMe, getPollMs } from './env.js';
import { clear, showMessage, clearMessage } from './ui.js';
import { t, initLang, getLang, setLang } from './i18n.js';
import * as listPage from './pages/list.js';
import * as startPage from './pages/start.js';
import * as roomPage from './pages/room.js';

export function parseHash(hash) {
  const hs = hash || '';
  if (hs === '#/new') return { page: 'new' };
  if (hs.startsWith('#/room/')) {
    const x = hs.slice('#/room/'.length);
    if (x) {
      try {
        return { page: 'room', params: { name: decodeURIComponent(x) } };
      } catch (e) {
        return { page: 'list' };
      }
    }
  }
  return { page: 'list' };
}

const PAGES = { list: listPage, new: startPage, room: roomPage };

const doc = window.document;
const env = { write: isWritable(), me: getMe(), pollMs: getPollMs() };
let current = null;

// index.html 里的静态文字：data-i18n（文字）、data-i18n-aria-label（aria-label）
function applyStatic() {
  for (const el of doc.querySelectorAll('[data-i18n]')) el.textContent = t(el.getAttribute('data-i18n'));
  for (const el of doc.querySelectorAll('[data-i18n-aria-label]')) el.setAttribute('aria-label', t(el.getAttribute('data-i18n-aria-label')));
  const lang = getLang();
  for (const b of doc.querySelectorAll('#lang-switch [data-lang]')) {
    b.setAttribute('aria-pressed', b.getAttribute('data-lang') === lang ? 'true' : 'false');
  }
}

function setupTopbar() {
  applyStatic();
  const me = doc.getElementById('me-name');
  me.textContent = t('app.me', { me: env.me });
  me.setAttribute('data-me', env.me);
  const badge = doc.getElementById('mode-badge');
  badge.setAttribute('data-mode', env.write ? 'write' : 'readonly');
  badge.textContent = env.write ? t('app.writable') : t('app.readonly');
  const nav = doc.getElementById('nav-new');
  if (env.write) nav.removeAttribute('hidden');
  else nav.setAttribute('hidden', '');
}

// 切语言：顶栏重写，当前页按原路由重新挂一次
function switchLang(lang) {
  if (lang === getLang()) return;
  setLang(lang);
  setupTopbar();
  route();
}

function setupLangSwitch() {
  for (const b of doc.querySelectorAll('#lang-switch [data-lang]')) {
    // 用 <span role="button"> 而不是 <button>/<a>：只读页面要求没有表单控件、链接都是页内的
    b.addEventListener('click', () => switchLang(b.getAttribute('data-lang')));
    b.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); switchLang(b.getAttribute('data-lang')); }
    });
  }
}

function route() {
  if (current) {
    try {
      current.destroy();
    } catch (e) {
      // 旧页面清理失败不影响切换
    }
    current = null;
  }
  clearMessage();
  const app = doc.getElementById('app');
  clear(app);
  const r = parseHash(window.location.hash);
  app.setAttribute('data-page', r.page);
  const navList = doc.getElementById('nav-list');
  const navNew = doc.getElementById('nav-new');
  if (r.page === 'new') {
    navNew.setAttribute('aria-current', 'page');
    navList.removeAttribute('aria-current');
  } else {
    navList.setAttribute('aria-current', 'page');
    navNew.removeAttribute('aria-current');
  }
  try {
    current = PAGES[r.page].mount(app, { params: r.params || {}, write: env.write, me: env.me, pollMs: env.pollMs });
  } catch (e) {
    current = null;
    clear(app);
    showMessage('error', t('app.pageError', { msg: e && e.message ? e.message : String(e) }));
  }
}

initLang();
setupTopbar();
setupLangSwitch();
window.addEventListener('hashchange', route);
route();
