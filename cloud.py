"""Entry points used by the workflow:
  python3 cloud.py sync     - pull hidden offers and settings from the bot (Cloudflare Worker)
  python3 cloud.py collect  - scan sources, check candidates with the LLM, write docs/catalog.json
  python3 cloud.py menu     - chat menu button and command list
  python3 cloud.py notify   - silent message about new free offers
  python3 cloud.py status   - send the home screen hint

The bot itself (buttons, commands, "does not work") runs in worker/index.js.
Telegram or Worker problems never abort the run: they become workflow warnings.
"""
import hashlib
import html
import json
import os
import re
import sys
import time
from pathlib import Path

from net import fetch

ROOT = Path(__file__).resolve().parent
CAT = ROOT / 'docs' / 'catalog.json'
STATE = ROOT / 'digest.json'
BLOCKED = ROOT / 'blocked.json'
OVERRIDES = ROOT / 'overrides.json'
ADDED = ROOT / 'added.json'   # sites the owner sent with /add (from the bot, rewritten every sync)
ADDED_AT = ROOT / 'added_at.json'
# Control sites: reported in every run summary, never seeded into any source list.
PROBES = ('logicc.com',)
SITE = 'https://mishakozlov723-wq.github.io/ai-deal-radar/'
# The only place with the bot address: the mini app reads it from catalog.json ("api").
WORKER = 'https://ai-deal-radar.qwertyqxdy.workers.dev'
DAY = 86400
KEEP_SENT = 30 * DAY
DIGEST_MIN_SCORE = 50
DIGEST_MAX = 5
PRIVATE = ('context',)  # used for the LLM only, not published


class TelegramError(Exception):
    pass


def read(path, fallback):
    try:
        return json.loads(path.read_text(encoding='utf8')) if path.exists() else fallback
    except ValueError:
        return fallback


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf8')


def warn(msg):
    print('::warning::' + msg)


def short(i):
    return str(i or '')[:16]


def hidden_set(blocked):
    return {short(b) for b in blocked}


# ---------------------------------------------------------------- catalog

def apply_overrides(c, rules):
    for r in rules:
        if (c.get('domain') or '').removeprefix('www.') == r['domain'] and re.search(r.get('benefit_re', ''), c.get('benefit', '')):
            c = dict(c)
            for k in ('needs_payment', 'no_card'):
                if k in r:
                    c[k] = r[k]
            if r.get('note'):
                c['note'] = r['note']
            if r.get('benefit'):
                c['benefit'] = r['benefit']
    return c


def present(c, rules=()):
    from detect import describe
    c = apply_overrides(dict(c), rules)
    c['conditions'] = (c['note'] + ' ' if c.get('note') else '') + describe(c)
    if c.get('note'):
        c['ai_note'] = c['note']
    c['free'] = not c.get('needs_payment') and not c.get('card_required')
    for k in PRIVATE:
        c.pop(k, None)
    return c


def dedupe(offers):
    """Keep the highest-ranked card per (product_site, product) so one site never spams duplicate cards."""
    from scout import parent
    seen, out = set(), []
    for c in offers:
        h = (c.get('site') or (c.get('domain') or '').removeprefix('www.')).lower()
        key = (parent(h) or h, c.get('product'))
        if key in seen:
            continue
        seen.add(key)
        out.append(c)
    return out


def collect():
    now = int(time.time())
    from frontier import collect as frontier_collect
    cards = frontier_collect(now)
    hidden = hidden_set(read(BLOCKED, []))
    cards = [c for c in cards if short(c['id']) not in hidden and not (c.get('expires') and c['expires'] <= now)]
    from llm import judge
    try:
        cards = judge(cards, now)
    except Exception as e:  # the LLM is an improvement, never a reason to lose the catalog
        warn(f'LLM step skipped: {type(e).__name__}')
        if os.environ.get('GROQ_API_KEY'):
            cards = [dict(c, unverified=True) for c in cards]
    from detect import is_crumb
    rules = read(OVERRIDES, [])
    previous = {c['id']: c for c in read(CAT, {}).get('offers', [])}
    offers = []
    for c in cards:
        if (c.get('expires') and c['expires'] <= now) or is_crumb(c):
            continue
        c = present(c, rules)
        c['found'] = min(c.get('found') or now, previous.get(c['id'], {}).get('found') or now)
        offers.append(c)
    offers.sort(key=lambda c: (not c['free'], bool(c.get('unverified')), -c['score'], -(c.get('stamp') or c['found'])))
    offers = dedupe(offers)
    sites = read(ROOT / 'scout.json', {}).get('sites', {})
    stats = dict(checked_sites=sum(s.get('last', 0) >= now - 3600 for s in sites.values()), known_sites=len(sites))
    write(CAT, dict(version=2, updated_at=now, api=WORKER, offers=offers, **stats))
    print('Catalog offers:', len(offers), 'free:', sum(c['free'] for c in offers),
          'unverified:', sum(bool(c.get('unverified')) for c in offers))
    diagnostics()


def _log_safe(s):
    # Web text goes to the Actions log: never let it form a workflow command (::...::).
    return ' '.join(str(s or '').split()).replace('::', ': :')


