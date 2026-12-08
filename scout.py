"""Discover AI service sites from curated lists, npm and fresh posts; read their
pricing/models/promo pages and keep the offers found there.

Fixes vs. the old version: no generic "site mentions a free trial" cards, junk and
truncated hostnames are rejected, source links keep their query (HN item id),
repeatedly unreadable sites back off, and the site list is bounded.
"""
import concurrent.futures as cf
import json
import re
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from net import fetch, hostname, page

ROOT = Path(__file__).resolve().parent
VERSION = 2
SITES_PER_RUN = 60
MAX_SITES = 2500
KEEP = 7 * 86400

LISTS = ['cheahjs/free-llm-api-resources', 'zukixa/cool-ai-stuff', 'LiLittleCat/awesome-free-chatgpt',
         'aishwaryanr/awesome-generative-ai-guide', 'ai-boost/awesome-ai-tools', 'public-apis/public-apis']
LINK = re.compile(r'https://[A-Za-z0-9.-]+(?:/[^\s<>\[\]()"`\']*)?')
SIGNAL = re.compile(r'(?i)\b(?:llms?|chatbots?|opus|astra|claude|chatgpt|gpt|inference|ai (?:chat|model|api|gateway|builder)|language models?|free (?:api|credits|tokens)|model (?:gateway|router)|openai[\s-]compatible|api credits)\b|нейросет|токен|大模型')
IGNORE = {'github.com', 'githubusercontent.com', 'github.io', 'githubassets.com', 'shields.io', 'youtube.com', 'youtu.be', 'arxiv.org',
          'x.com', 'twitter.com', 'linkedin.com', 'discord.gg', 'discord.com', 'news.ycombinator.com', 'producthunt.com', 'pypi.org',
          'npmjs.com', 'imgur.com', 'medium.com', 'wikipedia.org', 'reddit.com', 'facebook.com', 'instagram.com', 'tiktok.com',
          'google.com', 'apple.com', 'microsoft.com', 'amazon.com', 'slack.com', 'notion.com', 'notion.site', 'asana.com',
          'monday.com', 'linear.app', 'stripe.com', 'resend.com', 'atlassian.com', 'substack.com', 'dev.to', 'habr.com',
          'gitlab.com', 'vercel.app', 'netlify.app', 'pages.dev', 'workers.dev', 'onrender.com', 'herokuapp.com',
          'star-history.com', 'contrib.rocks', 'gumroad.com', 'leanpub.com', 'maven.com', 'duckduckgo.com', 'readthedocs.io',
          'rtfd.io', 'example.com', 'example.org', 'example.net', 'localhost', 'wikimedia.org', 'archive.org', 'telegram.org'}
BAD_TLD = {'service', 'local', 'internal', 'test', 'invalid', 'localhost', 'example', 'lan', 'home', 'corp', 'svc', 'js', 'ts', 'py',
           'md', 'json', 'html', 'php', 'png', 'jpg', 'svg', 'gif', 'pdf', 'zip'}
PATHS = re.compile(r'/(?:models?|pricing|plans|promo\w*|offers?|free|credits|bonus|deals?)(?:/|$)', re.I)


def valid_host(h):
    if not h or len(h) > 80 or '..' in h or not re.fullmatch(r'[a-z0-9.-]+', h) or h.startswith(('-', '.')):
        return False
    labels = h.split('.')
    if len(labels) < 2 or not re.fullmatch(r'[a-z]{2,18}', labels[-1]) or labels[-1] in BAD_TLD:
        return False
    if any(not l or len(l) > 63 for l in labels) or 'example' in labels:
        return False
    return not any(h == d or h.endswith('.' + d) for d in IGNORE)


def links(text):
    for line in text.splitlines():
        if not SIGNAL.search(line):
            continue
        for match in LINK.finditer(line):
            if match.end() >= len(line) and len(line) > 400:
                continue  # probably cut mid-URL by a length limit
            u = match.group().rstrip('.,;:!?')
            h = hostname(u)
            if h == 't.me':
                m = re.fullmatch(r'/([a-zA-Z0-9_]{3,29}bot)/?', urlsplit(u).path, re.I)
                if m:
                    yield 't.me/' + m[1].lower()
            elif valid_host(h) and not re.search(r'\.(?:png|jpe?g|svg|gif|pdf|zip|mp4)$', urlsplit(u).path, re.I):
                yield h.removeprefix('www.')


def owner(c):
    # Older offers lack 'site'; their domain may carry a www. prefix the site key lacks.
    return c.get('site') or (c.get('domain') or '').removeprefix('www.')


def load(path):
    st = json.loads(path.read_text(encoding='utf8')) if path.exists() else {}
    sites = {k: v for k, v in st.get('sites', {}).items() if k.startswith('t.me/') or valid_host(k)}
    if st.get('version') != VERSION:
        st = {'version': VERSION, 'sites': sites, 'offers': {}}
    st['sites'] = sites
    st.setdefault('offers', {})
    return st


