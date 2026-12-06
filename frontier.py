import concurrent.futures as futures
import datetime as dt
import hashlib
import json
import re
from urllib.parse import urlencode, urlsplit

from bot import clean, request

WINDOW = 3 * 86400
MODELS = re.compile(r'\b(?:(?:claude[ -])?(opus|astra)[ -]+(\d{1,2})[.\-](\d{1,2})(?![\d%])|gpt[ -](\d{1,2})[.\-](\d{1,2})[ -]+(astra|opus))\b', re.I)
BENEFIT = re.compile(r'\$(\d+(?:\.\d{1,2})?)\s+(?:(?:in |of )?(?:free|trial|bonus|promo(?:tional)?)\s+(?:api )?credits?|in credits for free)|\b(\d+)\s*[- ]days?\s+(?:free(?: trial)?|trial at no cost)|\b([\d,]+(?:\.\d+)?\s*[kKmM]?)\s+free (tokens?|requests?|messages?)\b', re.I)
LAUNCH = re.compile(r"\b(?:we(?:['’]re| are) (?:launching|offering|giving)|we(?:['’]ve| have)? (?:just )?(?:launched|started|introduced)|launch (?:promo|offer|bonus)|starting today|for the next \d+ days|limited.time (?:launch|offer|promotion))\b", re.I)
BLOCK = re.compile(r'\b(?:not (?:eligible|included|available)|exclud\w*|except|expired|ended|paid.only|requires? (?:a )?(?:deposit|purchase)|giveaway contest|sweepstakes|not applicable|last year|last month)\b', re.I)


def card(text, stamp, now, url, site):
    from expansion import language
    text=language(text)
    text=text.translate(str.maketrans({'‑':'-','–':'-','‐':'-','’':"'"}))
    if not 0 <= now-stamp <= WINDOW or not LAUNCH.search(text) or BLOCK.search(text):
        return None
    for sentence in re.split(r'(?<=[.!?])\s+|[;\n]', text):
        for m in MODELS.finditer(sentence):
            family=(m[1] or m[6]).lower(); ver=(int(m[2] or m[4]),int(m[3] or m[5]))
            if ver < ((5,5) if family=='opus' else (6,2)):
                continue
            b=BENEFIT.search(sentence)
            duration=re.search(r'\bfree for (?:the next )?(\d{1,3})\s*(hours?|days?)\b',sentence,re.I)
            if not b and not duration:
                continue
            hit=b or duration
            if abs(hit.start()-m.start())>160:
                continue
            between=sentence[min(m.end(),hit.end()):max(m.start(),hit.start())]
            if re.search(r'\b(?:separately|however|but|sonnet|haiku|sol|compare|versus|instead)\b',between,re.I):
                continue
            version='.'.join(map(str,ver))
            model='Claude Opus '+version if family=='opus' else 'GPT-'+version+' Astra'
            kind='trial' if not b or b[2] else 'credits'
            value=('Бесплатный доступ: '+duration[1]+(' ч.' if duration[2].startswith('hour') else ' дн.') if not b else b[1]+' $ бесплатных кредитов' if b[1] else 'Бесплатный доступ: '+b[2]+' дн.' if b[2] else b[3]+' '+('бесплатных токенов' if b[4].lower().startswith('token') else 'бесплатных запросов'))
            end=int(stamp)+int(duration[1])*(3600 if duration[2].lower().startswith('hour') else 86400) if duration else None
            if end and end<=now:
                continue
            uid=hashlib.sha256(f'{site}|{model}|{value}'.encode()).hexdigest()
            date=dt.datetime.fromtimestamp(stamp,dt.timezone.utc).strftime('%d.%m.%Y')
            return dict(id=uid,product=model,benefit=value,kind=kind,conditions=f'{site}. Объявление от {date}. Активация не проверена; условия карты и списаний см. в источнике.',url=url,domain=urlsplit(url).hostname,stamp=int(stamp),expires=end)


def api(base,**params):
    return json.loads(request(base+'?'+urlencode(params)))


def collect(now):
    jobs=[]
    def hn(family):
        data=api('https://hn.algolia.com/api/v1/search_by_date',query=family,tags='show_hn',numericFilters='created_at_i>'+str(now-WINDOW),hitsPerPage=100)
        out=[]
        for h in data['hits']:
            domain=urlsplit(h.get('url') or '').hostname
            if domain and str(h['objectID']).isdigit():
                out.append((clean(h.get('title'))+'. '+clean(h.get('story_text')),h['created_at_i'],'https://news.ycombinator.com/item?id='+str(h['objectID']),domain))
        return out
    def repos(term):
        since=dt.datetime.fromtimestamp(now-WINDOW,dt.timezone.utc).date().isoformat()
        data=api('https://api.github.com/search/repositories',q=f'{term} in:description,readme pushed:>={since} fork:false',sort='updated',per_page=12)
        return [i['full_name'] for i in data['items'] if re.fullmatch(r'[\w.-]+/[\w.-]+',i['full_name'])]
    def releases(name):
        out=[]
        for r in api('https://api.github.com/repos/'+name+'/releases',per_page=3):
            if not r.get('published_at') or r.get('draft') or not r['html_url'].startswith('https://github.com/'+name+'/releases/tag/'):
                continue
            stamp=dt.datetime.fromisoformat(r['published_at'].replace('Z','+00:00')).timestamp()
            out.append((clean(r['name'])+'. '+clean(r['body']),stamp,r['html_url'],name))
        return out
    def result(f):
        try: return f.result()
        except (OSError,ValueError,KeyError,TypeError): return []
    with futures.ThreadPoolExecutor(5) as pool:
        hn_jobs=[pool.submit(hn,k) for k in ('Opus','Astra')]
        search=[pool.submit(repos,k) for k in ('"Opus" "credits"','"Astra" "trial"')]
        names=sorted({name for f in search for name in result(f)})
        jobs=hn_jobs+[pool.submit(releases,n) for n in names]
        rows=[r for f in jobs for r in result(f)]
    from discovery import gather, crosscheck
    rows.extend(gather(now))
    from expansion import extra
    announcements, changes=extra(now,names)
    rows.extend(announcements)
    from scout import scout
    changes.extend(scout(now,rows))
    cards={c['id']:c for c in crosscheck(rows,now)}
    cards.update({c['id']:c for c in changes})
    for text,stamp,url,site in rows:
        c=card(text,stamp,now,url,site)
        if c: cards[c['id']]=c
    print('Dated announcements inspected:',len(rows),'repositories:',len(names))
    return sorted(cards.values(),key=lambda c:-c['stamp'])