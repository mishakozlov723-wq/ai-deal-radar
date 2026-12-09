// Offline tests for the worker: node worker/test.mjs
import assert from 'node:assert/strict';
import worker, { webhookSecret, syncSecret, plural, dispatchRadar, siteFrom } from './index.js';

const TOKEN = '123456:TEST_TOKEN';
const OWNER = '777';
const now = Math.floor(Date.now() / 1000);
const id = (c) => c.repeat(64);
const CATALOG = {
  version: 2, updated_at: now - 600, known_sites: 120,
  offers: [
    { id: id('a'), product: 'Claude Opus 5.5', benefit: '10 $ бесплатных кредитов', kind: 'credits', url: 'https://a.example/promo', domain: 'a.example', found: now - 3600, no_card: true, code: 'OPUS55', snippet: 'Get $10 in free credits for Claude Opus 5.5' },
    { id: id('b'), product: 'GPT-6.2 Astra', benefit: 'Бесплатно 7 дн.', kind: 'trial', url: 'https://b.example/', domain: 'b.example', found: now - 10 * 86400 },
    { id: id('c'), product: 'Claude Opus 5.5', benefit: '100 $ бесплатных кредитов', kind: 'credits', url: 'https://c.example/', domain: 'c.example', found: now - 100, needs_payment: true },
    { id: id('d'), product: 'Claude Opus 5.5', benefit: 'Бесплатно 7 дней', kind: 'trial', url: 'https://d.example/', domain: 'd.example', found: now - 100, card_required: true },
    ...Array.from({ length: 6 }, (_, i) => ({ id: (i + 1).toString(16).repeat(64), product: 'Claude Opus 6', benefit: `${i + 1} $ бесплатных кредитов`, kind: 'credits', url: `https://x${i}.example/`, domain: `x${i}.example`, found: now - 5 * 86400 })),
  ],
};

const kv = new Map();
let SEED = [];
const env = {
  TELEGRAM_BOT_TOKEN: TOKEN, OWNER_ID: OWNER, CATALOG_URL: 'https://pages.example/catalog.json', APP_URL: 'https://pages.example/',
  SEED_URL: 'https://raw.example/blocked.json',
  KV: { async get(k, t) { const v = kv.get(k); return v === undefined ? null : t === 'json' ? JSON.parse(v) : v; }, async put(k, v) { kv.set(k, v); } },
};
const calls = [];
const github = [];
let githubStatus = 204;
globalThis.fetch = async (url, opts = {}) => {
  url = String(url);
  if (url.startsWith(env.CATALOG_URL)) return new Response(JSON.stringify(CATALOG));
  if (url === env.SEED_URL) return new Response(JSON.stringify(SEED));
  if (url.startsWith('https://api.github.com/')) {
    github.push({ url, opts });
    return new Response(githubStatus === 204 ? null : 'nope', { status: githubStatus });
  }
  if (url.startsWith('https://html.duckduckgo.com/')) {
    assert.match(opts.headers['user-agent'], /Mozilla/);
    return new Response('<div class="result results_links">ok</div>', { status: 200 });
  }
  if (url.startsWith('https://api.telegram.org/')) {
    calls.push({ method: url.split('/').pop(), body: JSON.parse(opts.body) });
    return new Response(JSON.stringify({ ok: true, result: {} }));
  }
  throw new Error('unexpected fetch ' + url);
};

