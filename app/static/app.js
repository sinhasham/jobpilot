'use strict';
// Identity is a server-issued HttpOnly cookie: this script never sees or sends a user id.
// All dynamic text goes in with textContent (never innerHTML), so model or job text cannot inject markup.

const SVG_NS = 'http://www.w3.org/2000/svg';
const ICONS = {
  compass: 'M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18z|M15.5 8.5l-2 5-5 2 2-5z',
  bookmark: 'M6.5 4h11v16.5L12 16.5l-5.5 4z',
  check: 'M5 12.5l4.5 4.5L19 7.5',
  close: 'M6 6l12 12|M18 6L6 18',
  send: 'M12 19V5|M5 12l7-7 7 7',
  building: 'M4 21V5l8-2v18|M12 9h8v12|M3 21h18|M8 8h1|M8 12h1|M8 16h1|M16 13h1|M16 17h1',
  pin: 'M12 21s-6-5.5-6-10a6 6 0 0 1 12 0c0 4.5-6 10-6 10z|M12 12a1.7 1.7 0 1 0 0-3.4 1.7 1.7 0 0 0 0 3.4z',
  briefcase: 'M4 8h16v11H4z|M9 8V6a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2|M4 13h16',
  bars: 'M5 19v-4|M10 19v-8|M15 19V8|M20 19V4',
  external: 'M14 4h6v6|M20 4l-9 9|M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5',
};

const STARTERS = [
  'Entry level Python backend developer jobs',
  'mujhe cloud devops ki job chahiye jisme kubernetes ho',
  'Data engineer roles that use SQL and Spark',
];
const STATUSES = ['Reading your request', 'Searching the jobs index', 'Choosing the best matches'];

const $ = (id) => document.getElementById(id);
const log = $('log'), intro = $('intro'), form = $('form'), input = $('input'), sendBtn = $('send');
const savedBtn = $('savedBtn'), savedCount = $('savedCount'), savedList = $('savedList'), savedEmpty = $('savedEmpty');
const drawer = $('drawer'), scrim = $('scrim'), closeBtn = $('closeDrawer');

const savedIds = new Set();
let busy = false;

// ---------- helpers ----------
function icon(name) {
  const svg = document.createElementNS(SVG_NS, 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('aria-hidden', 'true');
  (ICONS[name] || '').split('|').forEach((d) => {
    const p = document.createElementNS(SVG_NS, 'path');
    p.setAttribute('d', d);
    svg.appendChild(p);
  });
  return svg;
}
function fillIcons(root) {
  root.querySelectorAll('[data-icon]').forEach((n) => { if (!n.querySelector('svg')) n.prepend(icon(n.dataset.icon)); });
}
function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined && text !== null) e.textContent = text;
  return e;
}
function withIcon(tag, cls, name, text) {
  const e = el(tag, cls);
  e.appendChild(icon(name));
  e.appendChild(el('span', '', text));
  return e;
}
async function api(path, opts) {
  const r = await fetch(path, opts);
  let data = {};
  try { data = await r.json(); } catch (e) { /* non-JSON error body */ }
  return { ok: r.ok, status: r.status, data };
}
function safeUrl(u) {
  try {
    const x = new URL(u);
    return (x.protocol === 'https:' || x.protocol === 'http:') ? x : null;
  } catch (e) { return null; }
}
const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
function scrollToEnd() {
  window.scrollTo({ top: document.documentElement.scrollHeight, behavior: reduceMotion ? 'auto' : 'smooth' });
}

// ---------- conversation ----------
function addQuery(text) {
  const turn = el('section', 'turn');
  turn.appendChild(el('h2', 'query', text));
  log.appendChild(turn);
  return turn;
}
function addAnswer(turn, text) {
  turn.appendChild(el('p', 'answer', text));
}
function addTyping(turn) {
  const wrap = el('div', 'typing');
  const dots = el('span', 'dots');
  for (let i = 0; i < 3; i++) dots.appendChild(el('span'));
  const label = el('span', '', STATUSES[0]);
  wrap.append(dots, label);
  turn.appendChild(wrap);
  let i = 0;
  const timer = setInterval(() => { i = Math.min(i + 1, STATUSES.length - 1); label.textContent = STATUSES[i]; }, 2800);
  return { stop() { clearInterval(timer); wrap.remove(); } };
}
function addError(turn, message, onRetry) {
  const box = el('div', 'notice');
  box.setAttribute('role', 'alert');
  box.appendChild(el('p', '', message));
  const retry = el('button', 'link-btn', 'Try again');
  retry.type = 'button';
  retry.addEventListener('click', () => { box.remove(); onRetry(); });
  box.appendChild(retry);
  turn.appendChild(box);
}
function errorMessage(r) {
  const detail = typeof r.data.detail === 'string' ? r.data.detail : '';
  if (r.status === 429) return detail || 'Too many requests. Wait a minute, then try again.';
  if (r.status === 413 || r.status === 422) return 'That message is empty or too long. Shorten it and send again.';
  if (r.status === 403) return 'The browser blocked this request. Reload the page and try again.';
  return detail || 'The assistant could not answer. Try again in a moment.';
}

