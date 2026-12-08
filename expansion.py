"""Extra sources: LiteLLM provider ids, new PyPI packages, GitHub Discussions
and a rotating watch over provider docs/pricing pages.

Old behaviour reported a page offer only if the previous snapshot was younger than
72 hours; with real run frequency that never happened. Now every offer currently
visible on a watched page is reported, and removed when the page no longer shows it.
"""
import concurrent.futures as cf
import datetime as dt
import json
import os
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import urlsplit

from net import fetch, hostname, page

ROOT = Path(__file__).resolve().parent
VERSION = 2
LITELLM_EVERY = 6 * 3600
PAGES_PER_RUN = 60
KEEP = 7 * 86400


def load_state():
    path = ROOT / 'watch.json'
    st = json.loads(path.read_text(encoding='utf8')) if path.exists() else {}
    if st.get('version') != VERSION:  # offers produced by the old detector are dropped
        st = {'version': VERSION, 'litellm': st.get('litellm', []), 'litellm_at': st.get('litellm_at', 0),
              'packages': st.get('packages', {}), 'cursor': 0}
    st.setdefault('pages', {})
    st.setdefault('active', {})
    return st


def _batch(fn, jobs, workers=8):
    out = []
    with cf.ThreadPoolExecutor(workers) as pool:
        tasks = {pool.submit(fn, j): j for j in jobs}
        for f in cf.as_completed(tasks):
            try:
                out.append((tasks[f], f.result()))
            except (OSError, ValueError, TypeError, KeyError, UnicodeError):
                pass
    return out


def _github(query, token):
    req = json.dumps({'query': query}).encode()
    return json.loads(fetch('https://api.github.com/graphql', data=req, timeout=20,
                            headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'}))


def extra(now, names, docs):
    from detect import find
    st = load_state()
    rows, counts = [], {}
    if now - st.get('litellm_at', 0) >= LITELLM_EVERY or not st['litellm']:
        try:
            data = json.loads(fetch('https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json', 24_000_000))
            st['litellm'] = sorted({v['litellm_provider'] for v in data.values() if isinstance(v, dict)
                                    and re.fullmatch(r'[\w.-]{2,64}', str(v.get('litellm_provider', '')))})
            st['litellm_at'] = int(now)
        except (OSError, ValueError):
            counts['litellm_failed'] = 1
    counts['litellm_ids'] = len(st['litellm'])

    try:
        from discovery import parse_feed
        items = parse_feed(fetch('https://pypi.org/rss/packages.xml'), now)
        pkgs = [urlsplit(x[2]).path.strip('/').split('/')[-1] for x in items if hostname(x[2]) == 'pypi.org']

        def metadata(n):
            if not re.fullmatch(r'[\w.-]{1,160}', n):
                raise ValueError()
            i = json.loads(fetch(f'https://pypi.org/pypi/{n}/json'))['info']
            desc = (i.get('summary') or '') + ' ' + (i.get('description') or '')[:2400]
            if not re.search(r'(?i)\b(?:llm|language models?|inference api|model gateway|openai.compatible)\b', desc):
                return None
            for u in (i.get('project_urls') or {}).values():
                h = hostname(u)
                if h and h not in ('github.com', 'pypi.org', 'gitlab.com', 'readthedocs.io') and re.fullmatch('[a-z0-9.-]+', h):
                    return h
        for n, h in _batch(metadata, pkgs[:80]):
            if h:
                st['packages'][n] = h
        counts['pypi'] = len(pkgs)
    except (ET.ParseError, OSError, ValueError):
        counts['pypi_failed'] = 1

    token = os.environ.get('GITHUB_TOKEN') or os.environ.get('DISCUSSIONS_TOKEN')
    if token:
        projects = list(dict.fromkeys(['BerriAI/litellm', 'open-webui/open-webui', 'langgenius/dify', 'anomalyco/opencode'] + list(names)))[:28]
        query = '{' + ' '.join(
            'r%d:repository(owner:%s,name:%s){discussions(first:8,orderBy:{field:CREATED_AT,direction:DESC}){nodes{title bodyText url createdAt authorAssociation category{slug}}}}'
            % (n, *map(json.dumps, repo.split('/'))) for n, repo in enumerate(projects)) + '}'
        try:
            data = _github(query, token)
            for repo in (data.get('data') or {}).values():
                for x in ((repo or {}).get('discussions') or {}).get('nodes', []):
                    if not ('announcement' in x['category']['slug'] or x['authorAssociation'] in ('OWNER', 'MEMBER', 'COLLABORATOR')):
                        continue
                    stamp = dt.datetime.fromisoformat(x['createdAt'].replace('Z', '+00:00')).timestamp()
                    if 0 <= now - stamp <= 3 * 86400:
                        rows.append((x['title'] + '.\n' + x['bodyText'][:10000], stamp, x['url'], hostname(x['url'])))
        except (ValueError, OSError, KeyError, TypeError):
            counts['discussions_failed'] = 1
    counts['discussions'] = len(rows)

    hosts = {hostname(u) for u in docs} | set(st['packages'].values())
    hosts.discard(None)
    urls = sorted({u for u in docs if hostname(u) and len(u) < 320} | {'https://' + h + p for h in hosts for p in ('/pricing', '/models')})
    cursor = st.get('cursor', 0)
    group = [urls[(cursor + n) % len(urls)] for n in range(min(PAGES_PER_RUN, len(urls)))] if urls else []
    st['cursor'] = (cursor + len(group)) % max(1, len(urls))
    counts['page_targets'] = len(urls)

    def snapshot(url):
        txt = page(url)
        if len(txt) < 100:
            raise ValueError('empty')
        return {c['id']: c for c in find(txt, url, hostname(url), now)}

    scans = _batch(snapshot, group)
    counts['pages_read'] = len(scans)
    for url, hits in scans:
        for k in st['pages'].get(url, {}).get('ids', []):
            if k not in hits:
                st['active'].pop(k, None)
        for k, c in hits.items():
            old = st['active'].get(k, {})
            c['found'] = old.get('found', c['found'])
            c['checked'] = int(now)
            st['active'][k] = c
        st['pages'][url] = {'at': int(now), 'ids': sorted(hits)}
    st['active'] = {k: c for k, c in st['active'].items()
                    if now - c.get('checked', 0) < KEEP and (not c.get('expires') or c['expires'] > now)}
    st['pages'] = {u: p for u, p in st['pages'].items() if u in urls or now - p['at'] < KEEP}
    (ROOT / 'watch.json').write_text(json.dumps(st, sort_keys=True, ensure_ascii=False) + '\n', encoding='utf8')
    counts['offers'] = len(st['active'])
    print('Watch:', json.dumps(counts, sort_keys=True))
    return rows, list(st['active'].values())
