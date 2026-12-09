"""Discovery beyond developer lists, without any API key.

  * web search: DuckDuckGo, Bing and Mojeek result pages, queries in English, Russian, Chinese
    (a few per run, rotating); result snippets become rows, the best result articles are read;
  * AI tool catalogs (There's An AI For That, Futurepedia);
  * Reddit, public Telegram channels (t.me/s/...), linux.do and V2EX: dated posts;
  * snowball: every confirmed site (and every site sent with /add) is searched for alternatives.

Sources that block GitHub's runners are retried through the bot's Cloudflare Worker
(allow-listed hosts only, see worker/index.js /api/fetch) and, for HTML, through Jina Reader.
Every source reports what happened (STATUS) for the run summary.
"""
import base64
import concurrent.futures as cf
import datetime as dt
import html
import json
import os
import re
import threading
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import quote, quote_plus, unquote, urlsplit

from net import BROWSER_UA, clean, fetch, hostname, page, reader

ROOT = Path(__file__).resolve().parent
STATE = ROOT / 'hunt.json'
ADDED = ROOT / 'added.json'
ADDED_AT = ROOT / 'added_at.json'
FRESH = 3 * 86400

QUERIES = [
    '"Claude Opus 5.5" free trial "no credit card"', '"Opus 5.5" free credits', '"Claude 5.5 Opus" free trial',
    '"GPT-6.2 Astra" free trial "no credit card"', '"Astra 6.2" free credits', '"Opus 5.5" "no credit card"',
    'all AI models one platform free trial "Claude Opus" "no credit card"', 'AI workspace "Claude Opus" free trial "no credit card"',
    'AI coding agent "Opus 5.5" free credits OR trial', 'LLM API "Opus 5.5" signup credits OR free tier',
    '"Claude Opus" "kostenlos testen" "ohne Kreditkarte"', '"Claude 5.5 Opus" kostenlos testen',
    '"GPT-6.2 Astra" kostenlos testen', 'KI Workspace "Claude Opus" kostenlos',
    'site:reddit.com/r/ClaudeAI "Opus 5.5" free OR trial OR credits', 'site:reddit.com/r/LocalLLaMA "Opus 5.5" OR "Astra 6.2" free credits',
    'site:linux.do "Opus 5.5" 免费 OR 公益', 'site:linux.do "Astra 6.2" 免费 OR 额度',
    'site:x.com "Opus 5.5" free OR credits OR trial', 'site:x.com "Astra 6.2" free OR credits OR trial',
    'site:producthunt.com "Claude Opus" OR "GPT-6.2" free OR trial', 'site:producthunt.com "AI workspace" "free credits" OR "free trial"',
    '"Opus 5.5" бесплатно', '"Claude Opus 5.5" пробный период без карты', '"Astra 6.2" бесплатно', 'нейросети "Opus 5.5" без оплаты',
    '"Opus 5.5" 免费试用', '"Opus 5.5" 免费额度', '"Astra 6.2" 免费', '"Claude Opus 5.5" 公益站',
    't.me "Opus 5.5" бесплатно', 't.me "Opus 5.5" 免费',
]
ENGINES = [
    ('duckduckgo', 'https://html.duckduckgo.com/html/?q={}'),
    ('bing', 'https://www.bing.com/search?q={}&setlang=en&count=30'),
]
QUERIES_PER_RUN = 8
ARTICLES_PER_RUN = 10
SNOWBALL_PER_RUN = 2
CHANNELS_PER_RUN = 8
MAX_CHANNELS = 80
CATALOGS = [
    ('futurepedia', 'https://www.futurepedia.io/ai-tools/ai-chatbots'),
]
REDDIT = [
    'https://www.reddit.com/search.json?q=' + quote('"Opus 5.5" OR "Astra 6.2"') + '&sort=new&t=week&limit=50',
    'https://www.reddit.com/r/ClaudeAI/search.json?q=' + quote('free OR trial OR credits') + '&restrict_sr=1&sort=new&t=week&limit=50',
]
ARCTIC_REDDIT = [
    (sub, q) for sub in ('ClaudeAI', 'LocalLLaMA', 'OpenAI', 'ChatGPT', 'vibecoding', 'AI_Agents', 'Anthropic', 'cursor')
    for q in ('free', 'credits', 'trial', 'opus', 'astra')
]
ARCTIC_PER_RUN = 4
LINUXDO = ['https://linux.do/search.json?q=' + quote(q) for q in ('Opus 5.5', 'Astra 6.2')]
V2EX = ['https://www.v2ex.com/api/topics/latest.json', 'https://www.v2ex.com/api/topics/hot.json']
# Hosts that are never the product: search engines, CDNs, stores, the reader itself.
NOISE = ('duckduckgo.com', 'bing.com', 'bing.net', 'microsoft.com', 'msn.com', 'live.com', 'mojeek.com', 'jina.ai',
         'w3.org', 'schema.org', 'gstatic.com', 'googleapis.com', 'cloudflare.com', 'theresanaiforthat.com',
         'futurepedia.io', 't.me', 'telegram.me', 'reddit.com', 'redd.it', 'linux.do', 'v2ex.com', 'wikipedia.org',
         'apps.apple.com', 'play.google.com', 'googletagmanager.com', 'google-analytics.com',
         'zhihu.com', 'csdn.net', 'juejin.cn', 'vc.ru', 'telegra.ph')
