import hashlib
import json
import os
import sqlite3
import time
from pathlib import Path

from bot import request, scan


def main():
    db = sqlite3.connect(':memory:')
    db.execute('CREATE TABLE deals(k TEXT PRIMARY KEY,url TEXT UNIQUE,title TEXT,body TEXT,stamp REAL,sent INTEGER DEFAULT 0)')
    scan(db)
    token, chat = (os.getenv(k) for k in ('TELEGRAM_BOT_TOKEN', 'RADAR_CHAT_ID'))
    if not token or not chat:
        print('Scan only: Telegram is not paired.')
        return
    ledger = Path('sent.json')
    sent = json.loads(ledger.read_text()) if ledger.exists() else {}
    now = time.time()
    sent = {k: v for k, v in sent.items() if now-v < 30*86400}
    for key, url, title, body in db.execute('SELECT k,url,title,body FROM deals ORDER BY stamp DESC LIMIT 30'):
        digest = hashlib.sha256(key.encode()).hexdigest()
        if digest in sent:
            continue
        try:
            reply = json.loads(request(f'https://api.telegram.org/bot{token}/sendMessage', {'chat_id': chat, 'text': f'{title}\n{body}\n\n{url}\nАктивация не проверена.'}))
            if not reply.get('ok'):
                raise ValueError()
        except Exception:
            raise SystemExit('Telegram delivery failed') from None
        sent[digest] = now
        ledger.write_text(json.dumps(sent, sort_keys=True))
        time.sleep(1.1)


if __name__ == '__main__':
    main()