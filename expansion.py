import concurrent.futures as cf
import datetime as dt
import json
import os
import re
from urllib.parse import urlsplit
from urllib.request import Request,urlopen

from discovery import ROOT, TERMS, evidence, fetch, hostname, parse_feed


LITELLM_EVERY = 6 * 3600

def language(text):
    text=re.sub(r'(?i)не распространяется|не действует|только платн\w*|акция закончилась|不适用|不支持|已结束|仅限付费',' excluded ',text)
    text=re.sub(r'(?i)с сегодняшнего дня|сегодня запускаем|стартовая акция|на старте|今日起|上线福利|限时活动',' starting today ',text)
    text=re.sub(r'(?i)(\d+(?:[.,]\d+)?)\s*(?:\$|доллар\w*)\s+(?:на баланс|бонус\w*|в подарок)',lambda m:' $'+m[1].replace(',','.')+' in free credits ',text)
    text=re.sub(r'(?:注册即送|赠送|赠)\s*(\d+(?:\.\d+)?)\s*美元(?:额度)?',r' $\1 in free credits ',text)
    text=re.sub(r'(?i)(\d+)\s*(?:бесплатных токенов|免费令牌)',r' \1 free tokens ',text)
    text=re.sub(r'(?i)(\d+)\s*(?:дней бесплатно|天免费)',r' \1-day free trial ',text)
    return re.sub(r'([㐀-鿿])(?=[A-Za-z0-9])|(?<=[A-Za-z0-9])([㐀-鿿])',lambda m:(m[1]+' ') if m[1] else (' '+m[2]),text)


def load_state():
    path=ROOT/'watch.json'
    return json.loads(path.read_text(encoding='utf8')) if path.exists() else {'pages':{},'packages':{},'litellm':[],'active':{}}


