// AI Deal Radar — Telegram bot + mini app API on Cloudflare Workers.
// Bindings: KV (namespace), TELEGRAM_BOT_TOKEN (secret), OWNER_ID, CATALOG_URL, APP_URL,
// SEED_URL (blocked.json in git), and for the Cron Trigger: GH_DISPATCH_TOKEN (secret), GH_REPO.

const PAGE = 5;
const ORIGIN = 'https://mishakozlov723-wq.github.io';
const MONTHS = ['января', 'февраля', 'марта', 'апреля', 'мая', 'июня', 'июля', 'августа', 'сентября', 'октября', 'ноября', 'декабря'];
const KIND = { credits: 'Кредиты', trial: 'Триал', tokens: 'Токены', promo: 'Промокод', free: 'Бесплатно' };
const DEFAULT_PREFS = { notify: true, paid: false };
const MAX_ADDED = 100;
// /api/fetch: sources that often block GitHub's runners; the radar retries them from here.
export const FETCH_HOSTS = new Set(['html.duckduckgo.com', 'www.bing.com', 'www.mojeek.com', 'www.reddit.com', 'old.reddit.com',
  'linux.do', 'www.v2ex.com', 't.me', 'theresanaiforthat.com', 'www.futurepedia.io']);
const BROWSER_UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36';

// ------------------------------------------------------------------ utils

const enc = new TextEncoder();
const hex = (buf) => [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, '0')).join('');
export async function sha256(text) { return hex(await crypto.subtle.digest('SHA-256', enc.encode(text))); }
export const webhookSecret = async (token) => (await sha256('webhook:' + token)).slice(0, 48);
export const syncSecret = (token) => sha256('sync:' + token);

function same(a, b) {
  if (typeof a !== 'string' || typeof b !== 'string' || a.length !== b.length) return false;
  let d = 0;
  for (let i = 0; i < a.length; i++) d |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return d === 0;
}

