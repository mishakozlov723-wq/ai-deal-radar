"""Second opinion from an LLM (Groq, free tier) on every new candidate.

The regex detector finds candidates; the model confirms that the text really offers
a free benefit usable with the target model, extracts the payment condition and
writes a short neutral Russian note. Verdicts are cached per card id, so each
candidate costs one request. Without GROQ_API_KEY, or on any API error, cards are
kept exactly as the detector produced them. With a key, a card the model could not
check in this run (rate limit, budget, API error) gets unverified=True: it stays in the
catalog, but notifications wait until the model has confirmed it.
"""
import datetime as dt
import json
import os
import re
import time
from pathlib import Path
from urllib.error import HTTPError

from net import fetch

ROOT = Path(__file__).resolve().parent
CACHE = ROOT / 'llm.json'
URL = 'https://api.groq.com/openai/v1/chat/completions'
MODELS = ['openai/gpt-oss-120b', 'openai/gpt-oss-20b']
PER_RUN = 25           # Groq free plan: ~30 requests/min, ~1000/day for gpt-oss-120b
PAUSE = 2.2            # seconds between requests
REUSE = 7 * 86400      # re-ask about the same card after a week
REJECT_CONFIDENCE = 0.6

SYSTEM = """You review snippets found by a deal-tracking bot. Decide whether the text describes a FREE benefit \
that a person can get now and use with the model named by the user: free credits, a free trial, free \
tokens/requests, a promo code, or free access.

Return only a JSON object:
{"is_offer": bool, "model_ok": bool, "needs_payment": bool, "no_card": bool or null,
 "benefit_ru": string, "note_ru": string, "expires": "YYYY-MM-DD" or null, "confidence": number 0..1}

Rules:
- is_offer=false for price lists, paid plans, benchmarks, comparisons, news or tutorials without a free benefit, \
contests/giveaways, and offers that ended.
- model_ok=false when the benefit clearly applies to other models or excludes the named model.
- needs_payment=true when a deposit, top-up, purchase or paid subscription is required to receive the benefit.
- no_card=true only if the text says no card is required; false if a card is required; otherwise null.
- benefit_ru: short Russian phrase, e.g. "10 $ бесплатных кредитов", "Бесплатно 7 дней", "1 млн бесплатных токенов". Max 60 chars.
- note_ru: one short neutral Russian sentence with the key condition (who gets it, how). No marketing, no emojis. Max 140 chars.
- Judge only by the text. If unsure, lower the confidence."""


def _read():
    try:
        return json.loads(CACHE.read_text(encoding='utf8')) if CACHE.exists() else {}
    except ValueError:
        return {}


def parse(content):
    m = re.search(r'\{.*\}', content or '', re.S)
    if not m:
        return None
    try:
        v = json.loads(m.group())
    except ValueError:
        return None
    return v if isinstance(v, dict) and isinstance(v.get('is_offer'), bool) else None


def ask(card, key, model=MODELS[0], strict=True):
    user = (f"Model: {card['product']}\nSite: {card.get('domain')}\nURL: {card.get('url')}\n"
            f"Detector guess: {card.get('benefit')}\n\nText:\n{card.get('context') or card.get('snippet') or ''}")
    body = {'model': model, 'temperature': 0, 'max_tokens': 900,
            'messages': [{'role': 'system', 'content': SYSTEM}, {'role': 'user', 'content': user}]}
    if strict:
        body.update(reasoning_effort='low', response_format={'type': 'json_object'})
    raw = fetch(URL, data=json.dumps(body).encode(), timeout=40,
                headers={'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json'})
    return parse(json.loads(raw)['choices'][0]['message'].get('content'))


def apply(card, v):
    """Returns the updated card, or None when the model rejects it with confidence."""
    if not v:
        return card
    conf = float(v.get('confidence') or 0)
    if (not v.get('is_offer') or v.get('model_ok') is False) and conf >= REJECT_CONFIDENCE:
        return None
    c = dict(card)
    if isinstance(v.get('needs_payment'), bool):
        c['needs_payment'] = v['needs_payment']
    if isinstance(v.get('no_card'), bool):
        c['no_card'] = v['no_card']
    b = str(v.get('benefit_ru') or '').strip()
    if 3 <= len(b) <= 60:
        c['benefit'] = b[:1].upper() + b[1:]
    n = str(v.get('note_ru') or '').strip()
    if 10 <= len(n) <= 200:
        c['ai_note'] = n
    try:
        e = dt.datetime.strptime(str(v.get('expires')), '%Y-%m-%d').replace(hour=23, minute=59, second=59, tzinfo=dt.timezone.utc)
        c['expires'] = int(e.timestamp())
    except ValueError:
        pass
    c['ai'] = round(conf, 2)
    return c


def judge(cards, now, key=None, sleep=time.sleep):
    key = key or os.environ.get('GROQ_API_KEY')
    if not key:
        return cards
    cache = _read()
    out, asked, stop = [], 0, False
    for card in sorted(cards, key=lambda c: -c.get('score', 0)):
        hit = cache.get(card['id'])
        if hit and now - hit.get('at', 0) < REUSE:
            v = hit.get('v')
        elif stop or asked >= PER_RUN:
            out.append(dict(card, unverified=True))
            continue
        else:
            v = None
            for attempt in ((MODELS[0], True), (MODELS[0], False), (MODELS[1], False)):
                try:
                    if asked:
                        sleep(PAUSE)
                    asked += 1
                    v = ask(card, key, *attempt)
                    break
                except HTTPError as e:
                    if e.code == 429:
                        stop = True
                        break
                    if e.code not in (400, 404, 422):
                        break
                except (OSError, ValueError, KeyError, IndexError, TypeError):
                    break
            if v is not None:
                cache[card['id']] = {'at': int(now), 'v': v}
        c = apply(card, v)
        if c:
            out.append(c if v is not None else dict(c, unverified=True))
    cache = {k: x for k, x in cache.items() if now - x.get('at', 0) < 30 * 86400}
    CACHE.write_text(json.dumps(cache, ensure_ascii=False, sort_keys=True) + '\n', encoding='utf8')
    print('LLM: asked=%d cached=%d kept=%d of %d%s' % (asked, len(cache), len(out), len(cards), ' (rate limited)' if stop else ''))
    return out