def extra(now,names):
    from frontier import card,WINDOW
    st=load_state(); rows=[]; counts={}; new_cards=[]
    def batch(fn,jobs):
        out=[]
        with cf.ThreadPoolExecutor(8) as pool:
            tasks={pool.submit(fn,j):j for j in jobs}
            for f in cf.as_completed(tasks):
                try: out.append((tasks[f],f.result()))
                except (OSError,ValueError,TypeError,KeyError):pass
        return out
    if now-st.get('litellm_at',0)>=LITELLM_EVERY or not st['litellm']:
        try:
            data=json.loads(fetch('https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json',24000000))
            st['litellm']=sorted({v['litellm_provider'] for v in data.values() if isinstance(v,dict) and re.fullmatch(r'[\w.-]{2,64}',str(v.get('litellm_provider','')))})
            st['litellm_at']=int(now)
        except (OSError,ValueError):counts['litellm_failed']=1
    else:counts['litellm_cached']=1
    counts['litellm_provider_ids']=len(st['litellm'])
    import xml.etree.ElementTree as ET
    try:
        items=parse_feed(fetch('https://pypi.org/rss/packages.xml'),now)
        pkgs=[urlsplit(x[2]).path.strip('/').split('/')[-1] for x in items if hostname(x[2])=='pypi.org']; counts['pypi_listed']=len(pkgs)
        def metadata(n):
            if not re.fullmatch(r'[\w.-]{1,160}',n):raise ValueError()
            i=json.loads(fetch(f'https://pypi.org/pypi/{n}/json'))['info']; desc=(i.get('summary') or '')+' '+(i.get('description') or '')[:2400]
            if not re.search(r'(?i)\b(?:llm|language models?|inference api|model gateway|openai.compatible)\b',desc):return None
            for u in (i.get('project_urls') or {}).values():
                h=hostname(u)
                if h and h not in ('github.com','pypi.org','gitlab.com') and re.fullmatch('[a-z0-9.-]+',h):return h
        for n,h in batch(metadata,pkgs[:80]):
            if h:st['packages'][n]=h
    except (ET.ParseError,OSError,ValueError):counts['pypi_failed']=1
    token=os.environ.get('DISCUSSIONS_TOKEN'); counts['discussion_repos']=0
    if token:
        projects=list(dict.fromkeys(['BerriAI/litellm','open-webui/open-webui','langgenius/dify','anomalyco/opencode']+list(names)))
        # One read-only GraphQL request, using the job token only at GitHub.
        query='{'+ ' '.join('r%d:repository(owner:%s,name:%s){discussions(first:8,orderBy:{field:CREATED_AT,direction:DESC}){nodes{title bodyText url createdAt authorAssociation category{slug}}}}'%(n,*map(json.dumps,repo.split('/'))) for n,repo in enumerate(projects[:28]))+'}'
        req=Request('https://api.github.com/graphql',data=json.dumps({'query':query}).encode(),headers={'Authorization':'Bearer '+token,'User-Agent':'ai-deal-radar','Content-Type':'application/json'})
        try:
            with urlopen(req,timeout=15) as r:data=json.load(r)
            if data.get('errors'): counts['discussion_api_errors']=len(data['errors'])
            for repo in (data.get('data') or {}).values():
                if not repo or not repo.get('discussions'):continue
                counts['discussion_repos']+=1
                for x in repo['discussions']['nodes']:
                    if not ('announcement' in x['category']['slug'] or x['authorAssociation'] in ('OWNER','MEMBER','COLLABORATOR')):continue
                    stamp=dt.datetime.fromisoformat(x['createdAt'].replace('Z','+00:00')).timestamp()
                    if 0<=now-stamp<=WINDOW:rows.append((x['title']+'. '+x['bodyText'][:10000],stamp,x['url'],urlsplit(x['url']).path.split('/discussions')[0].strip('/')))
        except (ValueError,OSError):counts['discussion_failed']=1
    counts['discussion_recent']=len(rows)
    docs={u for u in TERMS.values() if hostname(u) and not urlsplit(u).query and len(u)<320}
    hosts={hostname(u) for u in docs}|set(st['packages'].values()); hosts.discard(None)
    urls=sorted(docs|{'https://'+h+p for h in hosts for p in ('/pricing','/models')})
    cursor=st.get('cursor',0); group=[urls[(cursor+n)%len(urls)] for n in range(min(48,len(urls)))]
    st['cursor']=(cursor+len(group))%max(1,len(urls)); counts['page_targets']=len(urls)
    def snapshot(url):
        txt=evidence(url)
        if len(txt)<100:raise ValueError()
        normalized=language(txt); relevant={}
        for part in re.split(r'(?<=[.!?])\s+|[。；;\n]',normalized):
            if len(part)>900:continue
            c=card('Launch offer: '+part,now,now,url,hostname(url))
            if c:relevant[c['id']]=c
        return relevant
    scans=batch(snapshot,group);counts['pages_read']=len(scans);counts['baselines']=0
    for url,hits in scans:
        old=st['pages'].get(url)
        if old is None:counts['baselines']+=1
        elif now-old['at']<=WINDOW:
            for k in hits.keys()-set(old['ids']):
                c=hits[k]; c['conditions']=f'{hostname(url)}. Изменение замечено за последние 72 часа; дата запуска акции не объявлена. Активация не проверена.'; st['active'][k]=c
        for k in (old or {}).get('ids',[]):
            if k not in hits:st['active'].pop(k,None)
        st['pages'][url]={'at':int(now),'ids':sorted(hits)}
    st['active']={k:c for k,c in st['active'].items() if now-c['stamp']<=WINDOW and (not c['expires'] or c['expires']>now)}
    (ROOT/'watch.json').write_text(json.dumps(st,sort_keys=True,ensure_ascii=False)+'\n',encoding='utf8');counts['package_hosts']=len(set(st['packages'].values()))
    print('Additional sources:',json.dumps(counts,sort_keys=True));return rows,list(st['active'].values())