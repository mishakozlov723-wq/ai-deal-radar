"""Discover AI service sites from curated lists, npm, web search and fresh posts; read their
pricing/models/promo pages and keep the offers found there.

Two ways to an offer:
  * the window detector (detect.find_site) for pages that say "free credits for Opus 5.5";
  * the site check (sitecheck.py) for platforms that state the trial on one page and list the
    models on another, often on a help subdomain: the evidence of all pages of the site is
    condensed and read by the LLM as a whole.
Pages that are empty without JavaScript are read through Jina Reader (net.reader).
"""
import concurrent.futures as cf
import json
import re
import threading
from collections import Counter
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit, urlunsplit

from net import fetch, hostname, page, reader

ROOT = Path(__file__).resolve().parent
VERSION = 2
SITES_PER_RUN = 60
MAX_SITES = 2500
MAX_PAGES = 10       # pages read per site
MAX_HINTS = 3        # pages found by search/catalogs, read before guessing
KEEP = 7 * 86400
IDLE_BACKOFF = 3 * 86400  # readable sites with no target models wait 3 days before re-check
STATS = Counter()    # this run, for the summary
_STATS_LOCK = threading.Lock()

LISTS = ['cheahjs/free-llm-api-resources', 'zukixa/cool-ai-stuff',
         'aishwaryanr/awesome-generative-ai-guide', 'ai-boost/awesome-ai-tools']
LINK = re.compile(r'https://[A-Za-z0-9.-]+(?:/[^\s<>\[\]()"`\']*)?')
SIGNAL = re.compile(r'(?i)\b(?:llms?|chatbots?|opus|astra|claude|chatgpt|gpt|inference|ai (?:chat|model|api|gateway|builder)|language models?|free (?:api|credits|tokens)|model (?:gateway|router)|openai[\s-]compatible|api credits)\b|нейросет|токен|大模型')
IGNORE = {'github.com', 'githubusercontent.com', 'github.io', 'githubassets.com', 'shields.io', 'youtube.com', 'youtu.be', 'arxiv.org',
          'x.com', 'twitter.com', 'linkedin.com', 'discord.gg', 'discord.com', 'news.ycombinator.com', 'producthunt.com', 'pypi.org',
          'npmjs.com', 'imgur.com', 'medium.com', 'wikipedia.org', 'reddit.com', 'facebook.com', 'instagram.com', 'tiktok.com',
          'google.com', 'apple.com', 'microsoft.com', 'amazon.com', 'slack.com', 'notion.com', 'notion.site', 'asana.com',
          'monday.com', 'linear.app', 'stripe.com', 'resend.com', 'atlassian.com', 'substack.com', 'dev.to', 'habr.com',
          'gitlab.com', 'vercel.app', 'netlify.app', 'pages.dev', 'workers.dev', 'onrender.com', 'herokuapp.com',
          'star-history.com', 'contrib.rocks', 'gumroad.com', 'leanpub.com', 'maven.com', 'duckduckgo.com', 'readthedocs.io',
          'rtfd.io', 'example.com', 'example.org', 'example.net', 'localhost', 'wikimedia.org', 'archive.org', 'telegram.org',
          'zhihu.com', 'csdn.net', 'juejin.cn', 'cnblogs.com', 'jianshu.com', 'segmentfault.com', 'vc.ru', 'dtf.ru',
          'teletype.in', 'telegra.ph', 'telegraph.ph', 'blogspot.com', 'wordpress.com', 'hashnode.dev', 'hashnode.com',
          'mirror.xyz', 'ghost.io'}
BAD_TLD = {'service', 'local', 'internal', 'test', 'invalid', 'localhost', 'example', 'lan', 'home', 'corp', 'svc', 'js', 'ts', 'py',
           'md', 'json', 'html', 'php', 'png', 'jpg', 'svg', 'gif', 'pdf', 'zip'}
# Pages worth reading: pricing/plans/trial and model lists, in the languages sites use.
PATHS = re.compile(r'(?i)/[^/]*(?:pric|plans?\b|preise|tarif|abo\b|models?\b|modell|модел|模型|价格|free|credits?|bonus|promo|offers?|deals?|trial|kostenlos)[^/]*/?$')
PRICE_PATH = re.compile(r'(?i)pric|preise|tarif|plan|trial|free|kostenlos')
MODEL_PATH = re.compile(r'(?i)models?\b|modell|модел|模型')
# Subdomains that belong to the same product (help center with the model list, the app, docs).
SUBDOMAINS = {'help', 'docs', 'support', 'app', 'platform', 'www', 'chat', 'console', 'blog', 'beta', 'dashboard',
              'studio', 'portal', 'api'}


