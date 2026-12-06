import concurrent.futures as futures
import json
import os
import sqlite3
import sys
import re
import time
from pathlib import Path

from bot import request, scan
from offers import PARTNERS, direct_url, feed_card, page, partner_card

ROOT = Path(__file__).resolve().parent
CAT = ROOT / 'docs' / 'catalog.json'
STATE = ROOT / 'digest.json'
SITE = 'https://mishakozlov723-wq.github.io/ai-deal-radar/'
DAY = 86400


def read(path, fallback):
    return json.loads(path.read_text(encoding='utf8')) if path.exists() else fallback


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf8')


def collect():
    now = int(time.time())
    from frontier import collect as frontier_collect
    result = frontier_collect(now)
    from eligibility import reported_paywall, needs_payment
    blocked=read(ROOT/'blocked.json',[])
    result=[c for c in result if c['id'] not in blocked and not reported_paywall(c) and not needs_payment(c.get('conditions',''))]
    sites=read(ROOT/'scout.json',{'sites':{}})['sites']
    checked=sum(s.get('last',0)>=now for s in sites.values())
    write(CAT,dict(version=1,updated_at=now,offers=result,checked_sites=checked))
    print('Targeted catalog cards:',len(result))


def _legacy_collect():
    now = int(time.time())
    old = read(CAT, {'offers': []})
    previous = {c['id']: c for c in old['offers']}
    db = sqlite3.connect(':memory:')
    db.execute('CREATE TABLE deals(k TEXT PRIMARY KEY,url TEXT UNIQUE,title TEXT,body TEXT,stamp REAL,sent INTEGER DEFAULT 0)')
    scan(db)
    jobs = [(s[2],s,None) for s in PARTNERS]
    for row in db.execute('SELECT k,url,title,body,stamp FROM deals ORDER BY stamp DESC LIMIT 100'):
        url = direct_url(row[1])
        if url:
            jobs.append((url,None,row))
    cards = {}
    def check(job):
        url, spec, row = job
        try:
            landing, text = page(url)
            c = partner_card(spec, landing, text, now) if spec else feed_card(row, landing, text)
            return [c] if c else []
        except (OSError, ValueError, TimeoutError):
            return [c for c in previous.values() if c['url'] == url and now-c.get('checked',0)<DAY]
    with futures.ThreadPoolExecutor(8) as pool:
        for group in pool.map(check,jobs):
            for c in group:
                c.setdefault('checked',now)
                c['stamp'] = previous.get(c['id'],c)['stamp']
                cards[c['id']] = c
    result = sorted(cards.values(),key=lambda c:(-c['stamp'],c['product']))
    write(CAT,dict(version=1,updated_at=now,offers=result))
    print('Catalog cards:',len(result))


def select(cards, state, now):
    if now-state.get('last',0)<DAY:
        return []
    return [c for c in cards if c['id'] not in state.get('sent',{}) and (not c['expires'] or c['expires']>now)][:3]


def telegram(method, **args):
    token = os.environ['TELEGRAM_BOT_TOKEN']
    try:
        data = json.loads(request('https://api.telegram.org/bot'+token+'/'+method,args))
        if not data.get('ok'):
            raise ValueError()
        return data['result']
    except Exception:
        raise SystemExit('Telegram API failed: '+method) from None


def menu():
    chat = os.environ['RADAR_CHAT_ID']
    button = dict(type='web_app',text='Каталог',web_app={'url':SITE})
    if telegram('getChatMenuButton',chat_id=chat) != button:
        telegram('setChatMenuButton',chat_id=chat,menu_button=json.dumps(button,ensure_ascii=False))
    actual = telegram('getChatMenuButton',chat_id=chat)
    if actual.get('web_app',{}).get('url')!=SITE or actual.get('text')!='Каталог':
        raise SystemExit('Menu verification failed')
    print('Russian catalog menu verified')


def report_id(message, owner, known):
    chat=message.get('chat',{})
    if chat.get('type')!='private' or str(chat.get('id'))!=owner or str(message.get('from',{}).get('id'))!=owner:return None
    m=re.fullmatch(r'/start bad_([a-f0-9]{32})',message.get('text',''))
    matches=[k for k in known if m and k.startswith(m[1])]
    return matches[0] if len(matches)==1 else None


def reports():
    chat=os.environ['RADAR_CHAT_ID']; blocked=set(read(ROOT/'blocked.json',[])); known=set(read(STATE,{}).get('sent',{}))|{x['id'] for x in read(CAT,{'offers':[]})['offers']}|blocked
    updates=telegram('getUpdates',limit=100,timeout=0)
    for update in updates:
        key=report_id(update.get('message',{}),chat,known)
        if key and key not in blocked:
            blocked.add(key);write(ROOT/'blocked.json',sorted(blocked))
            telegram('sendMessage',chat_id=chat,text='Принято. Убираю эту акцию из каталога и рассылки. Другие предложения сервиса останутся.',disable_notification='true')
    if updates:telegram('getUpdates',offset=updates[-1]['update_id']+1,timeout=0,limit=1)
    print('Owner feedback checked')


def notify():
    now = int(time.time())
    state = read(STATE,{'last':0,'sent':{}})
    cards = select(read(CAT,{'offers':[]})['offers'],state,now)
    if not cards:
        print('Digest skipped: no new offers or within 24 hours')
        return
    lines = ['Впервые в подборке: бесплатный доступ к ИИ']
    for c in cards:
        lines.append(c['product']+': '+c['benefit']+'.\n'+c['conditions'])
    keyboard = {'inline_keyboard':[[{'text':'Открыть каталог','web_app':{'url':SITE}}]]}
    telegram('sendMessage',chat_id=os.environ['RADAR_CHAT_ID'],text='\n\n'.join(lines),reply_markup=json.dumps(keyboard,ensure_ascii=False),disable_notification='true')
    state['last'] = int(time.time())
    state['sent'].update({c['id']:state['last'] for c in cards})
    write(STATE,state)
    print('One silent digest delivered:',len(cards),'offers')


def status_message():
    data=read(CAT,{'offers':[]})
    count=len(data['offers'])
    text=f'Последняя проверка: предложений в каталоге — {count}.' if count else 'Каталог пока пуст. Последняя проверка не подтвердила бесплатный доступ к выбранным моделям. Это не значит, что таких способов нет.'
    chat=os.environ['RADAR_CHAT_ID']
    keyboard={'inline_keyboard':[[{'text':'Открыть каталог','web_app':{'url':SITE}}]]}
    msg=telegram('sendMessage',chat_id=chat,text=text,reply_markup=json.dumps(keyboard),disable_notification='true')
    if str(msg['chat']['id'])!=chat:raise SystemExit('Recipient mismatch')
    print('Status button delivered to paired chat')


if __name__=='__main__':
    {'collect':collect,'menu':menu,'notify':notify,'status':status_message,'reports':reports}[sys.argv[1]]()