export const esc = (s) => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
const attr = (s) => esc(s).replace(/"/g, '&quot;');
const host = (o) => String(o.domain || '').replace(/^www\./, '');

export function plural(n, one, few, many) {
  const m10 = n % 10, m100 = n % 100;
  const w = m10 === 1 && m100 !== 11 ? one : m10 >= 2 && m10 <= 4 && (m100 < 12 || m100 > 14) ? few : many;
  return `${n} ${w}`;
}
export function ago(ts, now) {
  if (!ts) return 'ещё не было';
  const m = Math.max(0, Math.round((now - ts) / 60));
  if (m < 1) return 'только что';
  if (m < 60) return `${m} мин назад`;
  const h = Math.round(m / 60);
  if (h < 24) return `${h} ч назад`;
  return day(ts);
}
export function day(ts) {
  const d = new Date(ts * 1000);
  return `${d.getUTCDate()} ${MONTHS[d.getUTCMonth()]}`;
}
const json = (data, status = 200, extra = {}) =>
  new Response(JSON.stringify(data), { status, headers: { 'content-type': 'application/json; charset=utf-8', ...extra } });
const cors = {
  'access-control-allow-origin': ORIGIN, 'access-control-allow-methods': 'POST, OPTIONS',
  'access-control-allow-headers': 'content-type', 'access-control-max-age': '86400', vary: 'origin',
};

// ------------------------------------------------------------------ storage

const short = (id) => String(id || '').slice(0, 16);

export async function getState(env) {
  const [blocked, prefs] = await Promise.all([env.KV.get('blocked', 'json'), env.KV.get('prefs', 'json')]);
  return { blocked: blocked || null, prefs: { ...DEFAULT_PREFS, ...(prefs || {}) } };
}
async function setBlocked(env, list) {
  const uniq = [...new Set(list.map(short))].filter((x) => /^[0-9a-f]{16}$/.test(x)).sort();
  await env.KV.put('blocked', JSON.stringify(uniq));
  return uniq;
}
// KV is empty before the first sync and can briefly look empty on another edge right after a
// write. Starting from [] then silently drops every hidden offer, so start from the copy the
// radar keeps in git instead.
export async function seedList(env) {
  if (!env.SEED_URL) return [];
  try {
    const r = await fetch(env.SEED_URL, { cf: { cacheTtl: 60 } });
    const list = r.ok ? await r.json() : [];
    return Array.isArray(list) ? list.filter((x) => typeof x === 'string') : [];
  } catch {
    return [];
  }
}
async function block(env, id, hide) {
  const { blocked } = await getState(env);
  const set = new Set((blocked ?? await seedList(env)).map(short));
  hide ? set.add(short(id)) : set.delete(short(id));
  return setBlocked(env, [...set]);
}
// /add: "https://www.Example.com/pricing" -> "example.com"; null for anything that is not a host.
export function siteFrom(input) {
  const s = String(input || '').trim().toLowerCase().replace(/^[a-z][a-z0-9+.-]*:\/\//, '')
    .split(/[/?#]/)[0].replace(/:\d+$/, '').replace(/^www\./, '');
  const label = '[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?';
  return s.length <= 80 && new RegExp(`^${label}(?:\\.${label})*\\.[a-z]{2,18}$`).test(s) ? s : null;
}
async function addSite(env, host, now) {
  const list = (await env.KV.get('added', 'json')) || [];
  const next = [{ host, at: now }, ...list.filter((x) => x && x.host !== host)].slice(0, MAX_ADDED);
  await env.KV.put('added', JSON.stringify(next));
  return next;
}
async function setPrefs(env, patch) {
  const { prefs } = await getState(env);
  const next = { ...prefs, ...patch };
  await env.KV.put('prefs', JSON.stringify(next));
  return next;
}

export async function loadCatalog(env) {
  try {
    const bucket = Math.floor(Date.now() / 60000); // at most one minute stale
    const r = await fetch(`${env.CATALOG_URL}?t=${bucket}`, { cf: { cacheTtl: 60 } });
    if (!r.ok) throw new Error(String(r.status));
    const data = await r.json();
    return { updated_at: data.updated_at || 0, offers: Array.isArray(data.offers) ? data.offers : [], known: data.known_sites || 0 };
  } catch {
    return { updated_at: 0, offers: [], known: 0, failed: true };
  }
}

export function visible(cat, state, now) {
  const hidden = new Set((state.blocked || []).map(short));
  return cat.offers.filter((o) => /^[0-9a-f]{64}$/.test(o.id || '') && !hidden.has(short(o.id))
    && (!o.expires || o.expires > now) && (state.prefs.paid || (!o.needs_payment && !o.card_required)));
}
export const isNew = (o, now) => now - (o.found || 0) < 72 * 3600;

// ------------------------------------------------------------------ screens

const btn = (text, data) => ({ text, callback_data: data });
const kb = (rows) => ({ inline_keyboard: rows.filter((r) => r.length) });

function facts(o) {
  const f = [esc(host(o))];
  if (o.needs_payment) f.push('нужна оплата');
  else if (o.card_required) f.push('нужна карта');
  else if (o.no_card) f.push('без карты');
  if (o.expires) f.push('до ' + day(o.expires));
  return f.join(' · ');
}

export function home(cat, state, now, env) {
  const list = visible(cat, state, now);
  const fresh = list.filter((o) => isNew(o, now)).length;
  const lines = ['<b>Радар акций</b>', 'Claude Opus 5.5+ · GPT Astra 6.2+', ''];
  if (cat.failed) lines.push('Каталог сейчас недоступен. Попробуйте через минуту.');
  else if (!list.length) lines.push('Подходящих акций пока нет. Пришлю, как только появятся.');
  else lines.push(plural(list.length, 'предложение', 'предложения', 'предложений') + (fresh ? ` · новых: ${fresh}` : ''));
  lines.push(`Проверка: ${ago(cat.updated_at, now)}`);
  return {
    text: lines.join('\n'),
    keyboard: kb([
      [{ text: 'Открыть каталог', web_app: { url: env.APP_URL } }],
      list.length ? [btn('Лучшие', 'l:b:0'), btn(fresh ? `Новые · ${fresh}` : 'Новые', 'l:n:0')] : [],
      [btn('Настройки', 's')],
    ]),
  };
}

export function listing(cat, state, now, type, page) {
  let list = visible(cat, state, now);
  if (type === 'n') list = list.filter((o) => isNew(o, now)).sort((a, b) => (b.found || 0) - (a.found || 0));
  const title = type === 'n' ? 'Новые' : 'Лучшие';
  if (!list.length) {
    return { text: `<b>${title}</b>\n\n${type === 'n' ? 'За последние три дня нового нет.' : 'Пока пусто.'}`, keyboard: kb([[btn('← Меню', 'h')]]) };
  }
  const pages = Math.ceil(list.length / PAGE);
  page = Math.min(Math.max(0, page | 0), pages - 1);
  const chunk = list.slice(page * PAGE, page * PAGE + PAGE);
  const from = page * PAGE + 1;
  const rows = chunk.map((o, i) => `${from + i}. <b>${esc(o.product)}</b> — ${esc(o.benefit)}\n${facts(o)}`);
  const head = `<b>${title}</b>` + (pages > 1 ? ` · ${from}–${from + chunk.length - 1} из ${list.length}` : '');
  const back = type + page;
  const nav = [];
  if (pages > 1) {
    nav.push(page > 0 ? btn('‹', `l:${type}:${page - 1}`) : btn('·', 'noop'));
    nav.push(btn(`${page + 1} / ${pages}`, 'noop'));
    nav.push(page < pages - 1 ? btn('›', `l:${type}:${page + 1}`) : btn('·', 'noop'));
  }
  return {
    text: head + '\n\n' + rows.join('\n\n'),
    keyboard: kb([chunk.map((o, i) => btn(String(from + i), `d:${short(o.id)}:${back}`)), nav, [btn('← Меню', 'h')]]),
  };
}

export function detail(cat, state, now, id, back, note) {
  const o = cat.offers.find((x) => short(x.id) === short(id));
  const backBtn = btn('← Назад', back === 'h' ? 'h' : `l:${back[0]}:${back.slice(1) || 0}`);
  if (!o) return { text: 'Эта акция уже пропала из каталога.', keyboard: kb([[backBtn]]) };
  const hidden = new Set((state.blocked || []).map(short)).has(short(o.id));
  const lines = [`<b>${esc(o.product)}</b>`, esc(o.benefit), '', facts(o)];
  if (o.code) lines.push(`Промокод: <code>${esc(o.code)}</code>`);
  const quote = o.ai_note || o.snippet;
  if (quote) lines.push('', `<i>${esc(String(quote).slice(0, 280))}</i>`);
  if (note) lines.push('', note);
  else if (hidden) lines.push('', 'Скрыто из каталога.');
  return {
    text: lines.join('\n'),
    keyboard: kb([
      [{ text: `Открыть ${host(o)} ↗`, url: o.url }],
      [hidden ? btn('Вернуть', `u:${short(o.id)}:${back}`) : btn('Не работает', `x:${short(o.id)}:${back}`), backBtn],
    ]),
  };
}

export function settings(state) {
  const n = (state.blocked || []).length;
  return {
    text: '<b>Настройки</b>\n\nУведомления приходят без звука, только о новых бесплатных акциях.',
    keyboard: kb([
      [btn(`Уведомления: ${state.prefs.notify ? 'вкл' : 'выкл'}`, 't:notify')],
      [btn(`С оплатой / картой: ${state.prefs.paid ? 'показывать' : 'скрывать'}`, 't:paid')],
      n ? [btn(`Скрытые: ${n} · вернуть`, 'r')] : [],
      [btn('← Меню', 'h')],
    ]),
  };
}

// ------------------------------------------------------------------ telegram

async function tg(env, method, body) {
  const r = await fetch(`https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/${method}`, {
    method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body),
  });
  return r.json().catch(() => ({ ok: false }));
}
const send = (env, chat, screen) => tg(env, 'sendMessage', {
  chat_id: chat, text: screen.text, parse_mode: 'HTML', reply_markup: screen.keyboard, link_preview_options: { is_disabled: true },
});
const edit = (env, msg, screen) => tg(env, 'editMessageText', {
  chat_id: msg.chat.id, message_id: msg.message_id, text: screen.text, parse_mode: 'HTML',
  reply_markup: screen.keyboard, link_preview_options: { is_disabled: true },
});

export async function onMessage(env, m, now) {
  const chat = m.chat || {};
  if (chat.type !== 'private') return;
  if (String(m.from?.id) !== String(env.OWNER_ID)) {
    return tg(env, 'sendMessage', { chat_id: chat.id, text: 'Это личный бот.' });
  }
  const text = (m.text || '').trim();
  const cmd = text.split(/\s+/)[0].split('@')[0].toLowerCase();
  const [cat, state] = await Promise.all([loadCatalog(env), getState(env)]);
  const bad = text.match(/^\/start\s+bad_([0-9a-f]{16,64})$/);
  if (bad) {
    state.blocked = await block(env, bad[1], true);
    return send(env, chat.id, detail(cat, state, now, bad[1], 'h', 'Скрыто из каталога и уведомлений.'));
  }
  if (cmd === '/add') {
    const arg = text.split(/\s+/)[1];
    const menu = kb([[btn('← Меню', 'h')]]);
    if (!arg) return send(env, chat.id, { text: 'Пришлите адрес сайта: <code>/add example.com</code>\nРадар проверит его в ближайший запуск и поищет похожие сервисы.', keyboard: menu });
    const host = siteFrom(arg);
    if (!host) return send(env, chat.id, { text: 'Не похоже на адрес сайта. Пример: <code>/add example.com</code>', keyboard: menu });
    await addSite(env, host, now);
    return send(env, chat.id, {
      text: `Добавил <b>${esc(host)}</b>.\nПроверю в ближайший запуск радара (до 30 минут) и поищу похожие сервисы. Если там есть бесплатный доступ к Opus 5.5+ или Astra 6.2+, пришлю.`,
      keyboard: menu,
    });
  }
  if (cmd === '/list') return send(env, chat.id, listing(cat, state, now, 'b', 0));
  if (cmd === '/new') return send(env, chat.id, listing(cat, state, now, 'n', 0));
  if (cmd === '/settings') return send(env, chat.id, settings(state));
  return send(env, chat.id, home(cat, state, now, env));
}

export async function onCallback(env, q, now) {
  const data = q.data || '';
  if (String(q.from?.id) !== String(env.OWNER_ID)) {
    return tg(env, 'answerCallbackQuery', { callback_query_id: q.id, text: 'Это личный бот.', show_alert: true });
  }
  if (data === 'noop' || !q.message) return tg(env, 'answerCallbackQuery', { callback_query_id: q.id });
  const [cat, state] = await Promise.all([loadCatalog(env), getState(env)]);
  let screen, toast;
  const [k, a, b] = data.split(':');
  if (k === 'h') screen = home(cat, state, now, env);
  else if (k === 'l') screen = listing(cat, state, now, a === 'n' ? 'n' : 'b', Number(b) || 0);
  else if (k === 'd') screen = detail(cat, state, now, a, b || 'h');
  else if (k === 'x' || k === 'u') {
    state.blocked = await block(env, a, k === 'x');
    toast = k === 'x' ? 'Скрыто' : 'Возвращено';
    screen = detail(cat, state, now, a, b || 'h');
  } else if (k === 's') screen = settings(state);
  else if (k === 't' && (a === 'notify' || a === 'paid')) {
    state.prefs = await setPrefs(env, { [a]: !state.prefs[a] });
    screen = settings(state);
  } else if (k === 'r') {
    screen = { text: `Вернуть все скрытые акции (${(state.blocked || []).length})?`, keyboard: kb([[btn('Вернуть', 'R'), btn('Отмена', 's')]]) };
  } else if (k === 'R') {
    state.blocked = await setBlocked(env, []);
    toast = 'Все акции возвращены';
    screen = settings(state);
  } else screen = home(cat, state, now, env);
  await Promise.all([
    tg(env, 'answerCallbackQuery', { callback_query_id: q.id, ...(toast ? { text: toast } : {}) }),
    edit(env, q.message, screen),
  ]);
}

// ------------------------------------------------------------------ mini app auth

export async function initDataUser(initData, token, now) {
  const p = new URLSearchParams(initData || '');
  const hash = p.get('hash');
  if (!hash) return null;
  p.delete('hash');
  const check = [...p.entries()].sort(([x], [y]) => (x < y ? -1 : x > y ? 1 : 0)).map(([k, v]) => `${k}=${v}`).join('\n');
  const k1 = await crypto.subtle.importKey('raw', enc.encode('WebAppData'), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  const secret = await crypto.subtle.sign('HMAC', k1, enc.encode(token));
  const k2 = await crypto.subtle.importKey('raw', secret, { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  if (!same(hex(await crypto.subtle.sign('HMAC', k2, enc.encode(check))), hash)) return null;
  if (now - Number(p.get('auth_date') || 0) > 7 * 86400) return null;
  try { return JSON.parse(p.get('user') || 'null'); } catch { return null; }
}

// ------------------------------------------------------------------ cron: start the radar

// GitHub skips many scheduled runs, so the Cron Trigger starts the radar workflow itself.
export async function dispatchRadar(env, now) {
  if (!env.GH_DISPATCH_TOKEN || !env.GH_REPO) return { ok: false, skipped: true };
  let status = 0;
  try {
    const r = await fetch(`https://api.github.com/repos/${env.GH_REPO}/actions/workflows/radar.yml/dispatches`, {
      method: 'POST',
      headers: {
        authorization: `Bearer ${env.GH_DISPATCH_TOKEN}`, accept: 'application/vnd.github+json',
        'x-github-api-version': '2022-11-28', 'user-agent': 'ai-deal-radar-worker', 'content-type': 'application/json',
      },
      body: JSON.stringify({ ref: 'main' }),
    });
    status = r.status;
    if (status !== 204 && status !== 200) console.log('radar dispatch failed', status, (await r.text()).slice(0, 300));
  } catch (e) {
    console.log('radar dispatch error', e && e.message);
  }
  const result = { ok: status === 204 || status === 200, status, at: now };
  await env.KV.put('dispatch', JSON.stringify(result));
  return result;
}

// ------------------------------------------------------------------ router

export default {
  async fetch(req, env) {
    const url = new URL(req.url);
    const now = Math.floor(Date.now() / 1000);
    if (url.pathname === '/health') {
      const last = await env.KV.get('dispatch', 'json').catch(() => null);
      return json({ ok: true, cron: Boolean(env.GH_DISPATCH_TOKEN && env.GH_REPO), dispatch: last || null });
    }

    if (url.pathname === '/tg' && req.method === 'POST') {
      if (!same(req.headers.get('x-telegram-bot-api-secret-token') || '', await webhookSecret(env.TELEGRAM_BOT_TOKEN))) {
        return new Response('forbidden', { status: 401 });
      }
      const update = await req.json().catch(() => ({}));
      try {
        if (update.message) await onMessage(env, update.message, now);
        else if (update.callback_query) await onCallback(env, update.callback_query, now);
      } catch (e) {
        console.log('update failed', e && e.stack);
      }
      return json({ ok: true });
    }

    if (url.pathname === '/api/sync' && req.method === 'POST') {
      const auth = (req.headers.get('authorization') || '').replace(/^Bearer\s+/i, '');
      if (!same(auth, await syncSecret(env.TELEGRAM_BOT_TOKEN))) return json({ ok: false }, 401);
      const body = await req.json().catch(() => ({}));
      const state = await getState(env);
      if (state.blocked === null) state.blocked = await setBlocked(env, Array.isArray(body.seed) ? body.seed : []);
      const addedRows = (await env.KV.get('added', 'json')) || [];
      const added = addedRows.map((x) => x && x.host).filter(Boolean);
      const added_at = Object.fromEntries(addedRows.filter((x) => x && x.host && x.at).map((x) => [x.host, x.at]));
      return json({ ok: true, blocked: state.blocked, prefs: state.prefs, added, added_at });
    }

    if (url.pathname === '/api/fetch' && req.method === 'POST') {
      const auth = (req.headers.get('authorization') || '').replace(/^Bearer\s+/i, '');
      if (!same(auth, await syncSecret(env.TELEGRAM_BOT_TOKEN))) return json({ ok: false }, 401);
      const body = await req.json().catch(() => ({}));
      let target;
      try { target = new URL(body.url); } catch { return json({ ok: false, error: 'url' }, 400); }
      if (target.protocol !== 'https:' || target.port || target.username || target.password || !FETCH_HOSTS.has(target.hostname)) {
        return json({ ok: false, error: 'host' }, 403);
      }
      try {
        const r = await fetch(target.toString(), { headers: { 'user-agent': BROWSER_UA, accept: 'text/html,application/json;q=0.9,*/*;q=0.8', 'accept-language': 'en;q=1, ru;q=0.8, zh;q=0.6' } });
        return json({ ok: true, status: r.status, body: (await r.text()).slice(0, 3_000_000) });
      } catch {
        return json({ ok: false, error: 'fetch' }, 502);
      }
    }

    if (url.pathname.startsWith('/api/')) {
      if (req.method === 'OPTIONS') return new Response(null, { status: 204, headers: cors });
      if (req.method !== 'POST') return json({ ok: false }, 405, cors);
      const body = await req.json().catch(() => ({}));
      const user = await initDataUser(body.initData, env.TELEGRAM_BOT_TOKEN, now);
      if (!user || String(user.id) !== String(env.OWNER_ID)) return json({ ok: false, error: 'auth' }, 403, cors);
      if (url.pathname === '/api/state') {
        const s = await getState(env);
        const blocked = s.blocked ?? await seedList(env);
        return json({ ok: true, blocked, prefs: s.prefs }, 200, cors);
      }
      if (url.pathname === '/api/report' && /^[0-9a-f]{16,64}$/.test(body.id || '')) {
        const blocked = await block(env, body.id, body.hide !== false);
        return json({ ok: true, blocked }, 200, cors);
      }
      return json({ ok: false }, 404, cors);
    }
    return new Response('AI Deal Radar', { status: 200 });
  },

  async scheduled(event, env, ctx) {
    ctx.waitUntil(dispatchRadar(env, Math.floor((event.scheduledTime || Date.now()) / 1000)));
  },
};
