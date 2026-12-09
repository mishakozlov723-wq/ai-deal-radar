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
CACHE_VER = 2          # bump when prompt/schema rules tighten so old verdicts re-run
REJECT_CONFIDENCE = 0.6
DAY_TOKENS = 150_000   # site checks stop here; Groq's free daily token limit is shared with card checks
USAGE = {'tokens': 0}  # tokens used by this process (from the API's usage field)

SYSTEM = """You review snippets found by a deal-tracking bot. Decide whether the text describes a REAL, USABLE FREE benefit \
that a new user can get now and use with the model named by the user: free credits, a free trial (any length, even 1 day), \
free tokens/requests, a promo code, or free access.

Return only a JSON object:
{"is_offer": bool, "model_ok": bool, "direct_model_free": bool, "is_byok": bool, "is_own_service": bool, "worth_it": bool,
 "needs_payment": bool, "no_card": bool or null,
 "benefit_ru": string, "note_ru": string, "expires": "YYYY-MM-DD" or null, "confidence": number 0..1}

Rules:
- is_offer=false for price lists, paid plans, benchmarks, comparisons, news, contests/giveaways, waitlists, and offers that ended.
- is_own_service=false for blog posts, guides, reviews, or aggregator lists describing OTHER sites or workarounds instead of offering the service itself.
- is_byok=true if the tool/gateway is free but requires the user to bring their own OpenAI/Anthropic API key (BYOK).
- model_ok=false or direct_model_free=false when the free tier/credits apply only to smaller/other models (e.g. Llama, DeepSeek, Flash, Sonnet) while the named model requires payment.
- worth_it=true for ANY real free trial (even 1 day / 24 hours), meaningful credits (>= $1), or meaningful usage (>= 10 messages/requests or >= 50k tokens). worth_it=false for tiny crumbs like 1-3 free messages, "first reply free", or < $1 credits.
- needs_payment=true ONLY when an upfront payment, deposit, top-up, purchase or paid subscription is required before receiving the benefit; \
needs_payment=false for a free trial that asks for a card without charging during the trial (set no_card=false in that case).
- no_card=true only if the text says no card is required; false if a card/payment method is required to start; otherwise null.
- benefit_ru: short Russian phrase, e.g. "10 $ бесплатных кредитов", "Бесплатно 7 дней", "1 млн бесплатных токенов". Max 60 chars.
- note_ru: one short neutral Russian sentence with the key condition (who gets it, how). No marketing, no emojis. Max 140 chars.
- Judge only by the text. If unsure, lower the confidence."""

SITE_SYSTEM = """You check one website for a deal-tracking bot. The user gives excerpts from several pages \
of one site and the target models found on it. Decide whether a NEW user can use at least one target model \
now without paying: a free plan, a free trial (any length, even 1 day), free credits or tokens, or a promo code.

Return only a JSON object:
{"is_offer": bool, "models": [target names, exact strings], "kind": "trial"|"free"|"credits"|"tokens"|"promo",
 "trial_days": integer or null, "direct_model_free": bool, "is_byok": bool, "is_own_service": bool, "worth_it": bool,
 "needs_payment": bool, "no_card": bool or null,
 "benefit_ru": string, "note_ru": string, "confidence": number 0..1}

Rules:
- Put a model in "models" ONLY if the excerpts clearly show THAT model itself is usable on the free plan or in the trial. Combine \
facts from different pages: "the trial is the full Max plan" + "Opus is in the Max plan" means Opus is in the \
trial; "all models in all plans" + a trial means every listed target model.
- TRAP: Many gateways have "free models" (Llama/DeepSeek/Flash) AND list Opus/Astra for paid API balance. If the excerpts do NOT confirm the target model is included in the free tier/credits/trial, set direct_model_free=false and leave it out.
- is_byok=true if the site is a free UI/gateway/wrapper where the user must supply their own Anthropic/OpenAI API key.
- is_own_service=false if the site is a blog, news site, guide, or aggregator list of other sites.
- worth_it=true for ANY real free trial (even 1 day / 24 hours), meaningful credits (>= $1), or meaningful usage (>= 10 messages/requests or >= 50k tokens). worth_it=false for tiny teasers like 1-3 free messages, "first answer free", or < $1 credits.
- is_offer=false when no target model is usable for free, or for demos on request, waitlists, contests and discounts on paid plans.
- needs_payment=true ONLY when an upfront payment, deposit or top-up is required before the benefit can be used; \
needs_payment=false for a free trial that asks for a card without charging during the trial (set no_card=false in that case).
- no_card=true only if the text says no card is needed; false if a card/payment method is required to start; otherwise null.
- benefit_ru: short Russian phrase, e.g. "Бесплатно 7 дней", "5 $ бесплатных кредитов". Max 60 chars.
- note_ru: one short neutral Russian sentence with the key condition (plan, limits). No marketing. Max 140 chars.
- Judge only by the excerpts. If unsure, lower the confidence."""


