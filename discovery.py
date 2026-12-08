"""Dated sources: RSS/Atom feeds, Hacker News search and the models.dev provider list."""
import concurrent.futures as cf
import datetime as dt
import email.utils
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import urlencode

from net import clean, fetch, hostname

ROOT = Path(__file__).resolve().parent
FRESH = 3 * 86400
FEEDS = [
    'https://www.producthunt.com/feed', 'https://hnrss.org/show', 'https://hnrss.org/newest?q=Opus+OR+Astra',
    'https://lobste.rs/t/ai.rss', 'https://huggingface.co/blog/feed.xml',
    'https://blog.cloudflare.com/rss/', 'https://vercel.com/atom', 'https://blog.replit.com/feed.xml',
    *['https://dev.to/feed/tag/' + t for t in ('ai', 'llm', 'api', 'opensource', 'showdev', 'machinelearning', 'generativeai', 'claude')],
    *['https://habr.com/ru/rss/hubs/' + t + '/articles/?fl=ru' for t in ('artificial_intelligence', 'api', 'startups', 'machine_learning')],
]
# Search terms are about the target models; generic terms only pull noise.
SEARCH = ['Opus', 'Astra', 'Opus 5.5', 'Opus credits', 'Opus free', 'Opus trial', 'Astra 6.2', 'Astra free', 'Astra credits',
          'free credits Claude', 'free credits GPT', 'API credits', 'free inference', 'LLM gateway', 'OpenAI compatible',
          'бесплатные токены', 'бонус на баланс', 'стартовые кредиты', '赠送额度', '限时免费']


def parse_feed(raw, now):
    root = ET.fromstring(raw)
    if root.tag.rsplit('}', 1)[-1] not in ('rss', 'feed', 'RDF'):
        raise ValueError('not a feed')
    rows = []
    for item in root.iter():
        if item.tag.rsplit('}', 1)[-1] not in ('item', 'entry'):
            continue
        fields = {}
        link = None
        for child in item:
            key = child.tag.rsplit('}', 1)[-1]
            text = ''.join(child.itertext()).strip()
            if key == 'link' and child.get('rel', 'alternate') == 'alternate':
                link = child.get('href') or text
            fields.setdefault(key, text)
        # An Atom edit date does not establish when the announcement was published.
        date = fields.get('published') or fields.get('pubDate') or fields.get('date')
        if not date or not hostname(link):
            continue
        try:
            try:
                stamp = dt.datetime.fromisoformat(date.replace('Z', '+00:00')).timestamp()
            except ValueError:
                stamp = email.utils.parsedate_to_datetime(date).timestamp()
        except (ValueError, TypeError, OverflowError):
            continue
        if 0 <= now - stamp <= FRESH:
            body = fields.get('content') or fields.get('encoded') or fields.get('description') or fields.get('summary', '')
            text = clean(fields.get('title', '')) + '.\n' + clean(body)[:12000]
            rows.append((text, stamp, link, hostname(link)))
    return rows


def provider_batch(names, cursor, width=12):
    """Next `width` providers after the saved cursor -> (batch, next cursor).
    A stored cursor covers every provider whatever the gap between runs
    (the old clock-based rotation assumed a run exactly every 15 minutes)."""
    if not names:
        return [], 0
    start = int(cursor) % len(names)
    batch = [names[(start + i) % len(names)] for i in range(min(width, len(names)))]
    return batch, (start + len(batch)) % len(names)


def _rotation(path, update=None):
    try:
        st = json.loads(path.read_text(encoding='utf8'))
        st = st if isinstance(st, dict) else {}
    except (OSError, ValueError):
        st = {}
    if update is None:
        return st
    st.update(update)
    path.write_text(json.dumps(st, sort_keys=True) + '\n', encoding='utf8')
    return st


def hn_rows(term, now, tags='story'):
    p = urlencode(dict(query=term, tags=tags, numericFilters='created_at_i>' + str(int(now) - FRESH), hitsPerPage=100))
    data = json.loads(fetch('https://hn.algolia.com/api/v1/search_by_date?' + p))
    rows = []
    for h in data.get('hits', []):
        key = str(h.get('objectID', ''))
        if not key.isdigit() or not h.get('created_at_i'):
            continue
        link = h.get('url') if hostname(h.get('url')) else 'https://news.ycombinator.com/item?id=' + key
        rows.append((clean(h.get('title')) + '.\n' + clean(h.get('story_text') or h.get('comment_text')),
                     h['created_at_i'], link, hostname(link)))
    return rows


def gather(now):
    """Returns (rows, provider_docs). rows: (text, stamp, url, site)."""
    state = ROOT / 'providers.json'
    providers = json.loads(state.read_text(encoding='utf8')) if state.exists() else {}
    docs = set()
    try:
        directory = json.loads(fetch('https://models.dev/api.json', 20_000_000))
        latest = {}
        for k, v in directory.items():
            if not isinstance(v, dict) or not re.fullmatch(r'[\w.-]{2,80}', k):
                continue
            h = hostname(v.get('doc')) or hostname(v.get('api'))
            if h and re.fullmatch(r'[a-z0-9.-]+', h):
                latest[k] = h
            if hostname(v.get('doc')):
                docs.add(v['doc'])
        if latest:
            providers = latest
            state.write_text(json.dumps(providers, sort_keys=True, indent=2) + '\n', encoding='utf8')
    except (OSError, ValueError):
        print('Provider directory unavailable; using saved watchlist')
    if not docs:
        docs = {'https://' + h for h in providers.values()}
    from expansion import load_state
    extra = load_state()
    names = sorted(set(providers) | set(extra.get('litellm', [])) | set(extra.get('packages', {})))
    rotation = ROOT / 'rotation.json'
    cursor = _rotation(rotation).get('providers', 0)
    batch, cursor = provider_batch(names, cursor if isinstance(cursor, int) else 0, 12)
    _rotation(rotation, {'providers': cursor})
    work = [('feed', lambda u=u: parse_feed(fetch(u), now)) for u in FEEDS]
    work += [('search', lambda t=t: hn_rows(t, now)) for t in dict.fromkeys(SEARCH)]
    work += [('search', lambda t=t: hn_rows(t + ' credits', now)) for t in batch]
    results, ok = {}, {'feed': 0, 'search': 0}
    with cf.ThreadPoolExecutor(8) as pool:
        pending = {pool.submit(fn): kind for kind, fn in work}
        for f in cf.as_completed(pending):
            try:
                rows = f.result()
            except (OSError, ValueError, KeyError, ET.ParseError):
                continue
            ok[pending[f]] += 1
            for row in rows:
                if 0 <= now - row[1] <= FRESH:
                    results[row[2]] = row
    print('Discovery: providers=%d rotation=%d feeds=%d/%d searches=%d/%d fresh=%d' % (
        len(providers), len(batch), ok['feed'], len(FEEDS), ok['search'], len(work) - len(FEEDS), len(results)))
    return list(results.values()), sorted(docs)
