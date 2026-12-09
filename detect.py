"""Offer detection.

A card is created only when, inside one short window of text:
  * a target model is named (Claude Opus >= 5.5, GPT Astra >= 6.2), and
  * a concrete free benefit is stated (credits, free tokens, trial, free access, promo code), and
  * nothing between them points to another model or a restriction ("except", "paid only", ...).

Pages without dates are treated as evergreen: the card gets the date it was first seen,
never a fake "announced today" date (the old code prefixed 'Launch offer:' to every sentence).
"""
import datetime as dt
import hashlib
import re
import threading
from collections import Counter
from urllib.parse import urlsplit

WINDOW = 3 * 86400   # dated announcements older than this are ignored
RADIUS = 220         # max distance (chars) between the model name and the benefit

# family -> (minimum version, display template, highest plausible major version)
TARGETS = {'opus': ((5, 5), 'Claude Opus {}', 7), 'astra': ((6, 2), 'GPT-{} Astra', 8)}

_V = r'(\d{1,2})(?:[.\-_](\d{1,2}))?(?![\d%]|[.,]\d)'
MODEL = re.compile(
    r'(?i)(?<![\w.])(?:'
    r'(?:claude[\s_-]*)?opus[\s_-]*' + _V +
    r'|claude[\s_-]*' + _V + r'[\s_-]*opus' +
    r'|gpt[\s_-]*' + _V + r'[\s_-]*astra' +
    r'|astra[\s_-]*' + _V +
    r')(?!\w)')

NUM = r'(\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)'
GIFT = r'(?:free|bonus|trial|promo(?:tional)?|sign[\s-]?up|welcome|starter|complimentary|gift(?:ed)?|launch|starting)'
QTY = r'(\d[\d,.]*\s*(?:[kmb]\b|million|thousand)?)'
UNITS = r'(tokens?|requests?|messages?|calls?|generations?|queries|prompts?)'

BENEFITS = [
    ('credits', re.compile(r'(?i)\$\s?' + NUM + r'\s*(?:usd\s*)?(?:(?:in|of|worth of|worth)\s+)?(?:' + GIFT + r'\s+)+(?:api\s+|usage\s+|inference\s+)?credits?\b')),
    ('credits', re.compile(r'(?i)' + NUM + r'\s*(?:usd|dollars?|\$)\s+(?:(?:in|of|worth of)\s+)?(?:' + GIFT + r'\s+)+(?:api\s+)?credits?\b')),
    ('credits', re.compile(r'(?i)(?:' + GIFT + r'\s+)+(?:api\s+)?credits?\s+(?:worth\s+|of\s+|up to\s+)?\$\s?' + NUM)),
    ('credits', re.compile(r'(?i)\$\s?' + NUM + r'\s+(?:in\s+)?credits?\s+(?:for free|on us|free)\b')),
    ('credits', re.compile(r'(?i)\b(?:get|receive|claim|grab|enjoy|gives? you)\s+\$\s?' + NUM + r'\s+(?:(?:in|of)\s+)?(?:(?:free|bonus|api)\s+)*(?:credits?|to spend|on us|for free)\b')),
    ('tokens', re.compile(r'(?i)' + QTY + r'\s+free\s+' + UNITS + r'\b')),
    ('tokens', re.compile(r'(?i)\bfree\s+' + QTY + r'\s+' + UNITS + r'\b')),
    ('trial', re.compile(r'(?i)\b(\d{1,3})[\s-]*(day|week|month)s?\s+(?:of\s+)?free(?:\s+trial)?\b')),
    ('trial', re.compile(r'(?i)\bfree\s+trial\s+(?:of|for)\s+(\d{1,3})\s+(day|week|month)s?\b')),
    ('trial', re.compile(r'(?i)\bfree\s+for\s+(?:the\s+(?:next|first)\s+)?(\d{1,3})\s+(hour|day|week|month)s?\b')),
    ('promo', re.compile(r'(?:[Pp]romo(?:tional)?|[Cc]oupon|[Vv]oucher|[Rr]edeem)\s*(?:[Cc]ode)?\s*[:\-]?\s*["“«\']?([A-Z0-9][A-Z0-9_-]{3,23})\b')),
    ('promo', re.compile(r'(?i:use|enter|apply|with)\s+(?i:the\s+)?(?i:code)\s*[:\-]?\s*["“«\']?([A-Z0-9][A-Z0-9_-]{3,23})\b')),
    ('free', re.compile(r'(?i)\b(?:free|unlimited free|no-cost|complimentary)\s+access\b')),
    ('free', re.compile(r'(?i)\b(?:is|are|now|completely|totally)\s+free\b(?!\s*(?:plan|tier)\b)')),
    ('free', re.compile(r'(?i)\b(?:use|try|access|chat with|run)\b(?:[^.\n]|\.(?=\d)){0,40}?\bfor free\b')),
    ('free', re.compile(r'(?i)\b(?:available|included|unlocked)\s+(?:for free|on (?:the |our )?free\s+(?:plan|tier))\b')),
]
PRIORITY = {'credits': 0, 'tokens': 1, 'trial': 2, 'promo': 3, 'free': 4}
CODE_STOP = {'FREE', 'CODE', 'HERE', 'TODAY', 'PROMO', 'OFFER', 'APPLY', 'NOW', 'BELOW', 'ABOVE', 'CREDITS', 'TRIAL', 'BONUS', 'LINK'}

