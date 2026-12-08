"""Entry points used by the workflow:
  python3 cloud.py bot      - answer owner commands and "offer does not work" reports
  python3 cloud.py collect  - scan sources and write docs/catalog.json
  python3 cloud.py menu     - make sure the chat menu button opens the catalog
  python3 cloud.py notify   - send new free offers to the owner
  python3 cloud.py status   - send a status message

Telegram problems never abort the run: they are reported as workflow warnings,
so the catalog is still collected and published.
"""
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
SITE = 'https://mishakozlov723-wq.github.io/ai-deal-radar/'
DAY = 86400
KEEP_SENT = 30 * DAY
DIGEST_MIN_SCORE = 50
DIGEST_MAX = 5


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
    c['free'] = not c.get('needs_payment')
    return c


def collect():
    now = int(time.time())
    from frontier import collect as frontier_collect
    cards = frontier_collect(now)
    blocked = set(read(BLOCKED, []))
    rules = read(OVERRIDES, [])
    previous = {c['id']: c for c in read(CAT, {}).get('offers', [])}
    offers = []
    for c in cards:
        if c['id'] in blocked or (c.get('expires') and c['expires'] <= now):
            continue
        c = present(c, rules)
        c['found'] = min(c.get('found') or now, previous.get(c['id'], {}).get('found') or now)
        offers.append(c)
    offers.sort(key=lambda c: (not c['free'], -c['score'], -(c.get('stamp') or c['found'])))
    sites = read(ROOT / 'scout.json', {}).get('sites', {})
    stats = dict(checked_sites=sum(s.get('last', 0) >= now - 3600 for s in sites.values()), known_sites=len(sites))
    write(CAT, dict(version=2, updated_at=now, offers=offers, **stats))
    print('Catalog offers:', len(offers), 'free:', sum(c['free'] for c in offers))


def ensure_catalog():
    if not CAT.exists():
        write(CAT, dict(version=2, updated_at=0, offers=[], checked_sites=0, known_sites=0))


# ---------------------------------------------------------------- telegram

def telegram(method, **args):
    token = os.environ.get('TELEGRAM_BOT_TOKEN')
    if not token:
        raise TelegramError('TELEGRAM_BOT_TOKEN is not set')
    payload = {k: (json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v) for k, v in args.items()}
    from urllib.parse import urlencode
    try:
        data = json.loads(fetch('https://api.telegram.org/bot' + token + '/' + method, data=urlencode(payload).encode(), timeout=20))
    except Exception as e:  # token must never reach the logs, so no URL in the message
        raise TelegramError(f'{method}: {type(e).__name__}') from None
    if not data.get('ok'):
        raise TelegramError(f"{method}: {data.get('description', 'error')}")
    return data['result']


def chat_id():
    return str(os.environ.get('RADAR_CHAT_ID', '')).strip()


def send(text, buttons=None, silent=True):
    args = dict(chat_id=chat_id(), text=text, parse_mode='HTML', disable_web_page_preview='true',
                disable_notification='true' if silent else 'false')
    args['reply_markup'] = {'inline_keyboard': buttons or [[{'text': '📋 Открыть каталог', 'web_app': {'url': SITE}}]]}
    return telegram('sendMessage', **args)


def esc(s):
    return html.escape(str(s or ''), quote=False)


def offer_line(c, n=None):
    head = (f'{n}. ' if n else '• ') + f"<b>{esc(c['product'])}</b> — {esc(c['benefit'])}"
    facts = [esc((c.get('domain') or '').removeprefix('www.'))]
    if c.get('code'):
        facts.append('код <code>' + esc(c['code']) + '</code>')
    if c.get('needs_payment'):
        facts.append('⚠️ нужна оплата')
    elif c.get('no_card'):
        facts.append('без карты')
    return head + '\n' + ' · '.join(facts) + f"\n<a href=\"{html.escape(c['url'])}\">Условия</a>"


def report_id(message, owner, known):
    chat = message.get('chat', {})
    if chat.get('type') != 'private' or str(chat.get('id')) != owner or str(message.get('from', {}).get('id')) != owner:
        return None
    m = re.fullmatch(r'/start bad_([a-f0-9]{32})', (message.get('text') or '').strip())
    matches = [k for k in known if m and k.startswith(m[1])]
    return matches[0] if len(matches) == 1 else None


HELP = ('<b>Радар акций на Claude Opus 5.5+ и GPT Astra 6.2+</b>\n\n'
        'Я сам ищу бесплатные кредиты, триалы и промокоды и присылаю новые находки тихим сообщением.\n\n'
        '/list — лучшие предложения сейчас\n'
        '/status — когда была последняя проверка\n'
        '/help — эта справка\n\n'
        'Кнопка «Акция не работает» в каталоге убирает предложение навсегда.\n'
        'Отвечаю при каждой проверке, примерно раз в час — не сразу.')