def probe(host):
    """Where a control site is in the pipeline: discovered? read? candidate? verdict? card?"""
    s = read(ROOT / 'scout.json', {}).get('sites', {}).get(host)
    if not s:
        return {'stage': 'not discovered'}
    out = {'stage': s.get('status'), 'source': s.get('source', '')[:120], 'evidence': s.get('evidence')}
    hit = read(ROOT / 'llm.json', {}).get('site:' + host)
    if isinstance(hit, dict):
        v = hit.get('v') or {}
        out['verdict'] = {k: v.get(k) for k in ('is_offer', 'models', 'kind', 'trial_days', 'confidence')}
    out['cards'] = sum(1 for c in read(CAT, {}).get('offers', []) if c.get('site') == host)
    return out


def diagnostics():
    """Why candidates were dropped, which sources answered, where the control sites are:
    log lines plus tables in the run summary."""
    from detect import SAMPLES, STATS
    hunt, scout = sys.modules.get('hunt'), sys.modules.get('scout')
    sources = {k: dict(v) for k, v in sorted(hunt.STATUS.items())} if hunt else {}
    checks = dict(scout.STATS) if scout else {}
    probes = {h: probe(h) for h in PROBES}
    print('Detect:', json.dumps(dict(sorted(STATS.items())), ensure_ascii=False))
    print('Sources:', _log_safe(json.dumps(sources, ensure_ascii=False)))
    print('Site check:', json.dumps(checks, ensure_ascii=False))
    for h, p in probes.items():
        print('Probe %s: %s' % (h, _log_safe(json.dumps(p, ensure_ascii=False))))
    for s in SAMPLES:
        print('Near miss [%s] %s / %s / %s :: %s' % tuple(_log_safe(s[k]) for k in ('reason', 'model', 'kind', 'url', 'text')))
    path = os.environ.get('GITHUB_STEP_SUMMARY')
    if not path:
        return
    md = lambda s: _log_safe(s).replace('|', '\\|')
    lines = ['### Control sites', '', '| Site | Where it is |', '|---|---|']
    lines += [f'| {md(h)} | {md(json.dumps(p, ensure_ascii=False))} |' for h, p in probes.items()]
    if sources:
        lines += ['', '### Sources', '', '| Source | Result |', '|---|---|']
        lines += [f'| {md(k)} | {md(json.dumps(v))} |' for k, v in sources.items()]
    if checks:
        lines += ['', '### Site check', '', '| Counter | Value |', '|---|---|']
        lines += [f'| {md(k)} | {v} |' for k, v in sorted(checks.items())]
    lines += ['', '### Detector', '', '| Counter | Value |', '|---|---|']
    lines += [f'| {md(k)} | {v} |' for k, v in sorted(STATS.items())]
    if SAMPLES:
        lines += ['', '### Near misses', '', '| Reason | Model | Kind | Text |', '|---|---|---|---|']
        lines += [f"| {md(s['reason'])} | {md(s['model'])} | {md(s['kind'])} | [{md(s['text'])[:200]}]({md(s['url'])}) |" for s in SAMPLES]
    with open(path, 'a', encoding='utf8') as f:
        f.write('\n'.join(lines) + '\n')


def ensure_catalog():
    if not CAT.exists():
        write(CAT, dict(version=2, updated_at=0, api=WORKER, offers=[], checked_sites=0, known_sites=0))


# ---------------------------------------------------------------- bot sync

def sync_secret(token):
    return hashlib.sha256(('sync:' + token).encode()).hexdigest()


def sync():
    token = os.environ.get('TELEGRAM_BOT_TOKEN')
    if not token:
        raise TelegramError('TELEGRAM_BOT_TOKEN is not set')
    try:
        data = json.loads(fetch(WORKER + '/api/sync', data=json.dumps({'seed': read(BLOCKED, [])}).encode(), timeout=20,
                                headers={'Authorization': 'Bearer ' + sync_secret(token), 'Content-Type': 'application/json'}))
    except Exception as e:
        raise TelegramError(f'bot sync: {type(e).__name__}') from None
    if not data.get('ok'):
        raise TelegramError('bot sync rejected')
    blocked = sorted({short(b) for b in data.get('blocked', [])})
    write(BLOCKED, blocked)
    added = clean_added(data.get('added', []))
    write(ADDED, added)
    raw_at = data.get('added_at') if isinstance(data.get('added_at'), dict) else {}
    write(ADDED_AT, {h: int(raw_at[h]) for h in added if isinstance(raw_at.get(h), (int, float))})
    state = read(STATE, {'last': 0, 'sent': {}})
    state['prefs'] = data.get('prefs', {})
    state.pop('tg_offset', None)  # the bot now uses a webhook
    write(STATE, state)
    cat = read(CAT, None)
    if cat:  # hide immediately, even if this run fails later
        cat['offers'] = [c for c in cat.get('offers', []) if short(c['id']) not in set(blocked)]
        write(CAT, cat)
    print('Bot sync: hidden=%d notify=%s' % (len(blocked), state['prefs'].get('notify', True)))