OTHER = re.compile(r'(?i)\b(?:sonnet|haiku|gemini|gpt-?[345](?:\.\d+)?(?:o|-?mini|-?nano|-?turbo)?|o[1-4](?:-mini|-pro)?|llama|mistral|mixtral|deepseek|qwen|grok|kimi|glm|flash|mini|nano)\b')
SCOPE_SEP = re.compile(r'(?i)\b(?:however|but|separately|whereas|instead|compared? (?:to|with)|versus|vs\.?)\b')
BLOCK = re.compile(
    r"(?i)\b(?:not (?:eligible|included|available|applicable|valid|supported|covered)|exclud\w*|except(?:ing)?"
    r"|(?:does|do)(?:n't| not) (?:include|apply|cover|work)|cannot be used|can't be used"
    r"|paid[\s-]*(?:only|plans? only|users only)|(?:pro|paid|premium|enterprise|business) (?:plans? |users |subscribers? |customers )?only"
    r"|only (?:on|for|with) (?:paid|pro|premium|enterprise)|expired|has ended|ended on|no longer|discontinued|sold out"
    r"|waitlist|coming soon|last (?:year|month)|was (?:free|available))\b")
LAUNCH = re.compile(
    r"(?i)\b(?:we(?:'re| are) (?:launching|offering|giving)|we(?:'ve| have)? (?:just )?(?:launched|started|introduced)"
    r"|launch (?:promo|offer|bonus|week)|starting today|for the next \d+ days|limited[\s-]time|for a limited time|today only|this week only)\b")
NO_PAY = re.compile(r"(?i)\b(?:no|without(?: a| any)?|zero)\s+(?:minimum\s+|upfront\s+)?(?:credit\s+card|card|deposit|top[\s-]?up|purchase|payment)s?(?:\s+(?:is\s+)?(?:required|needed))?")
PAY = re.compile(
    r"(?i)(?:\b(?:after|upon|with|requires?|required|must|need to|once you)\s+(?:make\s+|a\s+|your\s+|first\s+|minimum\s+|initial\s+|an?\s+)*(?:\$\s?\d+\s+)?(?:deposit|top[\s-]?up|purchase|recharge)"
    r"|\b(?:deposit|top[\s-]?up|recharge|add)\s+(?:at least\s+|of\s+|min(?:imum)?\s+)?\$\s?\d+"
    r"|\bcredit card (?:is )?required|пополнени\w*|пополнит\w*|充值)")