def status_text():
    data = read(CAT, {'offers': []})
    offers = data.get('offers', [])
    when = time.strftime('%d.%m %H:%M UTC', time.gmtime(data['updated_at'])) if data.get('updated_at') else 'ещё не было'
    free = sum(1 for c in offers if c.get('free'))
    return (f'Последняя проверка: {when}.\nВ каталоге: {len(offers)} (без оплаты: {free}).\n'
            f"Сайтов в базе: {data.get('known_sites', 0)}, проверено за последний час: {data.get('checked_sites', 0)}.")


def list_text(limit=8):
    offers = [c for c in read(CAT, {'offers': []}).get('offers', []) if not c.get('expires') or c['expires'] > time.time()]
    if not offers:
        return 'Сейчас подходящих акций нет. Как только найду — пришлю.'
    return '<b>Лучшие предложения сейчас</b>\n\n' + '\n\n'.join(offer_line(c, i + 1) for i, c in enumerate(offers[:limit]))


def handle(message, owner, known, blocked):
    """Returns the reply text for one message (None = no reply)."""
    chat = message.get('chat', {})
    if chat.get('type') != 'private':
        return None
    if str(chat.get('id')) != owner:
        return 'Это личный бот, он отвечает только владельцу.'
    text = (message.get('text') or '').strip()
    key = report_id(message, owner, known)
    if key:
        if key in blocked:
            return 'Эта акция уже убрана.'
        blocked.add(key)
        return 'Принято. Убираю эту акцию из каталога и рассылки. Другие предложения сервиса останутся.'
    if text.startswith('/start bad_'):
        return 'Не нашёл эту акцию — возможно, она уже пропала из каталога.'
    cmd = text.split()[0].split('@')[0].lower() if text else ''
    if cmd == '/list':
        return list_text()
    if cmd == '/status':
        return status_text()
    return HELP


def bot():
    owner = chat_id()
    state = read(STATE, {'last': 0, 'sent': {}})
    blocked = set(read(BLOCKED, []))
    known = set(state.get('sent', {})) | {x['id'] for x in read(CAT, {'offers': []}).get('offers', [])} | blocked
    args = dict(timeout=0, limit=100, allowed_updates=['message'])
    if state.get('tg_offset'):
        args['offset'] = state['tg_offset']
    updates = telegram('getUpdates', **args)
    before = len(blocked)
    for u in sorted(updates, key=lambda u: u['update_id']):
        msg = u.get('message') or {}
        reply = handle(msg, owner, known, blocked)
        if reply:
            try:
                telegram('sendMessage', chat_id=msg['chat']['id'], text=reply, parse_mode='HTML',
                         disable_web_page_preview='true', disable_notification='true')
            except TelegramError as e:
                warn('reply failed: ' + str(e))
        state['tg_offset'] = u['update_id'] + 1  # the next getUpdates call confirms these
    if len(blocked) != before:
        write(BLOCKED, sorted(blocked))
        cat = read(CAT, None)
        if cat:
            cat['offers'] = [c for c in cat.get('offers', []) if c['id'] not in blocked]
            write(CAT, cat)
    write(STATE, state)
    print('Bot: updates=%d newly_blocked=%d' % (len(updates), len(blocked) - before))


def menu():
    chat = chat_id()
    button = dict(type='web_app', text='Каталог', web_app={'url': SITE})
    if telegram('getChatMenuButton', chat_id=chat) != button:
        telegram('setChatMenuButton', chat_id=chat, menu_button=button)
    telegram('setMyCommands', commands=[{'command': 'list', 'description': 'Лучшие предложения сейчас'},
                                        {'command': 'status', 'description': 'Последняя проверка'},
                                        {'command': 'help', 'description': 'Справка'}])
    print('Menu button and commands set')


def select(cards, state, now):
    sent = state.get('sent', {})
    fresh = [c for c in cards if c['id'] not in sent and (not c.get('expires') or c['expires'] > now)
             and not c.get('needs_payment', False) and c.get('score', DIGEST_MIN_SCORE) >= DIGEST_MIN_SCORE]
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
    if cards:
        text = '<b>Новые акции</b>\n\n' + '\n\n'.join(offer_line(c) for c in cards)
        send(text)
        state['last'] = now
        state['sent'].update({c['id']: now for c in cards})
    state['sent'] = prune_sent(state['sent'], {c['id'] for c in offers}, now)
    write(STATE, state)
    print('Digest:', len(cards), 'new offers sent' if cards else '- nothing new')


def status():
    send(status_text())
    print('Status sent')


def main(cmd):
    if cmd == 'collect':
        try:
            collect()
        finally:
            ensure_catalog()
        return
    fn = {'bot': bot, 'reports': bot, 'menu': menu, 'notify': notify, 'status': status}[cmd]
    try:
        fn()
    except TelegramError as e:
        warn(f'Telegram step "{cmd}" failed: {e}')


if __name__ == '__main__':
    main(sys.argv[1])
