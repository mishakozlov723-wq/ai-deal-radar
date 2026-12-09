"""Site check: one LLM verdict per site, read from the evidence of all its pages.

Platforms (chat workspaces, gateways) state the trial on one page and list the models on
another, often on a help subdomain: "Try the full Max plan free for 7 days" on /pricing and
"Claude 5.5 Opus" in the help center. The window detector cannot join those facts. Here the
pages of one site are condensed (detect.condense) and the LLM answers one question: can a new
user use a target model for free right now?

A site becomes a candidate only when a target model (with version) and a free hint appear
somewhere on it. Verdicts are cached per site and reused while the evidence is unchanged.
"""
import hashlib
import os
import re
import time
from collections import Counter
from urllib.error import HTTPError
from urllib.parse import urlsplit

import llm
from detect import FREE_HINT, card_id, condense, normalize, plural, site_evidence

SITE_PER_RUN = 10      # new verdicts per run; Groq's daily token budget is shared with llm.judge
SITE_PAUSE = 5         # seconds between site checks: long prompts hit Groq's per-minute token limit
REUSE = 7 * 86400      # re-ask after a week even if the pages did not change
MIN_CONFIDENCE = 0.6
KINDS = ('trial', 'free', 'credits', 'tokens', 'promo')
PRICING = re.compile(r'(?i)pric|preise|tarif|plan|trial|free|kostenlos')


def evidence(pages):
    targets, weak, free = site_evidence(pages)
    return {'targets': targets, 'weak': weak, 'free': free}


def candidate(site, pages, source=None, ev=None, owner=False):
    """Evidence bundle for the LLM, or None when the site cannot hold an offer."""
    ev = ev or evidence(pages)
    if not (ev['free'] and ev['targets']):
        return None
    context = condense(pages)
    texts = {u: normalize(t) for u, t in pages.items()}
    free_urls = [u for u, t in texts.items() if FREE_HINT.search(t)]
    url = next((u for u in free_urls if PRICING.search(urlsplit(u).path)), None) or (free_urls or list(pages))[0]
    m = FREE_HINT.search(texts[url])
    snippet = ' '.join(texts[url][max(0, m.start() - 150):m.end() + 200].split()) if m else ''
    return {'site': site, 'targets': ev['targets'], 'context': context, 'url': url, 'snippet': snippet[:360],
            'source': source, 'owner': bool(owner), 'hash': hashlib.sha1(context.encode()).hexdigest()[:16]}


def _benefit(kind, days):
    if kind == 'trial':
        return f'Бесплатно {days} {plural(days, "день", "дня", "дней")}' if days else 'Бесплатный пробный период'
    return {'credits': 'Бесплатные кредиты', 'tokens': 'Бесплатные токены', 'promo': 'Промокод'}.get(kind, 'Бесплатный доступ')


def make_cards(c, v, now):
    """Cards for the target models the verdict confirms (only names the detector found)."""
    if not v or not v.get('is_offer'):
        return []
    if v.get('is_byok') is True or v.get('is_own_service') is False or v.get('direct_model_free') is False or v.get('worth_it') is False:
        return []
    conf = float(v.get('confidence') or 0)
    if conf < MIN_CONFIDENCE:
        return []
    models = [m for m in dict.fromkeys(v.get('models') or []) if isinstance(m, str) and m in c['targets']]
    kind = v.get('kind') if v.get('kind') in KINDS else 'free'
    days = v.get('trial_days')
    days = days if isinstance(days, int) and not isinstance(days, bool) and 0 < days <= 366 else None
    benefit = str(v.get('benefit_ru') or '').strip()
    benefit = benefit if 3 <= len(benefit) <= 60 else _benefit(kind, days)
    note = str(v.get('note_ru') or '').strip()
    pay = v.get('needs_payment') is True
    no_card = v.get('no_card') is True
    card_req = v.get('no_card') is False
    out = []
    for name in models:
        fam, model_url = c['targets'][name]
        out.append(dict(
            id=card_id(c['site'], name, 'site', ''), product=name, family=fam, kind=kind,
            benefit=benefit[:1].upper() + benefit[1:], code=None, url=c['url'], domain=urlsplit(c['url']).hostname,
            site=c['site'], source=c.get('source') or c['url'], stamp=None, found=int(now), expires=None,
            trial_days=days, needs_payment=pay, no_card=no_card, card_required=card_req, launch=False,
            score=int(55 + 10 * no_card - 25 * card_req - 35 * pay + 10 * conf), snippet=c['snippet'],
            ai=round(conf, 2), ai_note=note if 10 <= len(note) <= 200 else None,
            site_judged=True, model_source=model_url))
    return out


def judge_sites(cands, now, key=None, sleep=time.sleep):
    """-> (cards, stats, deferred sites). Sites not checked this run keep their previous cards."""
    key = key or os.environ.get('GROQ_API_KEY')
    stats, deferred, cards = Counter(), set(), []
    if not cands:
        return cards, stats, deferred
    cache = llm._read()
    budget = llm._budget(cache, now)
    start = llm.USAGE['tokens']
    asked, calls, stop, limited = 0, 0, False, set()
    attempts = [(m, strict) for m in llm.MODELS for strict in (True, False)]
    for c in sorted(cands, key=lambda c: (not c.get('owner'), -len(c['targets']), c['site'])):
        hit = cache.get('site:' + c['site'])
        spent = budget['tokens'] + llm.USAGE['tokens'] - start
        if hit and hit.get('ver') == llm.CACHE_VER and hit.get('h') == c['hash'] and now - hit.get('at', 0) < REUSE:
            v = hit.get('v')
            stats['cached'] += 1
        elif not key or stop or asked >= SITE_PER_RUN or spent >= llm.DAY_TOKENS:
            stats['deferred'] += 1
            deferred.add(c['site'])
            continue
        else:
            asked += 1
            v = None
            for model, strict in attempts:
                if model in limited:  # rate limited earlier in this run: try the other model
                    continue
                try:
                    if calls:
                        sleep(SITE_PAUSE)
                    calls += 1
                    v = llm.ask_site(c['site'], sorted(c['targets']), c['context'], key, model, strict)
                    break
                except HTTPError as e:
                    if e.code == 429:
                        limited.add(model)
                        continue
                    if e.code not in (400, 404, 422):
                        break
                except (OSError, ValueError, KeyError, IndexError, TypeError):
                    break
            stop = len(limited) == len(llm.MODELS)
            if v is None:
                stats['failed'] += 1
                deferred.add(c['site'])
                continue
            stats['asked'] += 1
            cache['site:' + c['site']] = {'at': int(now), 'ver': llm.CACHE_VER, 'h': c['hash'], 'v': v}
        found = make_cards(c, v, now)
        stats['confirmed' if found else 'rejected'] += 1
        cards.extend(found)
    budget['tokens'] += llm.USAGE['tokens'] - start
    llm._write(cache)
    if stop:
        stats['rate_limited'] += 1
    return cards, stats, deferred