async function update(u, secret) {
  return worker.fetch(new Request('https://w.example/tg', {
    method: 'POST', body: JSON.stringify(u),
    headers: { 'x-telegram-bot-api-secret-token': secret ?? await webhookSecret(TOKEN), 'content-type': 'application/json' },
  }), env);
}
const msg = (text, from = OWNER) => ({ message: { message_id: 1, chat: { id: Number(from), type: 'private' }, from: { id: Number(from) }, text } });
const cb = (data, from = OWNER) => ({ callback_query: { id: 'q', data, from: { id: Number(from) }, message: { message_id: 5, chat: { id: Number(from) } } } });
const last = (m) => [...calls].reverse().find((c) => c.method === m);
const buttons = (c) => c.body.reply_markup.inline_keyboard.flat();
// Telegram rejects buttons with blank text and callback_data over 64 bytes.
function validKeyboard(c) {
  for (const b of buttons(c)) {
    assert.ok(b.text && b.text.trim(), 'button text must not be blank');
    if (b.callback_data) assert.ok(Buffer.byteLength(b.callback_data) <= 64, 'callback_data too long: ' + b.callback_data);
  }
}

// security
assert.equal((await update(msg('/start'), 'wrong')).status, 401);
assert.equal((await worker.fetch(new Request('https://w.example/health'), env)).status, 200);

// home
await update(msg('/start'));
let c = last('sendMessage');
assert.match(c.body.text, /Радар акций/);
assert.match(c.body.text, /8 предложений · новых: 1/); // paid offer hidden by default
assert.ok(buttons(c).some((b) => b.web_app));
validKeyboard(c);

// list with pages
calls.length = 0;
await update(cb('l:b:0'));
c = last('editMessageText');
assert.match(c.body.text, /Лучшие<\/b> · 1–5 из 8/);
assert.ok(buttons(c).some((b) => b.text === '1 / 2'));
validKeyboard(c);
assert.ok(last('answerCallbackQuery'));
await update(cb('l:b:1'));
assert.match(last('editMessageText').body.text, /6–8 из 8/);

// new
await update(cb('l:n:0'));
assert.match(last('editMessageText').body.text, /Новые/);

// detail -> hide -> restore
await update(cb(`d:${'a'.repeat(16)}:b0`));
c = last('editMessageText');
assert.match(c.body.text, /OPUS55/);
assert.ok(buttons(c).some((b) => b.url === 'https://a.example/promo'));
validKeyboard(c);
await update(cb(`x:${'a'.repeat(16)}:b0`));
assert.deepEqual(JSON.parse(kv.get('blocked')), ['a'.repeat(16)]);
assert.equal(last('answerCallbackQuery').body.text, 'Скрыто');
assert.ok(buttons(last('editMessageText')).some((b) => b.text === 'Вернуть'));
await update(cb(`u:${'a'.repeat(16)}:b0`));
assert.deepEqual(JSON.parse(kv.get('blocked')), []);

// deep link report from the old mini app
await update(msg('/start bad_' + 'b'.repeat(32)));
assert.deepEqual(JSON.parse(kv.get('blocked')), ['b'.repeat(16)]);
assert.match(last('sendMessage').body.text, /Скрыто/);

// settings
await update(cb('s'));
assert.ok(buttons(last('editMessageText')).some((b) => b.text === 'Уведомления: вкл'));
await update(cb('t:notify'));
assert.equal(JSON.parse(kv.get('prefs')).notify, false);
await update(cb('t:paid'));
assert.equal(JSON.parse(kv.get('prefs')).paid, true);
await update(cb('r'));
await update(cb('R'));
assert.deepEqual(JSON.parse(kv.get('blocked')), []);

// strangers
calls.length = 0;
await update(msg('/start', '999'));
assert.equal(last('sendMessage').body.text, 'Это личный бот.');
await update(cb('h', '999'));
assert.equal(last('answerCallbackQuery').body.show_alert, true);
assert.equal(last('editMessageText'), undefined);

// empty KV (first start or a stale edge read): hiding keeps the hidden list from git
kv.delete('blocked');
SEED = ['9'.repeat(16), 'not-an-id'];
await update(cb(`x:${'a'.repeat(16)}:b0`));
assert.deepEqual(JSON.parse(kv.get('blocked')), ['9'.repeat(16), 'a'.repeat(16)], 'seed from git is kept');
kv.delete('blocked');
SEED = [];
await update(cb(`x:${'a'.repeat(16)}:b0`));
assert.deepEqual(JSON.parse(kv.get('blocked')), ['a'.repeat(16)]);

