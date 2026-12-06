"""Public launch feeds, a rotating provider watchlist and dated search results."""
import concurrent.futures as cf
import datetime as dt
import email.utils
import json
import ipaddress
import re
import socket
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen, build_opener, HTTPRedirectHandler

from bot import clean

ROOT = Path(__file__).resolve().parent
TERMS = {}
FEEDS = [
    'https://www.producthunt.com/feed', 'https://hnrss.org/show',
    'https://lobste.rs/t/ai.rss', 'https://huggingface.co/blog/feed.xml',
    'https://blog.cloudflare.com/rss/', 'https://vercel.com/atom', 'https://blog.replit.com/feed.xml',
    *['https://dev.to/feed/tag/'+t for t in ('ai','llm','api','opensource','showdev','machinelearning','generativeai')],
    *['https://habr.com/ru/rss/hubs/'+t+'/articles/?fl=ru' for t in ('artificial_intelligence','api','startups','machine_learning')],
]
SEARCH = ['API credits','inference credits','API gateway launch','LLM gateway','OpenAI compatible','model router','free inference','AI launch credits','free API trial','API бонус','бесплатные токены','LLM API']


def fetch(url, limit=4_000_000):
    with urlopen(Request(url,headers={'User-Agent':'AI-Deal-Radar/3.0'}),timeout=10) as r:
        raw=r.read(limit+1)
        if len(raw)>limit: raise ValueError('response too large')
        return raw


def hostname(url):
    try:
        u=urlsplit(url or '')
        return u.hostname if u.scheme=='https' and not u.username and not u.password else None
    except ValueError: return None


def parse_feed(raw,now):
    root=ET.fromstring(raw)
    if root.tag.rsplit('}',1)[-1] not in ('rss','feed','RDF'): raise ValueError('not a feed')
    rows=[]
    for item in root.iter():
        if item.tag.rsplit('}',1)[-1] not in ('item','entry'): continue
        fields={}; link=None
        for child in item:
            key=child.tag.rsplit('}',1)[-1]; text=''.join(child.itertext()).strip()
            if key=='link' and child.get('rel','alternate')=='alternate': link=child.get('href') or text
            fields[key]=text
        # An Atom edit date does not establish when the announcement was published.
        date=fields.get('published') or fields.get('pubDate') or fields.get('date')
        if not date or not hostname(link):continue
        try:
            try: stamp=dt.datetime.fromisoformat(date.replace('Z','+00:00')).timestamp()
            except ValueError:stamp=email.utils.parsedate_to_datetime(date).timestamp()
        except (ValueError,TypeError,OverflowError):continue
        if 0<=now-stamp<=259200:
            text=clean(fields.get('title',''))+'. '+clean(fields.get('content') or fields.get('encoded') or fields.get('description') or fields.get('summary',''))[:12000]
            rows.append((text,stamp,link,hostname(link)))
    return rows