def valid_host(h):
    if not h or len(h) > 80 or '..' in h or not re.fullmatch(r'[a-z0-9.-]+', h) or h.startswith(('-', '.')):
        return False
    labels = h.split('.')
    if len(labels) < 2 or not re.fullmatch(r'[a-z]{2,18}', labels[-1]) or labels[-1] in BAD_TLD:
        return False
    if any(not l or len(l) > 63 for l in labels) or 'example' in labels:
        return False
    return not any(h == d or h.endswith('.' + d) for d in IGNORE)


def parent(k):
    """help.example.com -> example.com: the product site behind a help/app/api subdomain."""
    labels = k.split('.')
    if len(labels) >= 3 and labels[0] in SUBDOMAINS and valid_host('.'.join(labels[1:])):
        return '.'.join(labels[1:])
    return None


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
    offers = st.get('offers') if isinstance(st.get('offers'), dict) else {}
    st['offers'] = {i: c for i, c in offers.items() if isinstance(c, dict) and (owner(c).startswith('t.me/') or valid_host(owner(c)))}
    return st


def next_pages(anchors, k):
    """Links of one site worth reading, pricing first, then model lists. Model pages on the
    product's own subdomains (help.example.com/docs/models) count as the same site."""
    host = k.split('/')[0]
    out = set()
    for a in anchors:
        parts = urlsplit(a)
        if parts.query or not PATHS.search(parts.path):
            continue
        h = hostname(a)
        same = h in (host, 'www.' + host)
        sub = bool(h) and h.endswith('.' + host) and h.split('.')[0] in SUBDOMAINS and bool(MODEL_PATH.search(parts.path))
        if same or sub:
            out.add(urlunsplit((parts.scheme, parts.netloc, parts.path, '', '')))
    rank = lambda u: (0 if PRICE_PATH.search(urlsplit(u).path) else 1 if MODEL_PATH.search(urlsplit(u).path) else 2, len(u), u)
    return sorted(out, key=rank)


def render(u, anchors):
    try:
        text = reader(u, anchors)
    except (OSError, ValueError, UnicodeError):
        return ''
    if text:
        with _STATS_LOCK:
            STATS['rendered'] += 1
    return text


def same_product(url, k):
    """The page belongs to site k: same host, www., or one of its product subdomains."""
    host = k.split('/')[0]
    h = hostname(url)
    return bool(h) and (h in (host, 'www.' + host) or (h.endswith('.' + host) and h.split('.')[0] in SUBDOMAINS))


def verify(k, now, hints=()):
    from detect import find_site
    host = k.split('/')[0]
    base = 'https://' + k
    guessed = {base + '/pricing', base + '/models'}
    queue = [base] if host == 't.me' else [base, base + '/pricing', base + '/models']
    hint_urls = [u for u in hints if same_product(u, k)]
    guessed -= set(hint_urls)
    queue[1:1] = [u for u in hint_urls if u not in queue]
    pages, more, visited, i = {}, set(), set(), 0
    while i < len(queue) and len(visited) < MAX_PAGES:
        u = queue[i]
        i += 1
        if u in visited:
            continue
        visited.add(u)
        anchors, missing = set(), False
        try:
            t = page(u, anchors)
        except HTTPError as e:
            t, missing = '', e.code in (404, 410)
        except (OSError, ValueError, UnicodeError):
            t = ''
        # Empty without JavaScript (or blocked for bots): read it rendered.
        if len(t) < 400 and not missing and host != 't.me' and u not in guessed:
            t = render(u, anchors) or t
        if len(t) < 80:
            continue
        pages[u] = t
        more.update(links(t))
        for a in next_pages(anchors, k):
            guessed.discard(a)
            guessed.discard(base + urlsplit(a).path.rstrip('/'))
            if a not in queue:
                queue.append(a)
        for a in sorted(anchors):
            if hostname(a) == 't.me':
                more.update(links('LLM ' + a))
    cards = find_site(pages, k, now) if pages else []
    for c in cards:
        c['site'] = k
    return bool(pages), cards, more, pages


