import argparse
import concurrent.futures as futures
import email.utils
import getpass
import html
import json
import os
import re
import secrets
import sqlite3
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent
AI = re.compile(r'\b(ai|llm|gpt\w*|chatgpt|claude|gemini|perplexity|cursor|windsurf|copilot|midjourney|runway|kling|sora|grok|openrouter|elevenlabs|suno|deepseek|нейросет\w*|ии)\b', re.I)
OFFER = re.compile(r'free trial|free (?:api |inference )?credits|\$\d+(?:\.\d+)?\s+(?:in |of )?(?:free |api )?credits|(?:free|complimentary) (?:for )?(?:a |one |\d+[ -])?(?:week|month|year|day)|\d+[ -](?:days?|months?|weeks?|years?)(?: of)? (?:free|trial)|(?:promo|coupon) code.{0,50}(?:free|credits|100%)|100% off|бесплатн\w* (?:кредит\w*|пробн\w*|недел\w*|месяц\w*)|пробн\w* (?:период|доступ)|\d+ (?:дней|месяц\w*|недел\w*) (?:в подарок|бесплатно)|триал\w*', re.I)
BAD = re.compile(r'offer (?:has )?expired|trial (?:has )?ended|акция завершена|раздача закончилась|free trial (?:scam|alternatives)|how to cancel', re.I)


def sources():
    rows = []
    for lang, region, terms, products in [
        ('en', 'US', '("free trial" OR "free credits" OR "months free" OR "year free")', ['AI', 'Claude', 'ChatGPT', 'Gemini', 'Perplexity', 'Cursor', 'Copilot', 'Midjourney', 'Runway', 'ElevenLabs', 'OpenRouter', 'Suno']),
        ('ru', 'RU', '(триал OR "дней бесплатно" OR "месяц бесплатно" OR "бесплатные кредиты")', ['нейросети', 'Claude', 'ChatGPT', 'Gemini', 'Perplexity', 'Cursor'])]:
        for product in products:
            q = urlencode(dict(q=f'{product} {terms} when:7d', hl=lang, gl=region, ceid=f'{region}:{lang}'))
            rows.append(('rss', 'https://news.google.com/rss/search?' + q))
    for term in ['free credits', 'free trial', 'months free', 'API credits', 'promo code']:
        rows.append(('hn', 'https://hn.algolia.com/api/v1/search_by_date?' + urlencode(dict(query=term, tags='story', hitsPerPage=100, numericFilters=f'created_at_i>{int(time.time()-7*86400)}'))))
    rows.extend(('rss', u) for u in ['https://www.ozbargain.com.au/deals/feed', 'https://www.ozbargain.com.au/freebies/feed', 'https://slickdeals.net/newsearch.php?mode=frontpage&rss=1'])
    extra = ROOT / 'feeds.txt'
    if extra.exists():
        rows.extend(('rss', s.strip()) for s in extra.read_text(encoding='utf-8-sig').splitlines() if s.strip().startswith('https://'))
    return list(dict.fromkeys(rows))


def request(url, payload=None):
    data = None if payload is None else urlencode(payload).encode()
    with urlopen(Request(url, data=data, headers={'User-Agent': 'AI-Deal-Radar/1.0'}), timeout=18) as r:
        return r.read(4_000_000)


def clean(s):
    return ' '.join(html.unescape(re.sub('<[^>]+>', ' ', s or '')).split())


def read(source):
    kind, url = source
    raw = request(url)
    if kind == 'hn':
        return [(i.get('title'), i.get('story_text'), i.get('url') or 'https://news.ycombinator.com/item?id='+i['objectID'], i['created_at_i']) for i in json.loads(raw)['hits']]
    root = ET.fromstring(raw)
    items = []
    for i in root.findall('.//item'):
        try:
            stamp = email.utils.parsedate_to_datetime(i.findtext('pubDate') or '').timestamp()
        except (TypeError, ValueError, OverflowError):
            continue
        body = '' if 'news.google.com/' in url else i.findtext('description')
        items.append((i.findtext('title'), body, i.findtext('link'), stamp))
    return items