def provider_batch(names,now,width=12):
    if not names:return []
    start=((int(now)//900)*width)%len(names)
    return [names[(start+i)%len(names)] for i in range(min(width,len(names)))]


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args):return None


def evidence(url, anchors=None):
    host=hostname(url)
    if not host or urlsplit(url).port not in (443,None):return ''
    addresses=socket.getaddrinfo(host,443,type=socket.SOCK_STREAM)
    if not addresses or not all(ipaddress.ip_address(a[4][0]).is_global for a in addresses):return ''
    from offers import Text
    with build_opener(NoRedirect()).open(Request(url,headers={'User-Agent':'AI-Deal-Radar/3.0'}),timeout=6) as r:
        if r.headers.get_content_type()!='text/html':return ''
        class Reader(Text):
            def handle_starttag(self,tag,attrs):
                super().handle_starttag(tag,attrs)
                if anchors is not None and tag=='a' and not self.hidden:
                    from urllib.parse import urljoin
                    href=dict(attrs).get('href')
                    if href:anchors.add(urljoin(url,href))
        parser=Reader();parser.feed(r.read(2_000_000).decode('utf8','replace'));return ' '.join(' '.join(parser.words).split())


def crosscheck(rows,now):
    from frontier import BENEFIT,LAUNCH,BLOCK,MODELS,card
    found=[]; memo={}
    for text,stamp,link,site in rows:
        if not 0<=now-stamp<=259200 or BLOCK.search(text) or not LAUNCH.search(text):continue
        b=BENEFIT.search(text)
        if not b:continue
        for host,url in TERMS.items():
            # Only follow a known provider explicitly linked or named as the submitter's website.
            if site!=host and hostname(link)!=host and not re.search(r'https://'+re.escape(host)+r'(?:[/\s]|$)',text,re.I):continue
            if url not in memo:
                if len(memo)>=12:continue
                try:memo[url]=evidence(url)
                except (OSError,ValueError):memo[url]=''
            for sentence in re.split(r'(?<=[.!?])\s+',memo[url]):
                if len(sentence)>420 or BLOCK.search(sentence) or not MODELS.search(sentence):continue
                if not re.search(r'(?:free|trial|signup|launch|promotional) credits (?:can be used (?:on|for)|apply to|cover|are valid for|are redeemable for)',sentence,re.I):continue
                if b.group().lower() not in memo[url].lower():continue
                m=MODELS.search(sentence); c=card('Launch offer: '+b.group()+' for '+m.group(),stamp,now,link,host)
                if c:
                    c['conditions']+=' Условия бонуса: '+url
                    found.append(c);break
    print('Second-source pages inspected:',len(memo))
    return found


def gather(now):
    state=ROOT/'providers.json'
    providers=json.loads(state.read_text(encoding='utf8')) if state.exists() else {}
    try:
        directory=json.loads(fetch('https://models.dev/api.json',20_000_000))
        latest={k:hostname(v.get('doc')) or hostname(v.get('api')) for k,v in directory.items() if isinstance(v,dict) and re.fullmatch(r'[\w.-]{2,80}',k)}
        latest={k:v for k,v in latest.items() if v and re.fullmatch(r'[a-z0-9.-]+',v)}
        TERMS.clear()
        for v in directory.values():
            doc=v.get('doc') if isinstance(v,dict) else None
            if hostname(doc):
                TERMS[hostname(doc)]=doc
                if hostname(v.get('api')):TERMS[hostname(v['api'])]=doc
        if latest:
            providers=latest; state.write_text(json.dumps(providers,sort_keys=True,indent=2)+'\n',encoding='utf8')
    except (OSError,ValueError):print('Provider directory unavailable; using saved watchlist')
    from expansion import load_state
    additional=load_state()
    batch=provider_batch(sorted(set(providers)|set(additional['litellm'])|set(additional['packages'])),now,24)
    def hn(term):
        p=urlencode(dict(query=term,tags='story',numericFilters='created_at_i>'+str(int(now)-259200),hitsPerPage=100))
        data=json.loads(fetch('https://hn.algolia.com/api/v1/search_by_date?'+p)); rows=[]
        for h in data['hits']:
            key=str(h.get('objectID','')); site=hostname(h.get('url'))
            if key.isdigit(): rows.append((clean(h.get('title'))+'. '+clean(h.get('story_text')),h['created_at_i'],'https://news.ycombinator.com/item?id='+key,site or 'Hacker News'))
        return rows
    work=[('feed',lambda u=u:parse_feed(fetch(u),now)) for u in FEEDS]
    work += [('search',lambda t=t:hn(t)) for t in dict.fromkeys(SEARCH+['赠送额度','限时免费','免费 API','бонус на баланс','стартовые кредиты']+batch)]
    results={}; successes={'feed':0,'search':0}
    with cf.ThreadPoolExecutor(8) as pool:
        pending={pool.submit(fn):kind for kind,fn in work}
        for future in cf.as_completed(pending):
            try: rows=future.result()
            except (OSError,ValueError,KeyError,ET.ParseError): continue
            successes[pending[future]]+=1
            for row in rows:
                if 0<=now-row[1]<=259200:results[row[2]]=row
    print('Expanded discovery: providers=%d rotation=%d feeds=%d/%d searches=%d/%d fresh_unique=%d'%(len(providers),len(batch),successes['feed'],len(FEEDS),successes['search'],len(work)-len(FEEDS),len(results)))
    return list(results.values())