// 开会页：填议题和背景，按发言顺序选参会者，选主持人，启动后跳到会议室
import { h, clear, showMessage, clearMessage } from '../ui.js';
import { getEntries, startMeeting } from '../api.js';
import { MEETING_ENTRY } from '../env.js';
import { t } from '../i18n.js';

const MODERATOR_DEFAULT = 'MODERATOR';

function isHuman(agent) {
  return !!agent && agent.model === 'human';
}

export function mount(container, ctx) {
  let alive = true;
  let submitting = false;

  const back = h('a', { id: 'back-to-list', href: '#/' }, t('start.back'));
  container.appendChild(h('h1', { id: 'start-title' }, t('nav.new')));

  if (!ctx.write) {
    container.appendChild(h('p', { id: 'readonly-notice' }, t('start.readonly')));
    container.appendChild(back);
    return { destroy() { alive = false; } };
  }

  const body = h('div', { id: 'start-body' }, h('p', { id: 'start-loading' }, t('common.loading')));
  container.appendChild(body);
  container.appendChild(back);

  function buildForm(agents) {
    const byName = new Map(agents.map((a) => [a.name, a]));
    const attendees = []; // 按发言顺序的卡名

    const topic = h('input', { id: 'topic', type: 'text', name: 'topic', required: true, placeholder: t('start.topicPh') });
    const background = h('textarea', { id: 'background', name: 'background', rows: 3, placeholder: t('start.backgroundPh') });
    // 代码目录（可选）：填了，参会的 AI 发言、主持人判断和写结论时都能在这里只读看代码（meeting.zs 的 repo）
    const repo = h('input', { id: 'repo', type: 'text', name: 'repo',
      placeholder: t('start.repoPh') });
    const poolBox = h('div', { id: 'card-pool' });
    const emptyBox = h('div', { class: 'attendee-empty-box' });
    const list = h('ul', { id: 'attendee-list' });
    const moderator = h('select', { id: 'moderator', name: 'moderator' });
    const submit = h('button', { id: 'start-submit', type: 'submit' }, t('nav.new'));

    const addButtons = new Map();

    if (!agents.length) {
      poolBox.appendChild(h('p', { id: 'card-pool-empty' }, t('start.noCards')));
    }
    for (const a of agents) {
      const human = isHuman(a);
      const btn = h('button', { class: 'card-add', type: 'button', onclick: () => addAttendee(a.name) }, t('start.add'));
      addButtons.set(a.name, btn);
      poolBox.appendChild(h('div', { class: 'card', 'data-name': a.name, 'data-human': human ? 'true' : 'false' },
        h('span', { class: 'card-name' }, a.name),
        human ? h('span', { class: 'card-human' }, t('start.human')) : null,
        h('span', { class: 'card-desc' }, a.description || ''),
        btn));
    }

    for (const a of agents) {
      moderator.appendChild(h('option', { value: a.name }, isHuman(a) ? t('start.humanOption', { name: a.name }) : a.name));
    }
    if (agents.length) {
      moderator.value = byName.has(MODERATOR_DEFAULT) ? MODERATOR_DEFAULT : agents[0].name;
    }

    function addAttendee(name) {
      if (attendees.includes(name)) return;
      attendees.push(name);
      renderAttendees();
    }
    function move(i, d) {
      const j = i + d;
      if (j < 0 || j >= attendees.length) return;
      const tmp = attendees[i];
      attendees[i] = attendees[j];
      attendees[j] = tmp;
      renderAttendees();
    }
    function removeAt(i) {
      attendees.splice(i, 1);
      renderAttendees();
    }

    function renderAttendees() {
      clear(list);
      clear(emptyBox);
      if (!attendees.length) {
        emptyBox.appendChild(h('p', { id: 'attendee-empty' }, t('start.noAttendees')));
      }
      attendees.forEach((name, i) => {
        list.appendChild(h('li', { class: 'attendee-item', 'data-name': name },
          h('span', { class: 'attendee-no' }, String(i + 1)),
          h('span', { class: 'attendee-name' }, name),
          h('button', { class: 'attendee-up', type: 'button', disabled: i === 0, onclick: () => move(i, -1) }, t('start.up')),
          h('button', { class: 'attendee-down', type: 'button', disabled: i === attendees.length - 1, onclick: () => move(i, 1) }, t('start.down')),
          h('button', { class: 'attendee-remove', type: 'button', onclick: () => removeAt(i) }, t('start.remove'))));
      });
      for (const [name, btn] of addButtons) btn.disabled = attendees.includes(name);
    }

    async function onSubmit(ev) {
      ev.preventDefault();
      if (submitting) return;
      const tp = topic.value.trim();
      if (!tp) {
        showMessage('error', t('start.errTopic'));
        return;
      }
      if (!attendees.length) {
        showMessage('error', t('start.errAttendee'));
        return;
      }
      const vars = {
        topic: tp,
        attendees: attendees.join(','),
        moderator: moderator.value,
      };
      const bg = background.value.trim();
      if (bg) vars.background = bg;
      const rp = repo.value.trim();
      if (rp) vars.repo = rp;
      submitting = true;
      submit.disabled = true;
      clearMessage();
      try {
        const res = await startMeeting(vars);
        if (!alive) return;
        window.location.hash = '#/room/' + encodeURIComponent(res.name);
      } catch (e) {
        if (!alive) return;
        showMessage('error', e && e.message ? e.message : t('common.requestFailed'));
        submitting = false;
        submit.disabled = false;
      }
    }

    const form = h('form', { id: 'start-form', novalidate: true, onsubmit: onSubmit },
      h('label', { for: 'topic' }, t('start.topic')),
      topic,
      h('label', { for: 'background' }, t('start.background')),
      background,
      h('label', { for: 'repo' }, t('start.repo')),
      repo,
      h('h2', null, t('start.attendees')),
      h('div', { class: 'start-cols' },
        h('div', null, h('h3', null, t('start.pool')), poolBox),
        h('div', null, h('h3', null, t('start.chosen')), emptyBox, list)),
      h('label', { for: 'moderator' }, t('start.moderator')),
      moderator,
      h('p', null, submit));
    renderAttendees();
    return form;
  }

  async function load() {
    let data;
    try {
      data = await getEntries();
    } catch (e) {
      if (!alive) return;
      clear(body);
      showMessage('error', e && e.message ? e.message : t('common.requestFailed'));
      return;
    }
    if (!alive) return;
    clear(body);
    const entries = data && Array.isArray(data.entries) ? data.entries : [];
    const agents = data && Array.isArray(data.agents) ? data.agents.filter((a) => a && typeof a.name === 'string') : [];
    if (!entries.some((e) => e && e.entry === MEETING_ENTRY)) {
      body.appendChild(h('p', { id: 'start-missing' }, t('start.noEntry')));
      return;
    }
    body.appendChild(buildForm(agents));
  }

  load();

  return { destroy() { alive = false; } };
}