NO_CARD = re.compile(r"(?i)\bno (?:credit )?card (?:is )?(?:required|needed)|\bwithout (?:a )?(?:credit )?card\b|\bno credit card\b")
ALL_MODELS = re.compile(r'(?i)\b(?:all|every|any)\s+(?:available\s+|supported\s+|our\s+)?models?\b')
FREE_PLAN = re.compile(r'(?i)\bfree(?:\s+(?:plan|tier))?\s*[:\-]?\s*\$\s?0\b|\bfree (?:plan|tier)\b')
PAID_HEAD = re.compile(r'(?i)\b(?:team|enterprise|pro|business|starter|plus|premium|scale|growth)\s+(?:plan\s+)?\$\s*\d')
PLAIN_CREDITS = re.compile(r'(?i)\$\s?' + NUM + r'\s*(?:in\s+|of\s+)?(?:\w+\s+)?credits?\b')

MONTHS = {'jan': 1, 'feb': 2, 'mar': 3, 'apr': 4, 'may': 5, 'jun': 6, 'jul': 7, 'aug': 8, 'sep': 9, 'oct': 10, 'nov': 11, 'dec': 12,
          'янв': 1, 'фев': 2, 'мар': 3, 'апр': 4, 'мая': 5, 'май': 5, 'июн': 6, 'июл': 7, 'авг': 8, 'сен': 9, 'окт': 10, 'ноя': 11, 'дек': 12}
EXPIRY = re.compile(
    r'(?i)\b(?:until|till|through|thru|ends?(?: on)?|expires?(?: on)?|valid (?:until|through|till)|by|before|до)\s+'
    r'(?:(\d{4})-(\d{2})-(\d{2})|([a-zа-яё]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(\d{4}))?'
    r'|(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?([a-zа-яё]{3,9})\.?(?:,?\s+(\d{4}))?|(\d{1,2})\.(\d{1,2})\.(\d{4}))')

# Why candidates were dropped. Printed after every run, so the rules can be tuned on real data.
STATS = Counter()
SAMPLES = []      # near misses: a target model with a benefit nearby, rejected by a rule
MAX_SAMPLES = 15
_LOCK = threading.Lock()  # find() runs in thread pools


def _note(key, sample=None):
    with _LOCK:
        STATS[key] += 1
        if sample and len(SAMPLES) < MAX_SAMPLES:
            SAMPLES.append(sample)


def reset_stats():
    with _LOCK:
        STATS.clear()
        SAMPLES.clear()


_TRANS = str.maketrans({'‑': '-', '–': '-', '—': '-', '‐': '-', '’': "'", '‘': "'", '\u00a0': ' ', '＄': '$', '\u202f': ' '})


def normalize(text):
    t = (text or '').translate(_TRANS)
    t = re.sub(r'(?i)не распространяется|не действует|не входит|это не\b|не является бесплатн\w*|не бесплатн\w*|в обход ограничений|только (?:для )?платн\w*|акция (?:закончилась|завершена)|不适用|不支持|不是免费|非免费|已结束|仅限付费', ' excluded ', t)
    t = re.sub(r'(?i)с сегодняшнего дня|сегодня запускаем|стартовая акция|на старте|今日起|上线福利|限时活动', ' starting today ', t)
    gift = lambda m: ' $' + m[1].replace(',', '.') + ' in free credits '
    t = re.sub(r'(?i)(\d+(?:[.,]\d+)?)\s*(?:\$|доллар\w*|usd)\s+(?:на (?:баланс|сч[её]т)|бонус\w*|в подарок|бесплатно)', gift, t)
    t = re.sub(r'(?i)\$\s?(\d+(?:[.,]\d+)?)\s+(?:на (?:баланс|сч[её]т)|бонус\w*|в подарок)', gift, t)
    t = re.sub(r'(?:注册即送|赠送|赠|送)\s*(\d+(?:\.\d+)?)\s*(?:美元|刀)(?:额度)?', r' $\1 in free credits ', t)
    t = re.sub(r'(?i)(\d+)\s*(?:бесплатных токенов|免费令牌)', r' \1 free tokens ', t)
    t = re.sub(r'(?i)(\d+)\s*(?:дн(?:ей|я|ь)\s+бесплатно|天免费)', r' \1-day free trial ', t)
    t = re.sub(r'(?i)пробн\w+ (?:период|доступ) (?:на )?(\d+) дн\w*', r' \1-day free trial ', t)
    t = re.sub(r'(?i)бесплатн\w+ доступ', ' free access ', t)
    t = re.sub(r'(?i)без (?:привязки )?карты|无需信用卡', ' no credit card required ', t)
    t = re.sub(r'(?i)промокод', ' promo code ', t)
    return re.sub(r'([㐀-鿿])(?=[A-Za-z0-9$])|(?<=[A-Za-z0-9])([㐀-鿿])', lambda m: (m[1] + ' ') if m[1] else (' ' + m[2]), t)