// sync for the GitHub job
kv.delete('blocked');
const sync = (body, auth) => worker.fetch(new Request('https://w.example/api/sync', {
  method: 'POST', body: JSON.stringify(body), headers: { authorization: 'Bearer ' + auth },
}), env);
assert.equal((await sync({}, 'nope')).status, 401);
let s = await (await sync({ seed: [id('d'), id('e')] }, await syncSecret(TOKEN))).json();
assert.deepEqual(s.blocked, ['d'.repeat(16), 'e'.repeat(16)]);
s = await (await sync({ seed: [id('f')] }, await syncSecret(TOKEN))).json();
assert.deepEqual(s.blocked, ['d'.repeat(16), 'e'.repeat(16)], 'seed only applies once');

// mini app auth (real Telegram initData algorithm)
async function initData(userId, authDate = now) {
  const enc = new TextEncoder();
  const fields = { auth_date: String(authDate), query_id: 'AAA', user: JSON.stringify({ id: Number(userId), first_name: 'M' }) };
  const check = Object.keys(fields).sort().map((k) => `${k}=${fields[k]}`).join('\n');
  const k1 = await crypto.subtle.importKey('raw', enc.encode('WebAppData'), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  const secret = await crypto.subtle.sign('HMAC', k1, enc.encode(TOKEN));
  const k2 = await crypto.subtle.importKey('raw', secret, { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  const hash = [...new Uint8Array(await crypto.subtle.sign('HMAC', k2, enc.encode(check)))].map((b) => b.toString(16).padStart(2, '0')).join('');
  return new URLSearchParams({ ...fields, hash }).toString();
}
const api = (path, body) => worker.fetch(new Request('https://w.example' + path, { method: 'POST', body: JSON.stringify(body) }), env);
let r = await api('/api/report', { initData: await initData(OWNER), id: id('a') });
assert.equal(r.status, 200);
assert.equal(r.headers.get('access-control-allow-origin'), 'https://mishakozlov723-wq.github.io');
assert.ok((await r.json()).blocked.includes('a'.repeat(16)));
r = await api('/api/report', { initData: await initData(OWNER), id: id('a'), hide: false });
assert.ok(!(await r.json()).blocked.includes('a'.repeat(16)));
assert.equal((await api('/api/report', { initData: await initData('999'), id: id('a') })).status, 403);
assert.equal((await api('/api/report', { initData: (await initData(OWNER)).replace('first_name', 'first_namX'), id: id('a') })).status, 403);
assert.equal((await api('/api/state', { initData: await initData(OWNER, now - 30 * 86400) })).status, 403);
r = await api('/api/state', { initData: await initData(OWNER) });
assert.deepEqual(Object.keys((await r.json()).prefs).sort(), ['notify', 'paid']);
kv.delete('blocked');
SEED = ['8'.repeat(16)];
r = await api('/api/state', { initData: await initData(OWNER) });
assert.deepEqual((await r.json()).blocked, ['8'.repeat(16)], '/api/state falls back to git seed');
SEED = [];
assert.equal((await worker.fetch(new Request('https://w.example/api/report', { method: 'OPTIONS' }), env)).status, 204);

// /add: the owner sends a site, the radar gets it with the next sync
assert.equal(siteFrom('https://www.Logicc.com/en/pricing?x=1'), 'logicc.com');
assert.equal(siteFrom('help.example.co.uk'), 'help.example.co.uk');
for (const bad of ['', 'localhost', 'http://', 'exa mple.com', '127.0.0.1', '-bad-.com', 'a.b', 'x'.repeat(90) + '.com']) {
  assert.equal(siteFrom(bad), null, bad);
}
calls.length = 0;
await update(msg('/add'));
assert.match(last('sendMessage').body.text, /\/add example\.com/);
await update(msg('/add not a site'));
assert.match(last('sendMessage').body.text, /Не похоже/);
await update(msg('/add ???'));
assert.match(last('sendMessage').body.text, /Не похоже/);
await update(msg('/add https://www.Example.org/pricing'));
assert.match(last('sendMessage').body.text, /Добавил <b>example\.org<\/b>/);
await update(msg('/add example.org'));
assert.deepEqual(JSON.parse(kv.get('added')).map((x) => x.host), ['example.org']);
assert.equal(JSON.parse(kv.get('added')).filter((x) => x.host === 'example.org').length, 1, 'no duplicates');
await update(msg('/add other.example.org', '999'));
assert.ok(!JSON.parse(kv.get('added')).some((x) => x.host === 'other.example.org'), 'strangers cannot add');
s = await (await sync({}, await syncSecret(TOKEN))).json();
assert.ok(s.added.includes('example.org'));
assert.equal(typeof s.added_at['example.org'], 'number');

// /api/fetch: allow-listed proxy for the radar
const fetchApi = (body, auth) => worker.fetch(new Request('https://w.example/api/fetch', {
  method: 'POST', body: JSON.stringify(body), headers: { authorization: 'Bearer ' + auth },
}), env);
assert.equal((await fetchApi({ url: 'https://html.duckduckgo.com/html/?q=x' }, 'nope')).status, 401);
const key = await syncSecret(TOKEN);
assert.equal((await fetchApi({ url: 'https://evil.example/' }, key)).status, 403);
assert.equal((await fetchApi({ url: 'http://html.duckduckgo.com/' }, key)).status, 403);
assert.equal((await fetchApi({ url: 'https://html.duckduckgo.com:8443/' }, key)).status, 403);
assert.equal((await fetchApi({ url: 'not a url' }, key)).status, 400);
r = await fetchApi({ url: 'https://html.duckduckgo.com/html/?q=opus' }, key);
let fj = await r.json();
assert.deepEqual([r.status, fj.ok, fj.status], [200, true, 200]);
assert.match(fj.body, /results_links/);

// cron: starts the radar workflow on GitHub
let h = await (await worker.fetch(new Request('https://w.example/health'), env)).json();
assert.deepEqual([h.ok, h.cron], [true, false]);
assert.deepEqual(await dispatchRadar(env, now), { ok: false, skipped: true });
assert.equal(github.length, 0);
const cronEnv = { ...env, GH_DISPATCH_TOKEN: 'ghp_test', GH_REPO: 'owner/repo' };
const waits = [];
await worker.scheduled({ scheduledTime: now * 1000 }, cronEnv, { waitUntil: (p) => waits.push(p) });
await Promise.all(waits);
assert.equal(github.length, 1);
assert.equal(github[0].url, 'https://api.github.com/repos/owner/repo/actions/workflows/radar.yml/dispatches');
assert.equal(github[0].opts.method, 'POST');
assert.equal(github[0].opts.headers.authorization, 'Bearer ghp_test');
assert.ok(github[0].opts.headers['user-agent'], 'GitHub API requires a User-Agent');
assert.deepEqual(JSON.parse(github[0].opts.body), { ref: 'main' });
h = await (await worker.fetch(new Request('https://w.example/health'), cronEnv)).json();
assert.deepEqual([h.cron, h.dispatch.ok, h.dispatch.status, h.dispatch.at], [true, true, 204, now]);
assert.ok(!JSON.stringify(h).includes('ghp_test'), 'token never leaves the worker');
githubStatus = 403;
assert.deepEqual(await dispatchRadar(cronEnv, now), { ok: false, status: 403, at: now });
assert.equal(JSON.parse(kv.get('dispatch')).status, 403);
githubStatus = 204;

assert.equal(plural(1, 'а', 'б', 'в'), '1 а');
assert.equal(plural(3, 'а', 'б', 'в'), '3 б');
assert.equal(plural(12, 'а', 'б', 'в'), '12 в');
assert.equal(plural(22, 'а', 'б', 'в'), '22 б');

console.log('worker tests: OK');
