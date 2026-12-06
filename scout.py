"""Discover service links independently of a recent launch; verify evergreen terms."""
import concurrent.futures as cf
import json
import re
from urllib.parse import urlsplit
from urllib.parse import urlencode

from discovery import ROOT, evidence, fetch, hostname

LISTS = ['cheahjs/free-llm-api-resources','zukixa/cool-ai-stuff','f/awesome-chatgpt-prompts','LiLittleCat/awesome-free-chatgpt','aishwaryanr/awesome-generative-ai-guide','ai-boost/awesome-ai-tools','public-apis/public-apis']
LINK=re.compile(r'https://[A-Za-z0-9.-]+(?:/[^\s<>\[\]()"`]*)?')
SIGNAL=re.compile(r'(?i)\b(?:llms?|chatbots?|opus|astra|inference|ai (?:chat|model|builder)|language models?|free (?:api|credits)|model gateway|ai gateway|chatgpt|claude)\b|нейросет|токен|大模型')
IGNORE={'github.com','raw.githubusercontent.com','githubusercontent.com','shields.io','youtube.com','youtu.be','arxiv.org','x.com','twitter.com','linkedin.com','discord.gg','discord.com','news.ycombinator.com','producthunt.com','pypi.org','imgur.com','medium.com','wikipedia.org'}


def links(text):
    for line in text.splitlines():
        if not SIGNAL.search(line):continue
        for match in LINK.finditer(line):
            u=match.group().rstrip('.,;:');h=hostname(u)
            if not h or any(h==d or h.endswith('.'+d) for d in IGNORE):continue
            if h=='t.me':
                m=re.fullmatch(r'/([a-zA-Z0-9_]{3,29}bot)/?',urlsplit(u).path,re.I)
                if m:yield 't.me/'+m[1].lower()
            elif '.' in h and re.fullmatch('[a-z0-9.-]+',h) and not re.search(r'\.(?:png|jpg|svg|gif|pdf)$',urlsplit(u).path,re.I):yield h


def plan_cards(pages,k,now):
    from frontier import card, MODELS, BLOCK
    found={}
    for u,t in pages.items():
        if not re.search(r'/pric(?:e|es|ing)|/plans',urlsplit(u).path,re.I):continue
        for head in re.finditer(r'(?i)\bfree(?: plan| tier)?\s+\$0\b',t):
            block=re.split(r'(?i)\b(?:team|enterprise|pro|business|starter)\s+(?:plan\s+)?\$\s*\d',t[head.start():head.start()+550],1)[0]
            if BLOCK.search(block) or not re.search(r'(?i)\b(?:every model|all (?:available )?models)\b',block):continue
            money=re.search(r'\$\s*(\d+(?:\.\d+)?)\s+(?:in )?credits\b',block,re.I)
            if not money:continue
            for mu,models in pages.items():
                if not re.search(r'/(?:models?|supported-models)(?:[/-]|$)',urlsplit(mu).path,re.I):continue
                for m in MODELS.finditer(models):
                    if BLOCK.search(models[max(0,m.start()-70):m.end()+70]):continue
                    c=card('Launch offer: $'+money[1]+' in free credits for '+m.group(),now,now,u,k)
                    if c:
                        c['model_source']=mu;found[c['id']]=c
    return list(found.values())


def owner(c):
    # Older offers lack 'site'; their domain may carry a www. prefix the site key lacks.
    return c.get('site') or (c.get('domain') or '').removeprefix('www.')