# Discussion/launch hosts: never scouted as product sites, but their search snippets are kept as rows.
DISCUSSION_HOSTS = ('reddit.com', 'linux.do', 'x.com', 'twitter.com', 'producthunt.com')
CHALLENGE = re.compile(r'(?i)anomaly-modal|cf-chl-|<title>\s*just a moment|unusual traffic from your computer|are you a robot|/captcha/')
TARGET_HINT = re.compile(r'(?i)\bopus\b|\bastra\b')
BLOCK_SPLIT = re.compile(r'<div class="result results_links|<li class="b_algo"|<li class="results-standard__item|<li class="r\b', re.I)
CHANNEL = re.compile(r'(?:https?://)?(?:t|telegram)\.me/(?:s/)?([A-Za-z][A-Za-z0-9_]{4,31})(?![A-Za-z0-9_])')
NOT_CHANNEL = {'joinchat', 'share', 'addstickers', 'addemoji', 'proxy', 'socks', 'login', 'setlanguage', 'addtheme',
               'boost', 'contact', 'iv'}
HEADERS = {'User-Agent': BROWSER_UA, 'Accept': 'text/html,application/json;q=0.9,*/*;q=0.8',
           'Accept-Language': 'en;q=1, ru;q=0.8, zh;q=0.6'}

STATUS = defaultdict(Counter)   # source -> direct/proxy/reader/blocked/items, for the summary
_LOCK = threading.Lock()


def _count(source, key, n=1):
    with _LOCK:
        STATUS[source][key] += n


def _challenged(text):
    return bool(CHALLENGE.search(text[:30000]))


def via_worker(url):
    """Same request from Cloudflare's network through the bot (allow-listed hosts only)."""
    token = os.environ.get('TELEGRAM_BOT_TOKEN')
    if not token:
        return None
    from cloud import WORKER, sync_secret
    try:
        data = json.loads(fetch(WORKER + '/api/fetch', 4_000_000, 25, data=json.dumps({'url': url}).encode(),
                                headers={'Authorization': 'Bearer ' + sync_secret(token), 'Content-Type': 'application/json'}))
    except (OSError, ValueError):
        return None
    return data.get('body') if data.get('ok') and 200 <= int(data.get('status') or 0) < 300 else None


def get(url, source, reader_ok=True):
    """Text of a source page: direct, then via the worker, then (HTML only) via Jina Reader."""
    try:
        text = fetch(url, 3_000_000, 15, headers=HEADERS).decode('utf-8', 'replace')
        if not _challenged(text):
            _count(source, 'direct')
            return text
    except (OSError, ValueError):  # HTTPError is an OSError
        pass
    text = via_worker(url)
    if text and not _challenged(text):
        _count(source, 'proxy')
        return text
    if reader_ok:
        try:
            text = reader(url)
        except (OSError, ValueError):
            text = ''
        if text and not _challenged(text):
            _count(source, 'reader')
            return text
    _count(source, 'blocked')
    return None


# ---------------------------------------------------------------- parsing

def result_links(text):
    """Target URLs in a result page: plain links, DuckDuckGo /l/?uddg= and Bing /ck/a?u=a1<base64>."""
    text = html.unescape(text)
    out = [unquote(m[1]) for m in re.finditer(r'uddg=([^&"\'\s)]+)', text)]
    for m in re.finditer(r'[?&]u=a1([A-Za-z0-9_-]{8,})', text):
        try:
            out.append(base64.urlsafe_b64decode(m[1] + '=' * (-len(m[1]) % 4)).decode('utf-8', 'replace'))
        except ValueError:
            pass
    out += re.findall(r'https?://[^\s"\'<>()\[\]]+', text)
    return out