def _read():
    try:
        return json.loads(CACHE.read_text(encoding='utf8')) if CACHE.exists() else {}
    except ValueError:
        return {}


def _write(cache):
    CACHE.write_text(json.dumps(cache, ensure_ascii=False, sort_keys=True) + '\n', encoding='utf8')


def _budget(cache, now):
    """Today's token count in the cache (key '_budget'); resets at 00:00 UTC."""
    day = dt.datetime.fromtimestamp(now, dt.timezone.utc).strftime('%Y-%m-%d')
    b = cache.get('_budget') if isinstance(cache.get('_budget'), dict) else {}
    if b.get('day') != day:
        b = {'day': day, 'tokens': 0}
    b['at'] = int(now)
    cache['_budget'] = b
    return b


def parse(content):
    m = re.search(r'\{.*\}', content or '', re.S)
    if not m:
        return None
    try:
        v = json.loads(m.group())
    except ValueError:
        return None
    return v if isinstance(v, dict) and isinstance(v.get('is_offer'), bool) else None


def _chat(system, user, key, model=MODELS[0], strict=True, max_tokens=900):
    body = {'model': model, 'temperature': 0, 'max_tokens': max_tokens,
            'messages': [{'role': 'system', 'content': system}, {'role': 'user', 'content': user}]}
    if strict:
        body.update(reasoning_effort='low', response_format={'type': 'json_object'})
    raw = fetch(URL, data=json.dumps(body).encode(), timeout=40,
                headers={'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json'})
    data = json.loads(raw)
    USAGE['tokens'] += int((data.get('usage') or {}).get('total_tokens') or 0)
    return parse(data['choices'][0]['message'].get('content'))


def ask(card, key, model=MODELS[0], strict=True):
    user = (f"Model: {card['product']}\nSite: {card.get('domain')}\nURL: {card.get('url')}\n"
            f"Detector guess: {card.get('benefit')}\n\nText:\n{card.get('context') or card.get('snippet') or ''}")
    return _chat(SYSTEM, user, key, model, strict)


def ask_site(site, targets, context, key, model=MODELS[0], strict=True):
    user = f"Site: {site}\nTarget models found on the site: {', '.join(targets)}\n\nExcerpts:\n{context}"
    return _chat(SITE_SYSTEM, user, key, model, strict, max_tokens=1200)


def apply(card, v):
    """Returns the updated card, or None when the model rejects it with confidence."""
    if not v:
        return card
    conf = float(v.get('confidence') or 0)
    rejected = (not v.get('is_offer') or v.get('model_ok') is False
                or v.get('direct_model_free') is False or v.get('is_byok') is True
                or v.get('is_own_service') is False or v.get('worth_it') is False)
    if rejected and conf >= REJECT_CONFIDENCE:
        return None
    c = dict(card)
    if isinstance(v.get('needs_payment'), bool):
        c['needs_payment'] = v['needs_payment']
    if isinstance(v.get('no_card'), bool):
        c['no_card'] = v['no_card']
        if v['no_card'] is False:
            c['card_required'] = True
            c['score'] = int(c.get('score', 55)) - 25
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
    start = USAGE['tokens']
    out, asked, calls, stop = [], 0, 0, False
    for card in sorted(cards, key=lambda c: -c.get('score', 0)):
        if card.get('site_judged'):  # already a verdict on the whole site (sitecheck.py)
            out.append(card)
            continue
        hit = cache.get(card['id'])
        if hit and hit.get('ver') == CACHE_VER and now - hit.get('at', 0) < REUSE:
            v = hit.get('v')
        elif stop or asked >= PER_RUN:
            out.append(dict(card, unverified=True))
            continue
        else:
            asked += 1
            v = None
            for attempt in ((MODELS[0], True), (MODELS[0], False), (MODELS[1], False)):
                try:
                    if calls:
                        sleep(PAUSE)
                    calls += 1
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
                cache[card['id']] = {'at': int(now), 'ver': CACHE_VER, 'v': v}
        c = apply(card, v)
        if c:
            out.append(c if v is not None else dict(c, unverified=True))
    _budget(cache, now)['tokens'] += USAGE['tokens'] - start
    cache = {k: x for k, x in cache.items() if isinstance(x, dict) and now - x.get('at', 0) < 30 * 86400}
    _write(cache)
    print('LLM: asked=%d cached=%d kept=%d of %d%s' % (asked, len(cache), len(out), len(cards), ' (rate limited)' if stop else ''))
    return out