def scout(now,rows):
    from frontier import card,MODELS,BLOCK
    from expansion import language
    path=ROOT/'scout.json'; st=json.loads(path.read_text(encoding='utf8')) if path.exists() else {'sites':{},'offers':{}}
    sites=st['sites']; before=len(sites)
    def add(k,source):
        sites.setdefault(k,{'source':source,'first':int(now),'last':0,'status':'pending'})
    def listing(repo):
        return fetch('https://raw.githubusercontent.com/'+repo+'/HEAD/README.md',3_000_000).decode('utf8','replace')
    with cf.ThreadPoolExecutor(8) as pool:
        tasks={pool.submit(listing,r):r for r in LISTS}; ok=0
        for f in cf.as_completed(tasks):
            try:md=f.result()
            except (OSError,ValueError):continue
            ok+=1
            for k in links(md):add(k,'https://github.com/'+tasks[f])
    npm_before=len(sites); npm_packages=set(); npm_success=0
    for term in ('keywords:ai-sdk-provider','keywords:llm-gateway','keywords:inference-api','keywords:openai-compatible'):
        try:
            data=json.loads(fetch('https://registry.npmjs.org/-/v1/search?'+urlencode({'text':term,'size':100})))
            npm_success+=1
            for row in data['objects']:
                p=row['package']; npm_packages.add(p['name']); urls=p.get('links',{})
                for h in links('LLM '+str(urls.get('homepage',''))):
                    if h not in ('npmjs.com','www.npmjs.com'):add(h,'https://www.npmjs.com/package/'+p['name'])
        except (OSError,ValueError,KeyError):continue
    print('npm queries=%d unique_packages=%d new_sites=%d'%(npm_success,len(npm_packages),len(sites)-npm_before))
    for text,_,url,site in rows:
        for k in links(text):add(k,url.split('?')[0][:300])
        if SIGNAL.search(text) and site and re.fullmatch(r'[a-z0-9.-]+\.[a-z]{2,}',site):
            for k in links('LLM https://'+site):add(k,url.split('?')[0][:300])
    # Machine endpoints often return JSON or 401, not the site's human pricing page.
    aliases_before=len(sites)
    for name in list(sites):
        if re.fullmatch(r'api\.[a-z0-9-]+\.[a-z]{2,}',name):
            add(name[4:],'https://'+name)
            add('www.'+name[4:],'https://'+name)
    print('API website candidates added:',len(sites)-aliases_before)
    def verify(k):
        host=k.split('/')[0];base='https://'+k; seen=False; out=[]; pages={}; more=set()
        queue=[base+s for s in (('',) if host=='t.me' else ('/pricing','','/models'))]; visited=set()
        for u in queue:
            if u in visited or len(visited)>=9:continue
            visited.add(u); anchors=set()
            try:t=language(evidence(u,anchors))
            except (OSError,ValueError):continue
            if len(t)<80:continue
            seen=True;pages[u]=t
            more.update(links(t))
            for a in sorted(anchors):
                parts=urlsplit(a)
                if parts.query or parts.fragment:continue
                if hostname(a)==host and re.search(r'/(?:models?|pricing|plans)(?:/|$)',parts.path) and a not in queue:queue.append(a)
                if hostname(a)=='t.me':more.update(links('LLM '+a))
        out.extend(plan_cards(pages,k,now))
        for u,t in pages.items():
            for part in re.split(r'(?<=[.!?])\s+|[。；;\n]',t):
                if len(part)>1000 or BLOCK.search(part):continue
                c=card('Launch offer: '+part,now,now,u,k)
                if c and not c['expires']:out.append(c)
            # A universal grant can be joined with a model listing only when the
            # grant explicitly covers every model, not just the paid tier.
            for m in re.finditer(r'(?i)(?:free plan|free tier|free credits|signup bonus|free monthly credits)',t):
                seg=t[max(0,m.start()-35):m.end()+200]; seg=re.split(r'(?i)\b(?:pro plan|premium plan|enterprise|paid plan)\b',seg)[0]
                if BLOCK.search(seg) or not re.search(r'(?i)(?:access to|valid for|usable (?:on|with)|redeemable for|apply to|use (?:on|with)) all (?:available )?models',seg):continue
                money=re.search(r'\$(\d+(?:\.\d+)?)\s*(?:in |of )?(?:free |monthly |signup |API )*credits',seg,re.I)
                if not money:continue
                for mu,models in pages.items():
                    if not mu.endswith('/models'):continue
                    for model in MODELS.finditer(models):
                        c=card('Launch offer: $'+money[1]+' in free credits for '+model.group(),now,now,u,k)
                        if c:c['model_source']=mu;out.append(c)
        from eligibility import lead,needs_payment
        for c in out:c['conditions']=k+'. Бонус указан на сайте. Требования к оплате и регистрации не проверены при активации.'
        if not out:
            candidate=lead(pages,k,now)
            if candidate:out.append(candidate)
        for c in out:c['payment_signal']=needs_payment(pages.get(c['url'],''));c['site']=k
        return seen,out,more
    group=sorted(sites,key=lambda k:(sites[k]['last'],k))[:48];read=0
    with cf.ThreadPoolExecutor(14) as p:
        for k,(seen,out,more) in zip(group,p.map(verify,group)):
            sites[k].update(last=int(now),status='offer' if out else 'unconfirmed' if seen else 'unreadable');read+=int(seen)
            for new in more:add(new,'https://'+k)
            for c in out:
                old=st['offers'].get(c['id'],{});c.update(stamp=old.get('stamp',now),checked=now);st['offers'][c['id']]=c
            if seen:
                live={c['id'] for c in out};st['offers']={i:c for i,c in st['offers'].items() if i in live or owner(c)!=k}
    st['offers']={i:c for i,c in st['offers'].items() if now-c['checked']<7*86400}
    path.write_text(json.dumps(st,ensure_ascii=False,sort_keys=True,indent=1)+'\n',encoding='utf8'); print('SCOUT directories=%d sites=%d newly_discovered=%d checked=%d readable=%d offers=%d'%(ok,len(sites),len(sites)-before,len(group),read,len(st['offers'])))
    return list(st['offers'].values())