def verify(k, now):
    from detect import find_site
    host = k.split('/')[0]
    base = 'https://' + k
    queue = [base] if host == 't.me' else [base + '/pricing', base, base + '/models']
    pages, more, visited = {}, set(), set()
    for u in queue:
        if u in visited or len(visited) >= 8:
            continue
        visited.add(u)
        anchors = set()
        try:
            t = page(u, anchors)
        except (OSError, ValueError, UnicodeError):
            continue
        if len(t) < 80:
            continue
        pages[u] = t
        more.update(links(t))
        for a in sorted(anchors):
            parts = urlsplit(a)
            if parts.query or parts.fragment:
                continue
            if hostname(a) in (host, 'www.' + host) and PATHS.search(parts.path) and a not in queue:
                queue.append(a)
            if hostname(a) == 't.me':
                more.update(links('LLM ' + a))
    cards = find_site(pages, k, now) if pages else []
    for c in cards:
        c['site'] = k
    return bool(pages), cards, more


def scout(now, rows):
    path = ROOT / 'scout.json'
    st = load(path)
    sites = st['sites']
    before = len(sites)

    def add(k, source):
        if k not in sites:
            sites[k] = {'source': source[:300], 'first': int(now), 'last': 0, 'status': 'pending', 'fails': 0}

    def listing(repo):
        return fetch('https://raw.githubusercontent.com/' + repo + '/HEAD/README.md', 3_000_000).decode('utf8', 'replace')

    ok = 0
    with cf.ThreadPoolExecutor(6) as pool:
        tasks = {pool.submit(listing, r): r for r in LISTS}
        for f in cf.as_completed(tasks):
            try:
                md = f.result()
            except (OSError, ValueError):
                continue
            ok += 1
            for k in links(md):
                add(k, 'https://github.com/' + tasks[f])
    for term in ('keywords:ai-sdk-provider', 'keywords:llm-gateway', 'keywords:inference-api', 'keywords:openai-compatible'):
        try:
            data = json.loads(fetch('https://registry.npmjs.org/-/v1/search?' + urlencode({'text': term, 'size': 100})))
            for row in data['objects']:
                p = row['package']
                for h in links('LLM ' + str(p.get('links', {}).get('homepage', ''))):
                    add(h, 'https://www.npmjs.com/package/' + p['name'])
        except (OSError, ValueError, KeyError):
            continue
    for text, _, url, site in rows:
        for k in links(text):
            add(k, url)
        if site and SIGNAL.search(text) and valid_host(site):
            add(site.removeprefix('www.'), url)
    # API hosts (api.foo.com) rarely serve HTML; their website is usually the bare domain.
    for name in list(sites):
        if re.fullmatch(r'api\.[a-z0-9-]+\.[a-z]{2,}', name) and valid_host(name[4:]):
            add(name[4:], 'https://' + name)

    def due(k):
        s = sites[k]
        backoff = KEEP if s.get('fails', 0) >= 3 else 0
        return now - s.get('last', 0) >= backoff

    group = sorted((k for k in sites if due(k)), key=lambda k: (sites[k]['last'], -sites[k].get('first', 0), k))[:SITES_PER_RUN]
    read = 0
    with cf.ThreadPoolExecutor(14) as p:
        for k, (seen, cards, more) in zip(group, p.map(lambda k: verify(k, now), group)):
            s = sites[k]
            s.update(last=int(now), status='offer' if cards else 'readable' if seen else 'unreadable',
                     fails=0 if seen else s.get('fails', 0) + 1)
            read += int(seen)
            for new in more:
                add(new, 'https://' + k)
            if seen:
                live = {c['id'] for c in cards}
                st['offers'] = {i: c for i, c in st['offers'].items() if i in live or owner(c) != k}
            for c in cards:
                old = st['offers'].get(c['id'], {})
                c['found'] = old.get('found', c['found'])
                c['checked'] = int(now)
                st['offers'][c['id']] = c
    st['offers'] = {i: c for i, c in st['offers'].items()
                    if now - c.get('checked', 0) < KEEP and (not c.get('expires') or c['expires'] > now)}
    if len(sites) > MAX_SITES:  # forget the oldest never-useful sites first
        keep = sorted(sites, key=lambda k: (sites[k]['status'] != 'offer', sites[k].get('fails', 0), -sites[k].get('first', 0)))[:MAX_SITES]
        st['sites'] = sites = {k: sites[k] for k in keep}
    path.write_text(json.dumps(st, ensure_ascii=False, sort_keys=True, indent=1) + '\n', encoding='utf8')
    print('Scout: lists=%d sites=%d new=%d checked=%d readable=%d offers=%d' % (
        ok, len(sites), len(sites) - before, len(group), read, len(st['offers'])))
    return list(st['offers'].values())
