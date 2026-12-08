"""Collection pipeline: dated announcements + watched provider pages + scouted sites."""
import concurrent.futures as futures
import datetime as dt
import json
import os
import re
from urllib.parse import urlencode

from detect import WINDOW, find
from net import clean, fetch


def api(base, **params):
    headers = {'Accept': 'application/vnd.github+json'} if 'api.github.com' in base else {}
    token = os.environ.get('GITHUB_TOKEN')
    if token and 'api.github.com' in base:
        headers['Authorization'] = 'Bearer ' + token  # 5000 req/h instead of 60 for anonymous calls
    return json.loads(fetch(base + '?' + urlencode(params), headers=headers))


def collect(now):
    def hn(term):
        data = api('https://hn.algolia.com/api/v1/search_by_date', query=term, tags='(story,show_hn)',
                   numericFilters='created_at_i>' + str(now - WINDOW), hitsPerPage=100)
        out = []
        for h in data['hits']:
            if str(h.get('objectID', '')).isdigit():
                out.append((clean(h.get('title')) + '.\n' + clean(h.get('story_text')), h['created_at_i'],
                            'https://news.ycombinator.com/item?id=' + str(h['objectID']), 'news.ycombinator.com'))
        return out

    def repos(term):
        since = dt.datetime.fromtimestamp(now - WINDOW, dt.timezone.utc).date().isoformat()
        data = api('https://api.github.com/search/repositories', q=f'{term} in:description,readme pushed:>={since} fork:false',
                   sort='updated', per_page=12)
        return [i['full_name'] for i in data['items'] if re.fullmatch(r'[\w.-]+/[\w.-]+', i['full_name'])]

    def releases(name):
        out = []
        for r in api('https://api.github.com/repos/' + name + '/releases', per_page=3):
            if not r.get('published_at') or r.get('draft') or not r['html_url'].startswith('https://github.com/' + name + '/releases/tag/'):
                continue
            stamp = dt.datetime.fromisoformat(r['published_at'].replace('Z', '+00:00')).timestamp()
            out.append((clean(r.get('name')) + '.\n' + clean(r.get('body')), stamp, r['html_url'], 'github.com/' + name))
        return out

    def result(f):
        try:
            return f.result()
        except (OSError, ValueError, KeyError, TypeError):
            return []

    with futures.ThreadPoolExecutor(5) as pool:
        hn_jobs = [pool.submit(hn, k) for k in ('Opus', 'Astra')]
        search = [pool.submit(repos, k) for k in ('"Opus" "credits"', '"Astra" "trial"', '"Opus 5.5" free')]
        names = sorted({n for f in search for n in result(f)})
        rows = [r for f in hn_jobs + [pool.submit(releases, n) for n in names] for r in result(f)]

    from discovery import gather
    more, docs = gather(now)
    rows.extend(more)
    from expansion import extra
    announcements, watched = extra(now, names, docs)
    rows.extend(announcements)
    from scout import scout
    scouted = scout(now, rows)

    cards = {}
    for c in watched + scouted:
        cards[c['id']] = c
    dated = 0
    for text, stamp, url, site in rows:
        for c in find(text, url, site or '', now, stamp=stamp, source=url):
            cards[c['id']] = c
            dated += 1
    print('Collected: dated_rows=%d dated_cards=%d watched=%d scouted=%d repos=%d' % (
        len(rows), dated, len(watched), len(scouted), len(names)))
    return list(cards.values())