def site_of(url):
    """Product host of a result URL, or None for engines, CDNs, social sites and junk."""
    from scout import valid_host
    h = hostname(url.rstrip('.,;:'))
    if not h:
        return None
    h = h.removeprefix('www.')
    if any(h == n or h.endswith('.' + n) for n in NOISE):
        return None
    return h if valid_host(h) else None


def discussion_url(url):
    u = url.rstrip('.,;:')
    h = hostname(u)
    if not h:
        return False
    h = h.removeprefix('www.')
    return any(h == d or h.endswith('.' + d) for d in DISCUSSION_HOSTS) and bool(urlsplit(u).path.strip('/'))


def parse_results(text):
    """[(url, snippet)] from a search engine or catalog page; snippet is '' when the page has
    no recognizable result blocks (e.g. Jina markdown)."""
    blocks = BLOCK_SPLIT.split(text)
    items, seen = [], set()
    if len(blocks) > 1:
        for b in blocks[1:]:
            links = result_links(b)
            urls = [u for u in links if site_of(u)] or [u for u in links if discussion_url(u)]
            if urls and urls[0] not in seen:
                seen.add(urls[0])
                items.append((urls[0].rstrip('.,;:'), clean(b)[:700]))
    else:
        for u in result_links(text):
            u = u.rstrip('.,;:')
            if site_of(u) and u not in seen:
                seen.add(u)
                items.append((u, ''))
    return items


def iso(s):
    try:
        return dt.datetime.fromisoformat(str(s).replace('Z', '+00:00')).timestamp()
    except ValueError:
        return None


def reddit_rows(text, now):
    rows = []
    for ch in json.loads(text).get('data', {}).get('children', []):
        d = ch.get('data') or {}
        stamp = d.get('created_utc')
        if not isinstance(stamp, (int, float)) or not 0 <= now - stamp <= FRESH or not d.get('permalink'):
            continue
        body = clean(d.get('title')) + '.\n' + clean(d.get('selftext'))[:8000]
        if hostname(d.get('url')) and 'reddit.com' not in d['url']:
            body += '\nLLM link: ' + d['url']
        rows.append((body, float(stamp), 'https://www.reddit.com' + d['permalink'], 'reddit.com/r/' + str(d.get('subreddit', ''))))
    return rows


def arctic_rows(text, now):
    """Fresh Reddit posts from Arctic Shift API (unblocked on GitHub Actions)."""
    rows = []
    for d in json.loads(text).get('data') or []:
        if not isinstance(d, dict):
            continue
        stamp = d.get('created_utc')
        if not isinstance(stamp, (int, float)) or not 0 <= now - stamp <= FRESH or not d.get('permalink'):
            continue
        body = clean(d.get('title')) + '.\n' + clean(d.get('selftext'))[:8000]
        if hostname(d.get('url')) and 'reddit.com' not in d['url']:
            body += '\nLLM link: ' + d['url']
        rows.append((body, float(stamp), 'https://www.reddit.com' + d['permalink'], 'reddit.com/r/' + str(d.get('subreddit', ''))))
    return rows


def discourse_rows(text, now, base='https://linux.do'):
    data = json.loads(text)
    topics = {t.get('id'): t for t in data.get('topics', []) if isinstance(t, dict)}
    rows = []
    for p in data.get('posts', []):
        stamp = iso(p.get('created_at'))
        if stamp is None or not 0 <= now - stamp <= FRESH:
            continue
        t = topics.get(p.get('topic_id'), {})
        rows.append((clean(t.get('title')) + '.\n' + clean(p.get('blurb')), stamp,
                     f"{base}/t/topic/{p.get('topic_id')}", urlsplit(base).hostname))
    return rows


def v2ex_rows(text, now):
    rows = []
    for t in json.loads(text):
        stamp = t.get('created')
        if not isinstance(stamp, (int, float)) or not 0 <= now - stamp <= FRESH or not hostname(t.get('url')):
            continue
        rows.append((clean(t.get('title')) + '.\n' + clean(t.get('content'))[:8000], float(stamp), t['url'], 'v2ex.com'))
    return rows


def channels_in(text):
    out = []
    for m in CHANNEL.finditer(text or ''):
        name = m[1]
        if name.lower() in NOT_CHANNEL or name.lower().endswith('bot') or name in out:
            continue
        out.append(name)
    return out