def model_of(m):
    g = m.groups()
    for fam, a, b in (('opus', 0, 1), ('opus', 2, 3), ('astra', 4, 5), ('astra', 6, 7)):
        if g[a]:
            major, minor = int(g[a]), g[b]
            break
    else:
        return None
    lo, tpl, cap = TARGETS[fam]
    if major > cap:
        return None
    if minor is None:
        if not lo[0] < major:
            return None
        ver = (major,)
    else:
        ver = (major, int(minor))
        if ver < lo:
            return None
    return fam, tpl.format('.'.join(map(str, ver)))


def parse_expiry(text, now):
    m = EXPIRY.search(text)
    if not m:
        return None
    g = m.groups()
    try:
        if g[0]:
            y, mo, d = int(g[0]), int(g[1]), int(g[2])
        elif g[3]:
            mo, d, y = MONTHS.get(g[3][:3].lower()), int(g[4]), g[5] and int(g[5])
        elif g[6]:
            d, mo, y = int(g[6]), MONTHS.get(g[7][:3].lower()), g[8] and int(g[8])
        else:
            d, mo, y = int(g[9]), int(g[10]), int(g[11])
        if not mo:
            return None
        ref = dt.datetime.fromtimestamp(now, dt.timezone.utc)
        explicit = bool(y)
        y = y or ref.year
        end = dt.datetime(y, mo, d, 23, 59, 59, tzinfo=dt.timezone.utc).timestamp()
        if not explicit and end < now - 60 * 86400:
            end = dt.datetime(y + 1, mo, d, 23, 59, 59, tzinfo=dt.timezone.utc).timestamp()
        return int(end)
    except (ValueError, TypeError, OverflowError):
        return None


def needs_payment(text):
    return bool(PAY.search(NO_PAY.sub(' ', text or '')))


def plural(n, one, few, many):
    m10, m100 = n % 10, n % 100
    return one if m10 == 1 and m100 != 11 else few if 2 <= m10 <= 4 and not 12 <= m100 <= 14 else many


def _num(s):
    s = s.replace(',', '')
    return s[:-3] if s.endswith('.00') else s


def benefit_text(kind, b):
    if kind == 'credits':
        return _num(b[1]) + ' $ бесплатных кредитов', None
    if kind == 'tokens':
        unit = b[2].lower()
        word = ('бесплатных токенов' if unit.startswith('token') else 'бесплатных сообщений' if unit.startswith('message')
                else 'бесплатных генераций' if unit.startswith('generation') else 'бесплатных запросов')
        return ' '.join(b[1].split()) + ' ' + word, None
    if kind == 'trial':
        n, unit = int(b[1]), b[2].lower()
        days = n / 24 if unit == 'hour' else n * {'day': 1, 'week': 7, 'month': 30}[unit]
        forms = {'hour': ('час', 'часа', 'часов'), 'day': ('день', 'дня', 'дней'),
                 'week': ('неделю', 'недели', 'недель'), 'month': ('месяц', 'месяца', 'месяцев')}[unit]
        return f'Бесплатно {n} {plural(n, *forms)}', days
    if kind == 'promo':
        return 'Промокод ' + b[1], None
    return 'Бесплатный доступ', None


def _code(m):
    c = m[1]
    return c if c not in CODE_STOP and (re.search(r'\d', c) or len(c) >= 5) else None


def _snippet(t, s, e):
    a, z = max(0, s - 140), min(len(t), e + 140)
    out = ' '.join(t[a:z].split())
    return ('…' if a else '') + out[:360] + ('…' if z < len(t) else '')


SENT_END = re.compile(r'[.!?](?!\d)|\n|[。！？]')


