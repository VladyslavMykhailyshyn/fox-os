/* Fox Board shared core: helpers, icons, actions, notes parsing, demo data.
   Pages call Fox.start(render) and read Fox.state. No external code. */
'use strict';
const Fox = (() => {
  const DEMO = new URLSearchParams(location.search).has('demo');
  const LANE_UA = {cases: 'тест-кейси', tests: 'приховані E2E', verify: 'прогін тестів', review: "рев'ю", release: 'реліз', author: 'автор'};
  const STEP_UA = {cases: 'кейси', author: 'розробка', verify: 'перевірка', release: 'реліз'};
  const ROLE = {developer: 'DEV', qa: 'QA', reviewer: 'REV', release: 'REL', designer: 'DES', seo: 'SEO', devops: 'OPS', researcher: 'RES', writer: 'WRI', thinker: 'THK'};
  const drafts = new Map();
  const S = {state: null, typing: false, render: null};

  /* ── DOM ── */
  function el(tag, attrs, ...kids) {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v == null || v === false) continue;
      if (k === 'class') e.className = v;
      else if (k === 'style') e.style.cssText = v;
      else if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
      else e.setAttribute(k, v);
    }
    add(e, ...kids);
    return e;
  }
  const clean = k => k.flat(Infinity).filter(x => x != null && x !== false).map(x => x instanceof Node ? x : document.createTextNode(String(x)));
  function fill(n, ...k) { n.replaceChildren(...clean(k)); }
  function add(n, ...k) { n.append(...clean(k)); }
  const css = v => getComputedStyle(document.documentElement).getPropertyValue(v).trim();

  /* ── icons: shape + colour, never colour alone. Static markup only, no data inside. ── */
  function svg(d, color, cls = '') {
    const s = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    s.setAttribute('viewBox', '0 0 14 14'); s.setAttribute('class', 'ic ' + cls); s.setAttribute('aria-hidden', 'true');
    s.innerHTML = d.replaceAll('$C', color).replaceAll('$B', css('--ic-cut') || '#0e0e10');
    return s;
  }
  const ICON = {
    todo: c => svg('<circle cx="7" cy="7" r="5.5" fill="none" stroke="$C" stroke-width="1.5" stroke-dasharray="2.2 1.6"/>', c),
    doing: c => svg('<circle cx="7" cy="7" r="5.5" fill="none" stroke="$C" stroke-width="1.5" opacity=".35"/><path d="M7 1.5A5.5 5.5 0 0 1 12.5 7" fill="none" stroke="$C" stroke-width="1.5" stroke-linecap="round"/>', c, 'spin'),
    wait: c => svg('<circle cx="7" cy="7" r="5.5" fill="$C"/><circle cx="7" cy="7" r="2" fill="$B"/>', c),
    question: c => svg('<circle cx="7" cy="7" r="5.5" fill="$C"/><path d="M5.4 5.4a1.7 1.7 0 1 1 2.3 1.6c-.5.2-.7.5-.7 1v.3" fill="none" stroke="$B" stroke-width="1.3" stroke-linecap="round"/><circle cx="7" cy="10.1" r=".75" fill="$B"/>', c),
    plan: c => svg('<rect x="1.5" y="1.5" width="11" height="11" rx="3" fill="$C"/><path d="M4.3 5h5.4M4.3 7h5.4M4.3 9h3.4" stroke="$B" stroke-width="1.2" stroke-linecap="round"/>', c),
    done: c => svg('<circle cx="7" cy="7" r="5.5" fill="$C"/><path d="M4.6 7.1l1.7 1.7 3.2-3.4" fill="none" stroke="$B" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/>', c),
    warn: c => svg('<path d="M7 1.6l5.6 10H1.4z" fill="$C" stroke="$C" stroke-linejoin="round"/><path d="M7 5.4v2.9" stroke="$B" stroke-width="1.4" stroke-linecap="round"/><circle cx="7" cy="10" r=".75" fill="$B"/>', c),
    stop: c => svg('<circle cx="7" cy="7" r="5.5" fill="$C"/><path d="M4.8 4.8l4.4 4.4M9.2 4.8l-4.4 4.4" stroke="$B" stroke-width="1.4" stroke-linecap="round"/>', c),
    pause: c => svg('<rect x="3" y="2.5" width="2.6" height="9" rx="1" fill="$C"/><rect x="8.4" y="2.5" width="2.6" height="9" rx="1" fill="$C"/>', c),
    inbox: c => svg('<path d="M1.8 8.2l1.6-5.4h7.2l1.6 5.4v3H1.8z M1.8 8.2h3l.8 1.4h2.8l.8-1.4h3" fill="none" stroke="$C" stroke-width="1.3" stroke-linejoin="round"/>', c),
    search: c => svg('<circle cx="6" cy="6" r="4" fill="none" stroke="$C" stroke-width="1.4"/><path d="M9 9l3.2 3.2" stroke="$C" stroke-width="1.4" stroke-linecap="round"/>', c),
    play: c => svg('<path d="M4 2.5l7 4.5-7 4.5z" fill="$C"/>', c),
    note: c => svg('<path d="M3 2h6l2 2v8H3z" fill="none" stroke="$C" stroke-width="1.3" stroke-linejoin="round"/><path d="M5 6h4M5 8.5h4" stroke="$C" stroke-width="1.2" stroke-linecap="round"/>', c),
  };

  /* ── text ── */
  function ago(iso) {
    if (!iso) return '';
    const d = new Date(iso); if (isNaN(d)) return '';
    const m = Math.max(0, Math.round((Date.now() - d) / 60000));
    if (m < 60) return `${m} хв`;
    const h = Math.floor(m / 60);
    return h < 48 ? `${h} год` : `${Math.floor(h / 24)} дн`;
  }
  const clock = iso => { const d = new Date(iso); return isNaN(d) ? '' : d.toLocaleString('uk-UA', {day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit'}); };
  function plural(n, one, few, many) { const a = n % 10, b = n % 100; return a === 1 && b !== 11 ? one : a >= 2 && a <= 4 && (b < 10 || b >= 20) ? few : many; }
  function toast(t) {
    let m = document.getElementById('msg');
    if (!m) { m = el('div', {id: 'msg', role: 'status'}); document.body.append(m); }
    m.textContent = t; m.style.display = 'block';
    clearTimeout(toast.t); toast.t = setTimeout(() => (m.style.display = 'none'), 4000);
  }

  /* ── notes: "- <iso> <who>: text" and "- <iso> QUESTION|ANSWER from <who>: text" ── */
  function parseNotes(s) {
    const out = []; if (!s) return out;
    const re = /^- (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d) /gm;
    const marks = [...s.matchAll(re)];
    const head = (marks.length ? s.slice(0, marks[0].index) : s).trim();
    if (head) out.push({at: '', kind: 'brief', who: '', text: head});
    marks.forEach((m, i) => {
      let body = s.slice(m.index + m[0].length, i + 1 < marks.length ? marks[i + 1].index : s.length).trim();
      let kind = 'note', who = 'fox', k = body.match(/^(QUESTION|ANSWER|DECISION) from ([\w-]+)(?: \([^)]*\))?:\s*/);
      if (k) { kind = k[1].toLowerCase(); who = k[2]; body = body.slice(k[0].length); }
      else if ((k = body.match(/^([\w-]+): /))) { who = k[1]; body = body.slice(k[0].length); if (/failed|error|lost/i.test(body)) kind = 'error'; }
      out.push({at: m[1], kind, who, text: body});
    });
    return out;
  }
  function parseResults(s) {
    const out = []; if (!s) return out;
    const marks = [...s.matchAll(/^### (\S+)\/(\S+) · round (\d+)(?: · (\S+))?\s*$/gm)];
    marks.forEach((m, i) => out.push({step: m[1], lane: m[2], round: +m[3], at: m[4] || '',
      text: s.slice(m.index + m[0].length, i + 1 < marks.length ? marks[i + 1].index : s.length).trim()}));
    return out;
  }
  /* the open question to the owner: the last QUESTION after the last ANSWER */
  function openQuestion(t) {
    if (t.check !== 'question') return null;
    const n = parseNotes(t.notes);
    for (let i = n.length - 1; i >= 0; i--) { if (n[i].kind === 'answer') return null; if (n[i].kind === 'question') return n[i]; }
    return null;
  }

  /* ── state helpers ── */
  function laneStatus(l) {
    if (l.state === 'done') return {key: 'done', label: 'готово'};
    if (l.state !== 'doing') return {key: 'todo', label: 'чекає черги'};
    if (l.live === 'blocked') return {key: 'warn', label: 'сесія чекає (blocked)' + (l.blocked_min ? ' ' + l.blocked_min + ' хв' : ''), bad: true};
    if (l.idle_min) return {key: 'warn', label: 'сесія стоїть без руху ' + l.idle_min + ' хв', bad: true};
    if (l.live === 'gone') return {key: 'stop', label: 'сесії нема', bad: true};
    return {key: 'doing', label: 'працює'};
  }
  const laneIcon = l => { const s = laneStatus(l); return ICON[s.key](css({done: '--text-3', todo: '--text-3', warn: '--warn', stop: '--crit', doing: '--good'}[s.key])); };
  const roleOf = l => l.lane in ROLE ? l.lane : (l.mode === 'review' ? 'reviewer' : l.mode === 'release' ? 'release' : l.lane);
  const initials = l => ROLE[roleOf(l)] || l.lane.slice(0, 3).toUpperCase();
  function counts(st, proj) {
    const T = st.tasks.filter(t => !proj || t.project === proj), P = st.plans.filter(p => p.status === 'check' && (!proj || p.project === proj));
    const W = T.filter(t => t.status === 'check');
    const week = Date.now() - 7 * 86400000;
    /* answers Fox gave with a default (timer or autonomy 3): open tasks and tasks closed in the last 7 days */
    const decisions = T.filter(t => t.status !== 'done' || new Date(t.updated).getTime() > week)
      .flatMap(t => (t.questions || []).filter(q => ['defaulted', 'continued', 'corrected'].includes(q.state)).map(q => ({key: 'd:' + t.id + '#' + q.n, kind: 'dec', t, q})))
      .sort((a, b) => String(b.q.closed_at || '').localeCompare(String(a.q.closed_at || '')));
    const lanes = T.flatMap(t => t.lanes.filter(l => l.state === 'doing').map(l => ({...l, task: t})));
    return {
      T, P, W, decisions, plans: P, questions: W.filter(t => t.check === 'question'), results: W.filter(t => t.check !== 'question'),
      doing: T.filter(t => t.status === 'doing'), todo: T.filter(t => t.status === 'todo' && !(t.needs_open)),
      needs: T.filter(t => t.status !== 'done' && t.needs_open),
      done: T.filter(t => t.status === 'done').sort((a, b) => b.updated.localeCompare(a.updated)),
      lanes, running: st.tasks.reduce((n, t) => n + t.lanes.filter(l => l.state === 'doing').length, 0),
      bad: lanes.filter(l => l.live === 'blocked' || l.live === 'gone').length, waiting: P.length + W.filter(t => t.check === 'question').length + T.filter(t => t.status !== 'done' && t.needs_open).length,
    };
  }

  /* ── actions ── */
  async function act(action, id, text) {
    if (DEMO) { toast('Демо: дію не надіслано'); return false; }
    let ok = false;
    try {
      const r = await fetch('/api/action', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-Fox': '1'}, body: JSON.stringify({action, id, text})});
      const j = await r.json(); ok = !!j.ok;
      toast(j.ok ? j.message : 'Помилка: ' + j.error);
      if (j.ok) drafts.delete(id);
    } catch (e) { toast('Немає зв’язку з fox web'); }
    S.typing = false; load();
    return ok;
  }
  function draft(id, placeholder, onSubmit) {
    const ta = el('textarea', {placeholder, 'aria-label': placeholder});
    ta.value = drafts.get(id) || '';
    ta.addEventListener('input', () => drafts.set(id, ta.value));
    ta.addEventListener('focus', () => (S.typing = true));
    ta.addEventListener('blur', () => (S.typing = false));
    ta.addEventListener('keydown', e => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey) && ta.value.trim()) { e.preventDefault(); onSubmit(ta.value); } if (e.key === 'Escape') ta.blur(); });
    return ta;
  }

  /* ── loop ── */
  async function load() {
    if (S.typing) return;
    try {
      S.state = DEMO ? demoState() : await (await fetch('/api/state')).json();
      if (S.state.error) { toast(S.state.error); return; }
      S.render && S.render(S.state);
    } catch (e) { S.offline && S.offline(e); }
  }
  function start(render, offline) {
    S.render = render; S.offline = offline;
    if (DEMO) document.body.append(el('span', {class: 'demo-tag'}, 'демо-дані'));
    load(); setInterval(load, 5000);
  }

  /* ── demo data ── */
  function demoState() {
    const z = n => String(n).padStart(2, '0');
    const iso = m => { const d = new Date(Date.now() - m * 60000); return `${d.getFullYear()}-${z(d.getMonth() + 1)}-${z(d.getDate())}T${z(d.getHours())}:${z(d.getMinutes())}:00`; };
    const T = (id, title, project, role, step, status, extra = {}) => Object.assign({id, title, project, role, step, status, check: '', round: 0, repo: 'app', area: '', after: [], plan: '', fix_of: '', resolution: '', updated: iso(5), lanes: [], goal: 'Users see the result of this change on the live site.', done_when: '- The change works on a phone.\n- Existing tests pass.', notes: '', result: ''}, extra);
    const L = (lane, state, mode, m, live = 'running') => ({lane, state, mode, session: 'a1b2c3d4', since: state === 'doing' ? iso(m) : '', live: state === 'doing' ? live : ''});
    const done = [];
    for (let i = 0; i < 14; i++) {
      const p = i % 3 ? 'app' : 'sandbox';
      done.push(T((p === 'app' ? 'DEMO-' : 'DEMO-') + (40 - i), ['Fix the date picker on iOS', 'Cache station search results', 'Handle empty input', 'Research: rail APIs in Poland', 'Add station autocomplete', 'Speed up the price API', 'Sitemap for city pages'][i % 7], p, ['developer', 'developer', 'seo', 'researcher', 'designer'][i % 5], 'release', 'done', {resolution: i % 5 === 3 ? 'ok' : 'shipped', updated: iso(60 * (5 + i * 14))}));
    }
    return {
      paused: false, max_parallel: 8, time: new Date().toTimeString().slice(0, 8),
      last_tick: ['14:40:02 launch DEMO-12 developer', '14:40:02 launch DEMO-12 qa (tests)', '14:41:02 DEMO-4 reviewer started', '14:42:02 DEMO-9 release started'],
      projects: [{key: 'sandbox', about: 'Test project'}, {key: 'app', about: 'Travel routing'}],
      plans: [{id: 'DEMO-P3', title: 'Сторінка порівняння маршрутів', project: 'app', status: 'check', tasks: ['DEMO-14', 'DEMO-15', 'DEMO-16'],
        body: 'Goal: users compare train, bus and flight legs on one screen.\n\n1. DEMO-14 designer: page spec and prototype.\n2. DEMO-15 developer: build the page (after DEMO-14).\n3. DEMO-16 qa: E2E for the compare flow.\n\nRisk: the price API is slow for 3+ legs.'}],
      tasks: [
        T('DEMO-3', 'Show average leg time in the CLI', 'sandbox', 'developer', 'release', 'check', {check: 'result', resolution: 'shipped', updated: iso(12),
          lanes: [L('qa', 'done', 'cases'), L('developer', 'done', 'author'), L('reviewer', 'done', 'review'), L('release', 'done', 'release')],
          notes: `- ${iso(95)} fox: launched qa (cases)\n- ${iso(80)} fox: launched developer (author) and qa (tests)\n- ${iso(40)} fox: launched reviewer and qa (verify)\n- ${iso(20)} fox: launched release`,
          result: `### cases/qa · round 0 · ${iso(82)}\nTC-1 Average is printed for two legs.\nTC-2 No average for one leg.\n### author/developer · round 0 · ${iso(45)}\nAdded average_minutes(). [verified] unit tests pass.\n### verify/reviewer · round 0 · ${iso(25)}\nOK. No tamper with tests.\n### release/release · round 0 · ${iso(12)}\nShipped to main (a3f9c21). CHANGES.md updated.\n[verified] \`python -m routecalc 60 90\` prints \`Average: 75 min\`.`}),
        T('DEMO-11', 'Fix price rounding for multi-leg journeys', 'app', 'developer', 'author', 'check', {check: 'question', updated: iso(31),
          lanes: [L('developer', 'todo', 'author'), L('qa', 'done', 'tests')],
          questions: [{n: 1, lane: 'developer', at: iso(31), text: 'Round each leg or only the total?', default: 'Round each leg', undo: 'Change round_leg() in pricing.py; no data migration', cls: 'choice', mode: 'timeout', due: new Date(Date.now() + 9 * 60000).toISOString().slice(0, 19), state: 'open'}],
          notes: `Owner request: prices on the route card do not match the receipt.\n- ${iso(70)} fox: launched developer (author) and qa (tests)\n- ${iso(31)} QUESTION from developer: Round each leg or only the total?\nA: each leg (prices on the page match the receipt).\nB: only the total (the sum is exact).`}),
        T('DEMO-12', 'Show seat availability on the route card', 'app', 'developer', 'author', 'doing', {updated: iso(14), lanes: [L('developer', 'doing', 'author', 14), L('qa', 'doing', 'tests', 12, 'blocked')],
          questions: [{n: 1, lane: 'developer', at: iso(40), closed_at: iso(20), text: 'Keep the old seat icons or use the new set?', default: 'Use the new set', undo: 'Revert the icon import in RouteCard.tsx', cls: 'choice', mode: 'timeout', state: 'defaulted'}],
          notes: `- ${iso(14)} fox: launched developer (author) and qa (tests)\n- ${iso(6)} fox: qa waits for a permission prompt`}),
        T('DEMO-4', 'Add --json output', 'sandbox', 'developer', 'verify', 'doing', {updated: iso(3), round: 1, lanes: [L('developer', 'done', 'author'), L('reviewer', 'doing', 'review', 3), L('qa', 'doing', 'verify', 2)],
          notes: `- ${iso(50)} fox: launched developer (author)\n- ${iso(20)} reviewer: rework: the --json flag ignores --quiet\n- ${iso(3)} fox: launched reviewer and qa (verify), round 1`}),
        T('DEMO-9', 'Cache station search results', 'app', 'developer', 'release', 'doing', {updated: iso(1), lanes: [L('release', 'doing', 'release', 1)]}),
        T('DEMO-5', 'Read legs from a CSV file', 'sandbox', 'developer', 'cases', 'todo', {after: ['DEMO-4'], wait: {why: 'after', who: 'DEMO-4'}, updated: iso(40)}),
        T('DEMO-13', 'Meta tags and sitemap for city pages', 'app', 'seo', 'author', 'todo', {wait: {why: 'slots', who: ''}, updated: iso(55)}),
        T('DEMO-17', 'Compare page: loading skeleton', 'app', 'designer', 'author', 'todo', {after: ['DEMO-14'], plan: 'DEMO-P3', wait: {why: 'plan', who: 'DEMO-P3'}, updated: iso(58)}),
        ...done],
    };
  }

  return {DEMO, LANE_UA, STEP_UA, ROLE, S, el, fill, add, css, ICON, ago, clock, plural, toast, parseNotes, parseResults, openQuestion,
    laneStatus, laneIcon, initials, roleOf, counts, act, draft, load, start, get state() { return S.state; }};
})();
