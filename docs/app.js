'use strict';
const BOT = 'ai_trial_radar_bot';
const KINDS = { credits: 'Кредиты', trial: 'Триалы', tokens: 'Токены', promo: 'Промокоды', free: 'Бесплатно' };
const KIND_ONE = { credits: 'Кредиты', trial: 'Триал', tokens: 'Токены', promo: 'Промокод', free: 'Бесплатно' };
const tg = window.Telegram && window.Telegram.WebApp && window.Telegram.WebApp.initData ? window.Telegram.WebApp : null;
const fmtDate = new Intl.DateTimeFormat('ru-RU', { day: 'numeric', month: 'long' });
const $ = (id) => document.getElementById(id);
// api: bot address, published by the radar in catalog.json (single source: cloud.py WORKER)
const state = { offers: [], hidden: new Set(), model: 'all', kind: 'all', paid: false, data: null, api: '' };
const short = (id) => String(id || '').slice(0, 16);

function node(tag, text, className) {
  const el = document.createElement(tag);
  if (text !== undefined && text !== null) el.textContent = text;
  if (className) el.className = className;
  return el;
}
function plural(n, one, few, many) {
  const f = new Intl.PluralRules('ru').select(n);
  return `${n} ${f === 'one' ? one : f === 'few' ? few : many}`;
}
function ago(ts) {
  if (!ts) return '';
  const m = Math.max(0, Math.round((Date.now() / 1000 - ts) / 60));
  if (m < 1) return 'только что';
  if (m < 60) return `${m} мин назад`;
  const h = Math.round(m / 60);
  return h < 24 ? `${h} ч назад` : fmtDate.format(ts * 1000);
}

function applyTheme() {
  if (!tg || !tg.themeParams) return;
  const p = tg.themeParams, r = document.documentElement.style;
  const map = { bg_color: '--bg', secondary_bg_color: '--panel', text_color: '--ink', hint_color: '--soft',
    button_color: '--accent', button_text_color: '--accent-ink', section_separator_color: '--line' };
  for (const [k, v] of Object.entries(map)) if (p[k]) r.setProperty(v, p[k]);
  document.documentElement.classList.add('in-telegram');
}
const haptic = (kind) => { try { tg && tg.HapticFeedback && (kind === 'select' ? tg.HapticFeedback.selectionChanged() : tg.HapticFeedback.notificationOccurred(kind)); } catch { /* old clients */ } };
const openLink = (url) => (tg && tg.openLink ? tg.openLink(url) : window.open(url, '_blank', 'noopener,noreferrer'));
const openTelegram = (url) => (tg && tg.openTelegramLink ? tg.openTelegramLink(url) : window.open(url, '_blank', 'noopener,noreferrer'));

function toast(text, action) {
  const t = $('toast');
  t.replaceChildren(node('span', text));
  if (action) {
    const b = node('button', action.label, 'toast-btn'); b.type = 'button';
    b.addEventListener('click', () => { t.hidden = true; action.run(); });
    t.append(b);
  }
  t.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { t.hidden = true; }, action ? 5000 : 1800);
}

async function api(path, body) {
  if (!tg) throw new Error('outside telegram');
  if (!state.api) throw new Error('no api address');
  const r = await fetch(state.api + path, { method: 'POST', headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ initData: tg.initData, ...body }) });
  if (!r.ok) throw new Error(String(r.status));
  return r.json();
}

async function copy(text) {
  try { await navigator.clipboard.writeText(text); }
  catch {
    const a = node('textarea'); a.value = text; document.body.append(a); a.select();
    try { document.execCommand('copy'); } finally { a.remove(); }
  }
  haptic('success');
  toast('Промокод скопирован');
}

async function hide(o, yes) {
  const id = short(o.id);
  yes ? state.hidden.add(id) : state.hidden.delete(id);
  render();
  if (yes) toast('Акция скрыта', { label: 'Вернуть', run: () => hide(o, false) });
  try {
    await api('/api/report', { id: o.id, hide: yes });
    haptic(yes ? 'warning' : 'success');
  } catch {
    if (!tg) return openTelegram(`https://t.me/${BOT}?start=bad_${o.id.slice(0, 32)}`);
    yes ? state.hidden.delete(id) : state.hidden.add(id);
    render();
    toast('Не получилось. Попробуйте ещё раз.');
  }
}

function safe(o) {
  if (!o || !Object.hasOwn(KINDS, o.kind) || !o.product || !o.benefit || !/^[0-9a-f]{64}$/.test(o.id || '')) return false;
  try {
    const u = new URL(o.url);
    return u.protocol === 'https:' && u.hostname === o.domain && !u.username && !u.password && !u.port;
  } catch { return false; }
}

function chip(text, cls) { return node('span', text, 'chip' + (cls ? ' ' + cls : '')); }