def scout(now, rows, extra=()):
    """rows: (text, stamp, url, site); extra: (host, source, owner) from hunt.py and /add."""
    path = ROOT / 'scout.json'
    st = load(path)
    sites = st['sites']
    before = len(sites)
    STATS.clear()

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

    def hint(k, url):
        if url and same_product(url, k):
            s = sites[k]
            s['hints'] = list(dict.fromkeys([url] + s.get('hints', [])))[:MAX_HINTS]

    for item in extra:
        k, source, by_owner = item[:3]
        url = item[3] if len(item) > 3 else None
        owner_at = item[4] if len(item) > 4 else 0
        if not (k.startswith('t.me/') or valid_host(k)):
            continue
        p = parent(k)
        if p:  # help.example.com -> read as part of example.com
            k = p
        add(k, source)
        hint(k, url)
        s = sites[k]
        if by_owner and (not s.get('owner') or (owner_at and owner_at > s.get('owner_at', 0))):
            # Sent with /add: checked in this run, ahead of everything else.
            s.update(owner=True, owner_at=int(owner_at or now), last=0, fails=0, first=int(now) + 10 ** 6)
            STATS['owner_added'] += 1
    # Help/app/api subdomains rarely carry the offer; the product site is the parent domain.
    for name in list(sites):
        p = parent(name)
        if p:
            add(p, 'https://' + name)

    def due(k):
        if parent(k) in sites:  # a product subdomain: read with its parent site
            return False
        s = sites[k]
        if s.get('fails', 0) >= 3:
            backoff = KEEP
        elif s.get('status') == 'readable' and not s.get('owner'):
            ev = s.get('evidence') or {}
            backoff = 0 if (ev.get('targets') or ev.get('weak')) else IDLE_BACKOFF
        else:
            backoff = 0
        return now - s.get('last', 0) >= backoff

    def rank_site(k):
        s = sites[k]
        hot = s.get('status') in ('offer', 'candidate', 'pending') or bool((s.get('evidence') or {}).get('targets'))
        return (not s.get('owner'), s['last'] > 0, not hot, s['last'], -s.get('first', 0), k)

    group = sorted((k for k in sites if due(k)), key=rank_site)[:SITES_PER_RUN]
    with cf.ThreadPoolExecutor(14) as p:
        results = list(zip(group, p.map(lambda k: verify(k, now, sites[k].get('hints', ())), group)))

    from sitecheck import candidate, evidence, judge_sites
    evidences, cands = {}, []
    for k, (seen, cards, more, pages) in results:
        if not seen:
            continue
        ev = evidences[k] = evidence(pages)
        if not cards:
            c = candidate(k, pages, sites[k].get('source'), ev, owner=bool(sites[k].get('owner')))
            if c:
                cands.append(c)
    judged, checks, deferred = judge_sites(cands, now)
    STATS.update(checks)
    STATS['candidates'] = len(cands)
    by_site = {}
    for c in judged:
        by_site.setdefault(c['site'], []).append(c)

    read = 0
    candidate_sites = {c['site'] for c in cands}
    for k, (seen, cards, more, pages) in results:
        s = sites[k]
        cards = cards + by_site.get(k, [])
        status = 'offer' if cards else 'candidate' if k in candidate_sites else 'readable' if seen else 'unreadable'
        s.update(last=int(now), status=status, fails=0 if seen else s.get('fails', 0) + 1)
        if k in evidences:
            ev = evidences[k]
            s['evidence'] = {'targets': sorted(ev['targets'])[:6], 'free': ev['free'], 'weak': ev['weak'], 'pages': len(pages)}
        read += int(seen)
        for new in more:
            add(new, 'https://' + k)
        if seen:
            live = {c['id'] for c in cards}
            keep_judged = k in deferred  # not re-checked this run: keep the last verdict's cards
            st['offers'] = {i: c for i, c in st['offers'].items()
                            if i in live or owner(c) != k or (keep_judged and c.get('site_judged'))}
        for c in cards:
            old = st['offers'].get(c['id'], {})
            c['found'] = old.get('found', c['found'])
            c['checked'] = int(now)
            st['offers'][c['id']] = c
    for c in st['offers'].values():
        if owner(c) in deferred and c.get('site_judged'):
            c['checked'] = int(now)
    st['offers'] = {i: c for i, c in st['offers'].items()
                    if now - c.get('checked', 0) < KEEP and (not c.get('expires') or c['expires'] > now)}
    if len(sites) > MAX_SITES:  # forget the oldest never-useful sites first
        keep = sorted(sites, key=lambda k: (sites[k]['status'] != 'offer', not sites[k].get('owner'),
                                            sites[k].get('fails', 0), -sites[k].get('first', 0)))[:MAX_SITES]
        st['sites'] = sites = {k: sites[k] for k in keep}
    path.write_text(json.dumps(st, ensure_ascii=False, sort_keys=True, indent=1) + '\n', encoding='utf8')
    print('Scout: lists=%d sites=%d new=%d checked=%d readable=%d candidates=%d offers=%d site_check=%s' % (
        ok, len(sites), len(sites) - before, len(group), read, len(cands), len(st['offers']), json.dumps(dict(checks))))
    return list(st['offers'].values())