def sentence(t, pos):
    a = 0
    for x in SENT_END.finditer(t, max(0, pos - 400), pos):
        a = x.end()
    z = SENT_END.search(t, pos)
    return a, (z.start() if z else len(t))


def card_id(site, product, kind, value):
    return hashlib.sha256(f'{site}|{product}|{kind}|{value}'.encode()).hexdigest()


def _make(t, m_span, b_span, kind, b, name, fam, url, site, now, stamp, source, extra_score=0, scope=''):
    lo, hi = max(0, min(m_span[0], b_span[0]) - 260), max(m_span[1], b_span[1]) + 260
    ctx = t[lo:hi]
    expires = parse_expiry(ctx, now)
    if expires and expires <= now:
        return None
    value, trial_days = benefit_text(kind, b)
    code = _code(b) if kind == 'promo' else None
    if kind == 'promo' and not code:
        return None
    if not code:
        for _, rx in [x for x in BENEFITS if x[0] == 'promo']:
            p = rx.search(ctx)
            if p and _code(p):
                code = _code(p)
                break
    pay, no_card, launch = needs_payment(ctx), bool(NO_CARD.search(ctx)), bool(LAUNCH.search(ctx))
    dist = abs(b_span[0] - m_span[0])
    score = (55 + 15 * launch + 10 * no_card + 10 * bool(stamp) + 5 * bool(expires) + 5 * bool(code)
             - 35 * pay - 5 * (kind == 'free') - min(dist, 220) // 22 + extra_score)
    benefit = value + scope
    return dict(id=card_id(site, name, kind, value), product=name, family=fam, kind=kind, benefit=benefit,
                code=code, url=url, domain=urlsplit(url).hostname, site=site, source=source or url,
                stamp=int(stamp) if stamp else None, found=int(now), expires=expires, trial_days=trial_days,
                needs_payment=pay, no_card=no_card, launch=launch, score=int(score),
                snippet=_snippet(t, min(m_span[0], b_span[0]), max(m_span[1], b_span[1])),
                context=' '.join(t[max(0, lo - 200):hi + 200].split())[:1400])


def find(text, url, site, now, stamp=None, source=None):
    """Cards for target models in one text. stamp = publication time for dated sources."""
    if stamp is not None and not 0 <= now - stamp <= WINDOW:
        _note('text_outside_window')
        return []
    t = normalize(text)
    out = {}
    for m in MODEL.finditer(t):
        mod = model_of(m)
        if not mod:
            _note('model_not_target')
            continue
        _note('model_target')
        fam, name = mod
        lo, hi = max(0, m.start() - RADIUS), min(len(t), m.end() + RADIUS)
        best = None
        miss = None  # closest rejected benefit: (dist, reason, kind, span)
        for kind, rx in BENEFITS:
            for b in rx.finditer(t, lo, hi):
                if b.start() >= m.end():
                    gap, dist = t[m.end():b.start()], b.start() - m.end()
                elif b.end() <= m.start():
                    gap, dist = t[b.end():m.start()], m.start() - b.end()
                else:
                    gap, dist = '', 0
                if dist > RADIUS or gap.count('\n') > 4:
                    continue
                if OTHER.search(gap) or SCOPE_SEP.search(gap) or MODEL.search(gap):
                    why = 'other_model_between'
                elif BLOCK.search(gap) or BLOCK.search(t[max(0, b.start() - 70):b.end() + 70]) or BLOCK.search(t[max(0, m.start() - 40):m.end() + 40]):
                    why = 'restriction_nearby'
                elif kind == 'promo' and not _code(b):
                    why = 'promo_without_code'
                else:
                    sa, sz = sentence(t, b.start())
                    same = sa <= m.start() < sz or sa < m.end() <= sz
                    # the benefit belongs to another sentence/model
                    why = 'other_sentence' if not same and (kind == 'free' or OTHER.search(t[sa:sz])) else None
                if why:
                    if miss is None or dist < miss[0]:
                        miss = (dist, why, kind, b.span())
                    continue
                rank = (PRIORITY[kind], dist)
                if best is None or rank < best[0]:
                    best = (rank, kind, b)
        if not best:
            if miss:
                _, why, kind, span = miss
                _note('near_miss:' + why, dict(reason=why, model=name, kind=kind, url=url,
                                               text=_snippet(t, min(m.start(), span[0]), max(m.end(), span[1]))[:300]))
            else:
                _note('no_benefit_nearby')
            continue
        _, kind, b = best
        c = _make(t, m.span(), b.span(), kind, b, name, fam, url, site, now, stamp, source)
        if c:
            out[c['id']] = c
            _note('card')
        else:
            _note('dropped_expired_or_no_code')
    return list(out.values())


def find_site(pages, site, now):
    """Evergreen pages of one site: direct matches + an explicit 'every model' free grant
    joined with a target model listed somewhere on the same site."""
    cards = {}
    for u, txt in pages.items():
        for c in find(txt, u, site, now):
            cards[c['id']] = c
    listed = {}
    for u, txt in pages.items():
        t = normalize(txt)
        for m in MODEL.finditer(t):
            mod = model_of(m)
            if mod and not BLOCK.search(t[max(0, m.start() - 70):m.end() + 70]):
                listed.setdefault(mod[1], (mod[0], u))
    have = {c['product'] for c in cards.values()}
    todo = {k: v for k, v in listed.items() if k not in have}
    if not todo:
        return list(cards.values())
    for u, txt in pages.items():
        t = normalize(txt)
        grants = []
        for f in FREE_PLAN.finditer(t):
            seg = t[f.start():f.start() + 550]
            cut = PAID_HEAD.search(seg, 1)
            seg = seg[:cut.start()] if cut else seg
            if ALL_MODELS.search(seg) and not BLOCK.search(seg):
                c = PLAIN_CREDITS.search(seg)
                if c:
                    grants.append((f.start() + c.start(), f.start() + c.end(), c))
        for a in ALL_MODELS.finditer(t):
            seg_lo = max(0, a.start() - 200)
            seg = t[seg_lo:a.end() + 200]
            if BLOCK.search(seg) or not re.search(r'(?i)(?:access to|valid for|usable (?:on|with)|redeemable for|apply to|use (?:on|with)|works with)\s+(?:all|every|any)', seg):
                continue
            for kind, rx in BENEFITS[:5]:
                c = rx.search(seg)
                if c:
                    grants.append((seg_lo + c.start(), seg_lo + c.end(), c))
                    break
        if not grants:
            continue
        s, e, g = grants[0]
        for name, (fam, mu) in todo.items():
            c = _make(t, (s, e), (s, e), 'credits', g, name, fam, u, site, now, None, None,
                      extra_score=-10, scope=' (на все модели)')
            if c:
                c['model_source'] = mu
                cards[c['id']] = c
        break
    return list(cards.values())


# ---------------------------------------------------------------- site-level evidence
# Platforms (chat workspaces, gateways) state the trial on one page and list the models on
# another, often on a help subdomain ("Try the full Max plan free for 7 days" on /pricing,
# "Claude 5.5 Opus" in the help center). The window rules above cannot join those facts;
# these helpers gather them for one LLM verdict per site (sitecheck.py).
WEAK_MODEL = re.compile(r'(?i)\bclaude[\s_-]+opus\b(?![\s_-]*\d)|\bgpt[\s_-]+astra\b')
FREE_HINT = re.compile(
    r'(?i)\bfree[\s-]+trial\b|\btry\b[^.\n]{0,24}?\bfree\b|\bstart(?:ed)?\s+(?:for\s+)?free\b'
    r'|\bfree\s+(?:plan|tier|forever|access|credits?|tokens?|usage)\b|\bno\s+credit\s+card\b'
    r'|\b\d{1,3}[\s-]*(?:day|week|month)s?\s+(?:free|trial)\b|\bkostenlos\w*|\bgratis\b'
    r'|бесплатн\w*|пробн\w+|免费|试用|\$\s?0\b')
PLAN_HINT = re.compile(
    r'(?i)\b(?:max|pro|plus|premium|ultra|business|team|enterprise|starter)[\s-]*(?:plan|tarif|tier|subscription|abo)\b'
    r'|\breserved for\b|\bvorbehalten\b|\bincluded in\b|\bin (?:all|every) plans?\b|\bin allen tarifen\b')
WINDOW_MAX = 700


def site_evidence(pages):
    """-> (targets {name: (family, url)}, weak, free) over all pages of one site.
    weak: an unversioned "Claude Opus"/"GPT Astra" (worth reading the model pages)."""
    targets, weak, free = {}, False, False
    for u, txt in pages.items():
        t = normalize(txt)
        for m in MODEL.finditer(t):
            mod = model_of(m)
            if mod:
                targets.setdefault(mod[1], (mod[0], u))
        weak = weak or bool(WEAK_MODEL.search(t))
        free = free or bool(FREE_HINT.search(t))
    return targets, weak, free


def condense(pages, limit=4200, pad=160):
    """Text windows around target models, free hints and plan rules of all pages, most useful
    first, at most `limit` characters, printed in page order."""
    texts = [(u, normalize(txt)) for u, txt in pages.items()]
    windows = []
    for i, (u, t) in enumerate(texts):
        spans = []
        for prio, rx in ((0, MODEL), (1, FREE_HINT), (2, PLAN_HINT), (3, WEAK_MODEL)):
            for m in rx.finditer(t):
                if rx is MODEL and not model_of(m):
                    continue
                spans.append((max(0, m.start() - pad), min(len(t), m.end() + pad), prio))
        merged = []
        for a, b, p in sorted(spans):
            if merged and a <= merged[-1][1] and b - merged[-1][0] <= WINDOW_MAX:
                merged[-1][1], merged[-1][2] = max(merged[-1][1], b), min(merged[-1][2], p)
            else:
                merged.append([a, b, p])
        windows += [(p, i, a, b) for a, b, p in merged]
    picked, used = [], 0
    for p, i, a, b in sorted(windows):
        piece = ' '.join(texts[i][1][a:b].split())[:max(0, limit - used)]
        if len(piece) < 40:
            break
        picked.append((i, a, piece))
        used += len(piece)
    out, last = [], None
    for i, a, piece in sorted(picked):
        if i != last:
            out.append('[' + texts[i][0] + ']')
            last = i
        out.append('… ' + piece)
    return '\n'.join(out)


_CRUMB_USD = re.compile(r'(?i)(?:\$\s*(\d+(?:[.,]\d+)?)|(\d+(?:[.,]\d+)?)\s*(?:\$|usd|доллар))')
_CRUMB_TINY = re.compile(r'(?i)\b(?:перв(?:ый|ые|ая|ое)\s+(?:ответ|запрос|сообщени)|[1-9]\s*(?:бесплатн\w*\s+)?(?:раз(?:а)?|запрос(?:а|ов)?|вызов(?:а|ов)?|сообщени[йяе]|ответ(?:а|ов)?)\b(?!\s*(?:тыс|млн|k\b|m\b|в\s*день)))')


def is_crumb(c):
    """Drop tiny teasers (< $1 credits, 1-9 free messages/replies). Never drops trials."""
    kind = c.get('kind')
    if kind == 'trial':
        return False
    text = str(c.get('benefit') or '')
    if kind == 'credits':
        m = _CRUMB_USD.search(text)
        if m:
            raw = (m[1] or m[2]).replace(',', '.')
            try:
                if float(raw) < 1.0:
                    return True
            except ValueError:
                pass
    if _CRUMB_TINY.search(text):
        return True
    return False


def describe(c):
    """Short Russian facts line for the catalog and Telegram."""
    day = lambda ts: dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime('%d.%m.%Y')
    parts = [('Объявлено ' + day(c['stamp'])) if c.get('stamp') else ('Найдено на сайте ' + day(c.get('found') or 0))]
    if c.get('expires'):
        parts.append('Действует до ' + day(c['expires']))
    if c.get('needs_payment'):
        parts.append('Похоже, нужна оплата или пополнение')
    elif c.get('card_required'):
        parts.append('Требуется привязка карты')
    elif c.get('no_card'):
        parts.append('Карта не нужна')
    if c.get('code'):
        parts.append('Промокод ' + c['code'])
    parts.append('Активацию бот не проверял')
    return '. '.join(parts) + '.'