// ---------- listings ----------
function setSaved(btn, saved) {
  btn.replaceChildren(icon(saved ? 'check' : 'bookmark'), el('span', '', saved ? 'Saved' : 'Save'));
  btn.dataset.saved = saved ? 'true' : 'false';
  btn.disabled = saved;
}
function listing(j) {
  const li = el('li', 'listing');
  li.appendChild(el('h3', 'l-title', j.title));

  const facts = el('ul', 'l-facts');
  [['building', j.company], ['pin', j.location], ['briefcase', j.job_type], ['bars', j.experience_level]]
    .filter(([, v]) => v)
    .forEach(([name, v]) => { const f = withIcon('li', 'fact', name, v); facts.appendChild(f); });
  if (facts.children.length) li.appendChild(facts);

  if (j.reason) {
    const why = el('p', 'l-why');
    why.appendChild(el('span', 'mark', j.reason));
    li.appendChild(why);
  }
  if (j.skills && j.skills.length) {
    const skills = el('ul', 'l-skills');
    j.skills.slice(0, 6).forEach((s) => skills.appendChild(el('li', '', s)));
    li.appendChild(skills);
  }

  const actions = el('div', 'l-actions');
  const save = el('button', 'link-btn');
  save.type = 'button';
  save.dataset.job = String(j.id);
  setSaved(save, savedIds.has(j.id));
  save.addEventListener('click', async () => {
    save.disabled = true;
    const r = await api('/saved', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ job_id: j.id }) });
    if (r.ok) { savedIds.add(j.id); loadSaved(); } else { save.disabled = false; save.lastChild.textContent = 'Could not save'; }
    if (r.ok) document.querySelectorAll('[data-job="' + j.id + '"]').forEach((b) => setSaved(b, true));
  });
  actions.appendChild(save);

  const url = j.url ? safeUrl(j.url) : null;
  if (url) {
    const a = withIcon('a', 'link-btn', 'external', 'View posting on ' + url.hostname);
    a.href = url.href; a.target = '_blank'; a.rel = 'noopener noreferrer nofollow';
    actions.appendChild(a);
  }
  li.appendChild(actions);
  return li;
}
function renderListings(turn, jobs) {
  const ol = el('ol', 'listings');
  jobs.forEach((j) => ol.appendChild(listing(j)));
  turn.appendChild(ol);
}

// ---------- saved drawer ----------
function renderSaved(items) {
  savedCount.textContent = String(items.length);
  savedList.replaceChildren();
  items.forEach((j) => {
    const li = el('li');
    li.appendChild(el('p', 's-title', j.title));
    const meta = [j.company, j.location].filter(Boolean).join(', ');
    if (meta) li.appendChild(el('p', 's-meta', meta));
    const url = j.url ? safeUrl(j.url) : null;
    if (url) {
      const a = withIcon('a', 'link-btn', 'external', 'View posting');
      a.href = url.href; a.target = '_blank'; a.rel = 'noopener noreferrer nofollow';
      li.appendChild(a);
    }
    savedList.appendChild(li);
  });
  savedEmpty.hidden = items.length > 0;
}
async function loadSaved() {
  const r = await api('/saved');
  if (!r.ok) return;
  savedIds.clear();
  r.data.saved.forEach((j) => savedIds.add(j.id));
  renderSaved(r.data.saved);
}
function openDrawer() {
  drawer.classList.add('open');
  drawer.setAttribute('aria-hidden', 'false');
  scrim.hidden = false;
  savedBtn.setAttribute('aria-expanded', 'true');
  closeBtn.focus();
}
function closeDrawer() {
  drawer.classList.remove('open');
  drawer.setAttribute('aria-hidden', 'true');
  scrim.hidden = true;
  savedBtn.setAttribute('aria-expanded', 'false');
  savedBtn.focus();
}

// ---------- sending ----------
function updateSend() { sendBtn.disabled = busy || !input.value.trim(); }
function autosize() {
  input.style.height = 'auto';
  input.style.height = Math.min(input.scrollHeight, 140) + 'px';
}
async function ask(text, existingTurn) {
  if (busy) return;
  intro.hidden = true;
  const turn = existingTurn || addQuery(text);
  busy = true; updateSend();
  scrollToEnd();
  const typing = addTyping(turn);
  try {
    const r = await api('/chat', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ message: text }) });
    typing.stop();
    if (!r.ok) {
      addError(turn, errorMessage(r), () => ask(text, turn));
    } else {
      addAnswer(turn, r.data.reply);
      if (r.data.recommendations && r.data.recommendations.length) renderListings(turn, r.data.recommendations);
    }
  } catch (e) {
    typing.stop();
    addError(turn, 'Cannot reach the server. Check your connection and try again.', () => ask(text, turn));
  } finally {
    busy = false; updateSend();
    scrollToEnd();
  }
}

form.addEventListener('submit', (e) => {
  e.preventDefault();
  const text = input.value.trim();
  if (!text || busy) return;
  input.value = ''; autosize(); updateSend();
  ask(text);
});
input.addEventListener('input', () => { autosize(); updateSend(); });
input.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); form.requestSubmit(); }
});
savedBtn.addEventListener('click', openDrawer);
closeBtn.addEventListener('click', closeDrawer);
scrim.addEventListener('click', closeDrawer);
document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && drawer.classList.contains('open')) closeDrawer(); });

// ---------- startup ----------
fillIcons(document);
STARTERS.forEach((t) => {
  const li = el('li');
  const b = el('button', 'starter', t);
  b.type = 'button';
  b.addEventListener('click', () => ask(t));
  li.appendChild(b);
  $('starters').appendChild(li);
});

(async () => {
  const [h] = await Promise.all([api('/history'), loadSaved()]);
  if (h.ok && h.data.messages && h.data.messages.length) {
    intro.hidden = true;
    let turn = null;
    h.data.messages.forEach((m) => {
      if (m.role === 'user') turn = addQuery(m.content);
      else if (turn) addAnswer(turn, m.content);
    });
    window.scrollTo(0, document.documentElement.scrollHeight);
  }
})();
