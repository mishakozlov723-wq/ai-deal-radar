'use strict';
const BOT = 'ai_trial_radar_bot';
const KINDS = { credits: 'Кредиты', trial: 'Триал', tokens: 'Токены', promo: 'Промокод', free: 'Бесплатно' };
const tg = window.Telegram && window.Telegram.WebApp && window.Telegram.WebApp.initData ? window.Telegram.WebApp : null;
const fmtDate = new Intl.DateTimeFormat('ru-RU', { day: 'numeric', month: 'long' });
const fmtTime = new Intl.DateTimeFormat('ru-RU', { day: 'numeric', month: 'long', hour: '2-digit', minute: '2-digit' });
const $ = (id) => document.getElementById(id);
const state = { offers: [], model: 'all', kind: 'all', onlyFree: true, data: null };

function node(tag, text, className) {
  const el = document.createElement(tag);
  if (text !== undefined && text !== null) el.textContent = text;
  if (className) el.className = className;
  return el;
}

function applyTheme() {
  if (!tg || !tg.themeParams) return;
  const p = tg.themeParams, r = document.documentElement.style;
  const map = { bg_color: '--bg', secondary_bg_color: '--panel', text_color: '--ink', hint_color: '--soft',
    button_color: '--accent', button_text_color: '--accent-ink', section_separator_color: '--line' };
  for (const [k, v] of Object.entries(map)) if (p[k]) r.setProperty(v, p[k]);
  document.documentElement.classList.add('in-telegram');
}

function openLink(url) {
  if (tg && tg.openLink) tg.openLink(url); else window.open(url, '_blank', 'noopener,noreferrer');
}
function openTelegram(url) {
  if (tg && tg.openTelegramLink) tg.openTelegramLink(url); else window.open(url, '_blank', 'noopener,noreferrer');
}
function toast(text) {
  const t = $('toast'); t.textContent = text; t.hidden = false;
  clearTimeout(toast.timer); toast.timer = setTimeout(() => { t.hidden = true; }, 1800);
}
async function copy(text) {
  try { await navigator.clipboard.writeText(text); }
  catch {
    const a = node('textarea'); a.value = text; document.body.append(a); a.select();
    try { document.execCommand('copy'); } finally { a.remove(); }
  }
  if (tg && tg.HapticFeedback) tg.HapticFeedback.notificationOccurred('success');
  toast('Промокод скопирован');
}

function safe(o) {
  if (!o || !Object.hasOwn(KINDS, o.kind) || !o.product || !o.benefit || !/^[0-9a-f]{64}$/.test(o.id || '')) return false;
  try {
    const u = new URL(o.url);
    return u.protocol === 'https:' && u.hostname === o.domain && !u.username && !u.password && !u.port;
  } catch { return false; }
}

function plural(n, one, few, many) {
  const f = new Intl.PluralRules('ru').select(n);
  return `${n} ${f === 'one' ? one : f === 'few' ? few : many}`;
}

function chip(text, cls) { return node('span', text, 'chip ' + (cls || '')); }

function card(o) {
  const a = node('article', null, 'card');
  const head = node('div', null, 'card-head');
  head.append(node('span', o.product, 'product'), chip(KINDS[o.kind], 'kind'));
  const isNew = Date.now() / 1000 - (o.found || 0) < 48 * 3600;
  if (isNew) head.append(chip('Новое', 'new'));
  a.append(head, node('h3', o.benefit));

  const flags = node('div', null, 'flags');
  if (o.needs_payment) flags.append(chip('Нужна оплата', 'warn'));
  else if (o.no_card) flags.append(chip('Без карты', 'ok'));
  if (o.expires) flags.append(chip('До ' + fmtDate.format(o.expires * 1000), 'time'));
  if (o.stamp) flags.append(chip('Объявлено ' + fmtDate.format(o.stamp * 1000)));
  if (flags.children.length) a.append(flags);

  if (o.code) {
    const row = node('div', null, 'code-row');
    const code = node('code', o.code);
    const btn = node('button', 'Копировать', 'mini-btn'); btn.type = 'button';
    btn.addEventListener('click', () => copy(o.code));
    row.append(node('span', 'Промокод', 'hint'), code, btn); a.append(row);
  }
  if (o.conditions) a.append(node('p', o.conditions, 'conditions'));
  if (o.snippet) {
    const d = node('details', null, 'quote'); d.append(node('summary', 'Цитата со страницы'), node('p', o.snippet)); a.append(d);
  }
  const actions = node('div', null, 'actions');
  const go = node('button', `Открыть ${o.domain.replace(/^www\./, '')} ↗`, 'primary'); go.type = 'button';
  go.addEventListener('click', () => openLink(o.url));
  const bad = node('button', 'Не работает', 'ghost'); bad.type = 'button';
  bad.title = 'Убрать акцию: бот попросит подтвердить в чате';
  bad.addEventListener('click', () => openTelegram(`https://t.me/${BOT}?start=bad_${o.id.slice(0, 32)}`));
  actions.append(go, bad); a.append(actions);
  return a;
}

function status(text) { $('status').hidden = !text; $('status').textContent = text || ''; }

function render() {
  const now = Date.now() / 1000;
  const live = state.offers.filter(o => !o.expires || o.expires > now);
  const rows = live.filter(o => (state.model === 'all' || o.family === state.model)
    && (state.kind === 'all' || o.kind === state.kind) && (!state.onlyFree || !o.needs_payment));
  $('offers').replaceChildren(...rows.map(card));
  $('count').textContent = plural(rows.length, 'предложение', 'предложения', 'предложений')
    + (rows.length !== live.length ? ` из ${live.length}` : '');
  if (rows.length) return status('');
  if (!live.length) {
    const sites = Number(state.data && state.data.known_sites) || 0;
    return status(`Сейчас подходящих акций нет. Радар следит за ${plural(sites, 'сайтом', 'сайтами', 'сайтами')} и пришлёт находку в чат.`);
  }
  status('Под эти фильтры ничего нет. Попробуйте «Все» или снимите «Только без оплаты».');
}

async function load() {
  const btn = $('refresh'); btn.disabled = true; $('offers').setAttribute('aria-busy', 'true');
  try {
    const res = await fetch('./catalog.json?t=' + Date.now(), { cache: 'no-store' });
    if (!res.ok) throw new Error();
    const data = await res.json();
    if (![1, 2].includes(data.version) || !Array.isArray(data.offers)) throw new Error();
    state.data = data;
    state.offers = data.offers.filter(safe);
    render();
    $('updated').textContent = data.updated_at ? `Последняя проверка: ${fmtTime.format(data.updated_at * 1000)}` : '';
  } catch {
    status('Не удалось загрузить каталог. Проверьте интернет и нажмите ↻.');
    $('count').textContent = '';
  } finally {
    $('offers').setAttribute('aria-busy', 'false'); btn.disabled = false;
  }
}

function group(selector, key) {
  const buttons = document.querySelectorAll(selector);
  for (const b of buttons) b.addEventListener('click', () => {
    state[key] = b.dataset[key];
    for (const x of buttons) { x.classList.toggle('is-active', x === b); x.setAttribute('aria-pressed', String(x === b)); }
    if (tg && tg.HapticFeedback) tg.HapticFeedback.selectionChanged();
    render();
  });
}

if (tg) { tg.ready(); tg.expand(); applyTheme(); tg.onEvent('themeChanged', applyTheme); }
group('[data-model]', 'model');
group('[data-kind]', 'kind');
$('only-free').addEventListener('change', (e) => { state.onlyFree = e.target.checked; render(); });
$('refresh').addEventListener('click', load);
load();