def channel_rows(name, text, now):
    """Fresh posts of a public channel from its t.me/s/ preview page."""
    rows = []
    for chunk in text.split('tgme_widget_message_wrap')[1:]:
        post = re.search(r'data-post="([A-Za-z0-9_]+/\d+)"', chunk)
        body = re.search(r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', chunk, re.S)
        when = re.search(r'<time[^>]+datetime="([^"]+)"', chunk)
        if not (post and body and when):
            continue
        stamp = iso(when[1])
        if stamp is None or not 0 <= now - stamp <= FRESH:
            continue
        hrefs = re.findall(r'href="(https://[^"]+)"', body[1])
        txt = clean(re.sub(r'<br\s*/?>', '\n', body[1]))
        txt += ''.join('\nLLM link: ' + html.unescape(h) for h in hrefs[:10])
        rows.append((txt[:6000], stamp, 'https://t.me/' + post[1], 't.me/' + name))
    return rows


def label(site):
    """Search name of a site: logicc.com -> logicc."""
    parts = site.split('.')
    return parts[-2] if len(parts) >= 2 else site


# ---------------------------------------------------------------- state

def load_state():
    try:
        st = json.loads(STATE.read_text(encoding='utf8'))
        st = st if isinstance(st, dict) else {}
    except (OSError, ValueError):
        st = {}
    st.setdefault('cursor', 0)
    st.setdefault('reddit_cursor', 0)
    st.setdefault('channels', {})
    st.setdefault('snowball', [])
    return st


def added_sites():
    try:
        data = json.loads(ADDED.read_text(encoding='utf8'))
    except (OSError, ValueError):
        return []
    return [h for h in data if isinstance(h, str)] if isinstance(data, list) else []


def added_times():
    try:
        data = json.loads(ADDED_AT.read_text(encoding='utf8'))
    except (OSError, ValueError):
        return {}
    return {k: int(v) for k, v in data.items() if isinstance(k, str) and isinstance(v, (int, float))} if isinstance(data, dict) else {}


def snowball_targets(st):
    try:
        offers = json.loads((ROOT / 'scout.json').read_text(encoding='utf8')).get('offers', {})
    except (OSError, ValueError):
        offers = {}
    from scout import owner
    confirmed = {owner(c) for c in offers.values() if isinstance(c, dict)} | set(added_sites())
    return [s for s in sorted(confirmed) if s and not s.startswith('t.me/') and s not in st['snowball']][:SNOWBALL_PER_RUN]


def plan(st):
    """This run's searches: (engine, url, query, snowball_site or None)."""
    cursor = int(st.get('cursor', 0)) % len(QUERIES)
    jobs = []
    for i in range(QUERIES_PER_RUN):
        q = QUERIES[(cursor + i) % len(QUERIES)]
        name, tmpl = ENGINES[(cursor + i) % len(ENGINES)]
        jobs.append((name, tmpl.format(quote_plus(q)), q, None))
    for j, s in enumerate(snowball_targets(st)):
        name, tmpl = ENGINES[(cursor + j + 1) % len(ENGINES)]
        q = f'"{label(s)}" alternatives AI'
        jobs.append((name, tmpl.format(quote_plus(q)), q, s))
    st['cursor'] = (cursor + QUERIES_PER_RUN) % len(QUERIES)
    return jobs


# ---------------------------------------------------------------- run

def gather(now, rows):
    """-> (rows, sites). rows: (text, stamp or None, url, site);
    sites: (host, source, owner, url) where url is the page that was found (or None)."""
    STATUS.clear()
    st = load_state()
    jobs = plan(st)
    out_rows, sites, raw_pages = [], [], []

    def search(job):
        name, url, q, snow = job
        text = get(url, 'search:' + name)
        return job, text, parse_results(text) if text else []

    def catalog(item):
        name, url = item
        text = get(url, 'catalog:' + name)
        return name, url, text, parse_results(text) if text else []

    def dated(source, url, parse):
        text = get(url, source, reader_ok=False)
        if text is None:
            return []
        try:
            return parse(text)
        except (ValueError, TypeError, AttributeError):
            _count(source, 'unparsed')
            return []

    # Direct reddit.com/linux.do JSON APIs block datacenter IPs; Reddit is pulled live via Arctic Shift
    # (gentle sequential rotation) + Bing/DDG site: queries above.
    feeds = [('v2ex', u, lambda t: v2ex_rows(t, now)) for u in V2EX]
    rc = int(st.get('reddit_cursor', 0)) % len(ARCTIC_REDDIT)
    arctic_batch = [ARCTIC_REDDIT[(rc + i) % len(ARCTIC_REDDIT)] for i in range(ARCTIC_PER_RUN)]
    st['reddit_cursor'] = (rc + ARCTIC_PER_RUN) % len(ARCTIC_REDDIT)

    def fetch_arctic():
        import time as _time
        got = []
        for idx, (sub, q) in enumerate(arctic_batch):
            if idx:
                _time.sleep(0.8)
            u = f'https://arctic-shift.photon-reddit.com/api/posts/search?subreddit={quote(sub)}&title={quote(q)}&limit=15&sort=desc'
            try:
                raw = fetch(u, 2_000_000, 12).decode('utf-8', 'replace')
                got.extend(arctic_rows(raw, now))
                _count('reddit', 'direct')
            except (OSError, ValueError, TypeError):
                _count('reddit', 'blocked')
        return got
    articles = []
    with cf.ThreadPoolExecutor(8) as pool:
        s_jobs = [pool.submit(search, j) for j in jobs]
        c_jobs = [pool.submit(catalog, c) for c in CATALOGS]
        f_jobs = [(src, pool.submit(dated, src, u, fn)) for src, u, fn in feeds]
        f_jobs.append(('reddit', pool.submit(fetch_arctic)))
        for f in s_jobs:
            (name, url, q, snow), text, items = f.result()
            src = 'search:' + name
            _count(src, 'results', len(items))
            if text:
                raw_pages.append(text)
            if snow:
                st['snowball'] = (st['snowball'] + [snow])[-500:]
            for u, snippet in items:
                h = site_of(u)
                if h:
                    sites.append((h, ('snowball:' + snow if snow else 'search: ' + q)[:300], False, u))
                if snippet:
                    out_rows.append((snippet, None, u, h or (hostname(u) or '').removeprefix('www.')))
                if h and urlsplit(u).path.strip('/') and TARGET_HINT.search(snippet or q):
                    articles.append(u)
        for f in c_jobs:
            name, url, text, items = f.result()
            if text:
                raw_pages.append(text)
            for u, _ in items:
                sites.append((site_of(u), url, False, u))
            _count('catalog:' + name, 'sites', len(items))
        for src, f in f_jobs:
            got = f.result()
            _count(src, 'posts', len(got))
            out_rows.extend(got)

    # Result articles ("best ways to use Claude Opus 5.5 for free"): their text and their links.
    def read_article(u):
        anchors = set()
        try:
            text = page(u, anchors)
        except (OSError, ValueError, UnicodeError):
            return u, '', set()
        return u, text, anchors

    picked = list(dict.fromkeys(articles))[:ARTICLES_PER_RUN]
    with cf.ThreadPoolExecutor(6) as pool:
        for u, text, anchors in pool.map(read_article, picked):
            if len(text) < 200:
                _count('articles', 'unreadable')
                continue
            _count('articles', 'read')
            out_rows.append((text[:20000], None, u, site_of(u)))
            raw_pages.append(text)
            linked = [h for h in dict.fromkeys(site_of(a) for a in anchors) if h and h != site_of(u)][:25]
            sites += [(h, 'article: ' + u, False, None) for h in linked]

    # Telegram: channels named anywhere in this run's material, read in rotation.
    chans = st['channels']
    for text in raw_pages + [r[0] for r in rows] + [r[0] for r in out_rows]:
        for name in channels_in(text):
            chans.setdefault(name, {'first': int(now), 'last': 0, 'fails': 0, 'posts': 0})
    if len(chans) > MAX_CHANNELS:
        keep = sorted(chans, key=lambda n: (-chans[n]['posts'], chans[n]['fails'], -chans[n]['first']))[:MAX_CHANNELS]
        st['channels'] = chans = {n: chans[n] for n in keep}
    due = sorted((n for n in chans if chans[n]['fails'] < 4 or chans[n]['posts']), key=lambda n: (chans[n]['last'], n))[:CHANNELS_PER_RUN]

    def read_channel(name):
        text = get('https://t.me/s/' + name, 'telegram', reader_ok=False)
        return name, text, channel_rows(name, text, now) if text else []

    with cf.ThreadPoolExecutor(4) as pool:
        for name, text, got in pool.map(read_channel, due):
            c = chans[name]
            c['last'] = int(now)
            c['fails'] = 0 if text and 'tgme_widget_message' in text else c['fails'] + 1
            c['posts'] += len(got)
            _count('telegram', 'posts', len(got))
            out_rows.extend(got)

    times = added_times()
    for h in added_sites():
        sites.append((h, 'owner: /add', True, None, times.get(h, 0)))
    sites = [s for s in sites if s[0]]
    _count('total', 'sites', len({s[0] for s in sites}))
    _count('total', 'rows', len(out_rows))
    _count('total', 'channels', len(chans))
    STATE.write_text(json.dumps(st, ensure_ascii=False, sort_keys=True) + '\n', encoding='utf8')
    print('Hunt:', json.dumps({k: dict(v) for k, v in sorted(STATUS.items())}, ensure_ascii=False))
    return out_rows, sites