function card(o) {
  const a = node('article', null, 'card');
  const head = node('div', null, 'card-head');
  head.append(node('span', o.product, 'product'), chip(KIND_ONE[o.kind]));
  if (Date.now() / 1000 - (o.found || 0) < 72 * 3600) head.append(chip('Новое', 'new'));
  a.append(head, node('h3', o.benefit));

  const meta = [o.domain.replace(/^www\./, '')];
  if (o.needs_payment) meta.push('нужна оплата');
  else if (o.card_required) meta.push('нужна карта');
  else if (o.no_card) meta.push('без карты');
  if (o.expires) meta.push('до ' + fmtDate.format(o.expires * 1000));
  const m = node('p', null, 'meta');
  meta.forEach((x, i) => {
    if (i) m.append(node('span', ' · ', 'dot'));
    m.append(node('span', x, (x === 'нужна оплата' || x === 'нужна карта') ? 'warn' : x === 'без карты' ? 'ok' : ''));
  });
  a.append(m);

  if (o.ai_note) a.append(node('p', o.ai_note, 'note'));
  if (o.code) {
    const row = node('button', null, 'code'); row.type = 'button';
    row.append(node('span', 'Промокод', 'hint'), node('code', o.code), node('span', 'Копировать', 'hint right'));
    row.addEventListener('click', () => copy(o.code));
    a.append(row);
  }
  if (o.snippet) {
    const d = node('details', null, 'quote');
    d.append(node('summary', 'Цитата со страницы'), node('p', o.snippet));
    a.append(d);
  }
  const actions = node('div', null, 'actions');
  const go = node('button', 'Открыть ↗', 'primary'); go.type = 'button';
  go.addEventListener('click', () => openLink(o.url));
  const bad = node('button', 'Не работает', 'ghost'); bad.type = 'button';
  bad.addEventListener('click', () => hide(o, true));
  actions.append(go, bad);
  a.append(actions);
  return a;
}

function status(text) { $('status').hidden = !text; $('status').textContent = text || ''; }

function live() {
  const now = Date.now() / 1000;
  return state.offers.filter((o) => !state.hidden.has(short(o.id)) && (!o.expires || o.expires > now) && (state.paid || (!o.needs_payment && !o.card_required)));
}

function renderKinds(list) {
  const counts = {};
  for (const o of list) if (state.model === 'all' || o.family === state.model) counts[o.kind] = (counts[o.kind] || 0) + 1;
  if (state.kind !== 'all' && !counts[state.kind]) state.kind = 'all';
  const box = $('kinds');
  const make = (key, label, n) => {
    const b = node('button', null, 'tab' + (state.kind === key ? ' is-active' : '')); b.type = 'button';
    b.setAttribute('aria-pressed', String(state.kind === key));
    b.append(node('span', label));
    if (n !== undefined) b.append(node('span', String(n), 'n'));
    b.addEventListener('click', () => { state.kind = key; haptic('select'); render(); });
    return b;
  };
  const keys = Object.keys(KINDS).filter((k) => counts[k]);
  box.replaceChildren(...(keys.length > 1 ? [make('all', 'Все'), ...keys.map((k) => make(k, KINDS[k], counts[k]))] : []));
}

function render() {
  const all = live();
  renderKinds(all);
  const rows = all.filter((o) => (state.model === 'all' || o.family === state.model) && (state.kind === 'all' || o.kind === state.kind));
  $('offers').replaceChildren(...rows.map(card));
  $('count').textContent = rows.length ? plural(rows.length, 'предложение', 'предложения', 'предложений') : '';
  if (rows.length) return status('');
  if (!state.data) return;
  status(all.length ? 'Под этот фильтр ничего нет.' : 'Подходящих акций пока нет. Бот пришлёт, как только появятся.');
}

async function load() {
  const btn = $('refresh'); btn.disabled = true; btn.classList.add('spin');
  $('offers').setAttribute('aria-busy', 'true');
  try {
    const res = await fetch('./catalog.json?t=' + Date.now(), { cache: 'no-store' });
    if (!res.ok) throw new Error();
    const data = await res.json();
    if (![1, 2].includes(data.version) || !Array.isArray(data.offers)) throw new Error();
    if (typeof data.api === 'string' && /^https:\/\/[a-z0-9.-]+$/.test(data.api)) state.api = data.api;
    const remote = await api('/api/state').catch(() => null);
    state.data = data;
    state.offers = data.offers.filter(safe);
    if (remote && remote.ok) {
      state.hidden = new Set((remote.blocked || []).map(short));
      state.paid = !!(remote.prefs && remote.prefs.paid);
    }
    render();
    const sites = Number(data.known_sites) || 0;
    $('updated').textContent = [data.updated_at ? `Обновлено ${ago(data.updated_at)}` : '', sites ? `следит за ${plural(sites, 'сайтом', 'сайтами', 'сайтами')}` : ''].filter(Boolean).join(' · ');
  } catch {
    status('Не удалось загрузить каталог. Проверьте интернет и обновите.');
    $('count').textContent = '';
  } finally {
    $('offers').setAttribute('aria-busy', 'false'); btn.disabled = false; btn.classList.remove('spin');
  }
}

for (const b of document.querySelectorAll('[data-model]')) {
  b.addEventListener('click', () => {
    state.model = b.dataset.model;
    for (const x of document.querySelectorAll('[data-model]')) { x.classList.toggle('is-active', x === b); x.setAttribute('aria-pressed', String(x === b)); }
    haptic('select');
    render();
  });
}
if (tg) { tg.ready(); tg.expand(); applyTheme(); tg.onEvent('themeChanged', applyTheme); }
$('refresh').addEventListener('click', load);
load();