def qualify(row, now):
    title, body, url, stamp = row
    title, body = clean(title), clean(body)[:600]
    text = title + ' ' + body
    if not (url and urlsplit(url).scheme in ('http', 'https') and 0 <= now-stamp <= 7*86400 and AI.search(text) and OFFER.search(text) and not BAD.search(text)):
        return None
    key = ' '.join(re.findall(r'\w+', title.rsplit(' - ', 1)[0].casefold())) or url
    return key, url, title[:350], body[:400], stamp


def scan(db):
    jobs = sources()
    ok = total = 0
    before = db.total_changes
    with futures.ThreadPoolExecutor(max_workers=6) as pool:
        for job in futures.as_completed([pool.submit(read, s) for s in jobs]):
            try:
                rows = job.result()
                ok += 1
                total += len(rows)
                for row in rows:
                    offer = qualify(row, time.time())
                    if offer:
                        db.execute('INSERT OR IGNORE INTO deals(k,url,title,body,stamp) VALUES(?,?,?,?,?)', offer)
            except Exception as e:
                print('Источник пропущен:', type(e).__name__)
    db.commit()
    print(f'Поиск: {ok}/{len(jobs)} запросов, {total} публикаций, новых находок: {db.total_changes-before}', flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--scan', action='store_true')
    args = parser.parse_args()
    db = sqlite3.connect(ROOT / 'radar.sqlite3')
    db.execute('CREATE TABLE IF NOT EXISTS deals(k TEXT PRIMARY KEY,url TEXT UNIQUE,title TEXT,body TEXT,stamp REAL,sent INTEGER DEFAULT 0)')
    db.execute('CREATE TABLE IF NOT EXISTS owners(bot TEXT PRIMARY KEY,chat INTEGER)')
    if args.scan:
        scan(db)
        return
    token = os.getenv('TELEGRAM_BOT_TOKEN') or getpass.getpass('Токен от @BotFather (ввод скрыт): ').strip()
    if not re.fullmatch(r'\d+:[\w-]+', token):
        raise SystemExit('Неверный формат токена.')

    def tg(method, **params):
        return json.loads(request(f'https://api.telegram.org/bot{token}/{method}', params))['result']

    me = tg('getMe')
    owner = db.execute('SELECT chat FROM owners WHERE bot=?', (str(me['id']),)).fetchone()
    if not owner:
        code = secrets.token_hex(5)
        print(f"Отправь @{me['username']} в личку: /start {code}", flush=True)
        offset = 0
        while not owner:
            try:
                for u in tg('getUpdates', offset=offset, timeout=10):
                    offset = u['update_id'] + 1
                    m = u.get('message', {})
                    if m.get('text') == '/start '+code and m['chat']['type'] == 'private':
                        owner = (m['chat']['id'],)
                        db.execute('INSERT INTO owners VALUES(?,?)', (str(me['id']), owner[0]))
                        db.commit()
                        break
            except OSError:
                time.sleep(5)
    chat = owner[0]
    tg('sendMessage', chat_id=chat, text='Поиск акций включён. Новые находки придут сюда.')
    while True:
        scan(db)
        for k, url, title, body in db.execute('SELECT k,url,title,body FROM deals WHERE sent=0 AND stamp>? ORDER BY stamp DESC LIMIT 30', (time.time()-7*86400,)).fetchall():
            try:
                tg('sendMessage', chat_id=chat, text=f'{title}\n{body}\n\nИсточник: {url}\nУсловия по публикации, активация не проверена.', disable_web_page_preview='true')
            except OSError as e:
                print('Доставка отложена:', type(e).__name__)
                break
            db.execute('UPDATE deals SET sent=1 WHERE k=?', (k,))
            db.commit()
            time.sleep(1.1)
        time.sleep(900)


if __name__ == '__main__':
    main()