def clean_added(hosts):
    """Hostnames from the bot's /add list; anything else is dropped."""
    out = []
    for h in hosts if isinstance(hosts, list) else []:
        h = str(h).strip().lower().removeprefix('www.')
        if re.fullmatch(r'(?=.{4,80}$)[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+', h) and h not in out:
            out.append(h)
    return out[:100]


# ---------------------------------------------------------------- telegram

def telegram(method, **args):
    token = os.environ.get('TELEGRAM_BOT_TOKEN')
    if not token:
        raise TelegramError('TELEGRAM_BOT_TOKEN is not set')
    try:
        data = json.loads(fetch('https://api.telegram.org/bot' + token + '/' + method, data=json.dumps(args).encode(),
                                timeout=20, headers={'Content-Type': 'application/json'}))
    except Exception as e:  # the token must never reach the logs, so no URL in the message
        raise TelegramError(f'{method}: {type(e).__name__}') from None
    if not data.get('ok'):
        raise TelegramError(f"{method}: {data.get('description', 'error')}")
    return data['result']


def chat_id():
    return str(os.environ.get('RADAR_CHAT_ID', '')).strip()


def esc(s):
    return html.escape(str(s or ''), quote=False)


def facts(c):
    f = [esc((c.get('domain') or '').removeprefix('www.'))]
    if c.get('needs_payment'):
        f.append('нужна оплата')
    elif c.get('card_required'):
        f.append('нужна карта')
    elif c.get('no_card'):
        f.append('без карты')
    return ' · '.join(f)


def digest_message(cards):
    lines = ['<b>' + ('Новая акция' if len(cards) == 1 else 'Новые акции') + '</b>', '']
    for i, c in enumerate(cards, 1):
        lines.append(f"{i}. <b>{esc(c['product'])}</b> — {esc(c['benefit'])}\n{facts(c)}")
        lines.append('')
    rows = [[{'text': str(i), 'callback_data': f"d:{short(c['id'])}:h"} for i, c in enumerate(cards, 1)],
            [{'text': 'Открыть каталог', 'web_app': {'url': SITE}}]]
    return '\n'.join(lines).strip(), {'inline_keyboard': rows}


def menu():
    chat = chat_id()
    button = dict(type='web_app', text='Каталог', web_app={'url': SITE})
    if telegram('getChatMenuButton', chat_id=chat) != button:
        telegram('setChatMenuButton', chat_id=chat, menu_button=button)
    telegram('setMyCommands', commands=[{'command': 'start', 'description': 'Главное меню'},
                                        {'command': 'list', 'description': 'Лучшие предложения'},
                                        {'command': 'new', 'description': 'Новые за три дня'},
                                        {'command': 'add', 'description': 'Проверить сайт'},
                                        {'command': 'settings', 'description': 'Настройки'}])
    print('Menu button and commands set')


def select(cards, state, now):
    # Unverified cards wait: once the LLM confirms them in a later run they are sent.
    sent = state.get('sent', {})
    fresh = [c for c in cards if c['id'] not in sent and (not c.get('expires') or c['expires'] > now)
             and not c.get('needs_payment', False) and not c.get('card_required', False) and not c.get('unverified')
             and c.get('score', DIGEST_MIN_SCORE) >= DIGEST_MIN_SCORE]
    return fresh[:DIGEST_MAX]


def prune_sent(sent, live, now):
    # Forget old deliveries, but never an offer that is still listed, so it is not resent.
    return {k: t for k, t in sent.items() if k in live or now - t < KEEP_SENT}


def notify():
    now = int(time.time())
    state = read(STATE, {'last': 0, 'sent': {}})
    state.setdefault('sent', {})
    offers = read(CAT, {'offers': []}).get('offers', [])
    cards = select(offers, state, now)
    if cards and state.get('prefs', {}).get('notify', True):
        text, markup = digest_message(cards)
        telegram('sendMessage', chat_id=chat_id(), text=text, parse_mode='HTML', reply_markup=markup,
                 disable_notification=True, link_preview_options={'is_disabled': True})
        state['last'] = now
        print('Digest:', len(cards), 'new offers sent')
    else:
        print('Digest: nothing to send' if not cards else 'Digest: notifications are off')
    state['sent'].update({c['id']: now for c in cards})
    state['sent'] = prune_sent(state['sent'], {c['id'] for c in offers}, now)
    write(STATE, state)


def status():
    data = read(CAT, {'offers': []})
    n = sum(1 for c in data.get('offers', []) if c.get('free'))
    telegram('sendMessage', chat_id=chat_id(), parse_mode='HTML', disable_notification=True,
             text=f'Радар обновлён. Бесплатных предложений: {n}.\nНажмите /start, чтобы открыть меню.')
    print('Status sent')


def main(cmd):
    if cmd == 'collect':
        try:
            collect()
        finally:
            ensure_catalog()
        return
    fn = {'sync': sync, 'menu': menu, 'notify': notify, 'status': status}[cmd]
    try:
        fn()
    except TelegramError as e:
        warn(f'step "{cmd}" failed: {e}')


if __name__ == '__main__':
    main(sys.argv[1])
