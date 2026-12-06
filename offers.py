"""Convert published offer terms into short Russian cards; never relay raw news."""
import base64
import hashlib
import re
from html.parser import HTMLParser
from urllib.error import HTTPError
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


BRANDS = {
    'Claude': ('claude.ai', 'anthropic.com'), 'ChatGPT': ('chatgpt.com', 'openai.com'),
    'Gemini': ('gemini.google.com', 'blog.google', 'one.google.com'), 'Perplexity': ('perplexity.ai',),
    'Cursor': ('cursor.com',), 'Windsurf': ('windsurf.com', 'devin.ai'), 'Kiro': ('kiro.dev',),
    'GitHub Copilot': ('github.blog', 'github.com', 'docs.github.com'), 'JetBrains AI': ('jetbrains.com',),
    'OpenRouter': ('openrouter.ai',), 'Poe': ('poe.com',), 'Replit': ('replit.com', 'blog.replit.com'),
    'Runway': ('runwayml.com',), 'Midjourney': ('midjourney.com',), 'ElevenLabs': ('elevenlabs.io',),
    'Deepgram': ('deepgram.com',), 'Speechmatics': ('speechmatics.com',), 'AssemblyAI': ('assemblyai.com',),
    'Suno': ('suno.com',), 'DeepSeek': ('deepseek.com',), 'Kling': ('klingai.com',),
    'Fireworks AI': ('fireworks.ai',), 'Together AI': ('together.ai',), 'Lovable': ('lovable.dev',),
    'Runpod': ('runpod.io',), 'Vercel AI Gateway': ('vercel.com',), 'Workers AI': ('blog.cloudflare.com',),
    'Mistral': ('mistral.ai',), 'Grok': ('x.ai', 'grok.com'), 'Hugging Face': ('huggingface.co',),
}
HOSTS = {host for hosts in BRANDS.values() for host in hosts} | {
    'airtel.in', 'airtel.com', 'education.github.com', 'paypal.com', 'samsung.com', 't-mobile.com',
    'notion.com', 'digitalocean.com', 'nvidia.com', 'microsoft.com', 'adobe.com', 'asus.com',
}
NEGATIVE = re.compile(r"free cash flow|doesn.t (?:currently )?offer free trials|free trial (?:has )?ended|promotion has ended|offer (?:has )?expired|how to cancel|акция (?:уже )?завершена|раздача закончилась|розыгрыш|sweepstakes|giveaway contest|no longer (?:available|offered)|free trial alternatives", re.I)


def safe_url(raw):
    if not isinstance(raw, str) or len(raw) > 2048 or re.search(r'[\s\\\x00-\x1f]', raw):
        return None
    try:
        parts = urlsplit(raw)
        host = (parts.hostname or '').lower()
        if parts.scheme != 'https' or parts.username or parts.password or parts.port not in (None, 443):
            return None
    except ValueError:
        return None
    if host.removeprefix('www.') not in HOSTS:
        return None
    query = [(k,v) for k,v in parse_qsl(parts.query, keep_blank_values=True) if not k.lower().startswith('utm_')]
    # Forwarders, user-hosted pages and referral links aren't offer documents.
    if query or re.search(r'(?i)/(?:redir(?:ect)?|go|out|referral|invite|login|oauth)(?:/|$)', parts.path):
        return None
    if host.removeprefix('www.') == 'github.com' and not parts.path.startswith('/features/copilot'):
        return None
    if host.removeprefix('www.') == 'huggingface.co' and not parts.path.startswith('/blog/'):
        return None
    return urlunsplit(('https', host, parts.path or '/', urlencode(query), ''))


def direct_url(raw):
    direct = safe_url(raw)
    if direct:
        return direct
    # Older Google News feed entries embed the publisher's URL. Opaque IDs stay out.
    if not isinstance(raw, str) or not raw.startswith('https://news.google.com/rss/articles/'):
        return None
    encoded = urlsplit(raw).path.rsplit('/', 1)[-1][:3000]
    try:
        data = base64.urlsafe_b64decode(encoded + '=' * (-len(encoded) % 4))
        match = re.search(rb'https://[!-~]+', data)
        return safe_url(match.group().decode('ascii')) if match else None
    except ValueError:
        return None


class Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hidden = 0
        self.words = []

    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style', 'noscript', 'template'):
            self.hidden += 1

    def handle_endtag(self, tag):
        if tag in ('script', 'style', 'noscript', 'template'):
            self.hidden = max(0, self.hidden - 1)

    def handle_data(self, data):
        if not self.hidden:
            self.words.append(data)


class CheckedRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = safe_url(newurl)
        if not target:
            raise ValueError('Ссылка ведёт через посредника')
        return super().redirect_request(req, fp, code, msg, headers, target)


def page(url):
    """Return canonical target and visible terms. Propagate transient failures for retry."""
    target = safe_url(url)
    if not target:
        return '', ''
    try:
        req = Request(target, headers={'User-Agent': 'AI-Deal-Radar/2.0', 'Accept-Language': 'en,ru;q=0.8'})
        with build_opener(CheckedRedirect()).open(req, timeout=8) as response:
            final = safe_url(response.geturl())
            if not final or response.headers.get_content_type() != 'text/html':
                return '', ''
            parser = Text()
            parser.feed(response.read(2_000_000).decode(response.headers.get_content_charset() or 'utf-8', 'replace'))
            return final, ' '.join(' '.join(parser.words).split())
    except HTTPError as err:
        if err.code in (404, 410):
            return '', ''
        raise


# Match the benefit AND the material conditions; a changed offer stops matching.
PARTNERS = (
    ('Deepgram', 'credits', 'https://deepgram.com/pricing',
     (r'free \$200 credit', r'no credit card (?:is )?required', r'it does not expire', r'nova-3 transcription'),
     '200 $ на распознавание речи, в том числе моделью Nova-3',
     'Бонус при регистрации. Карта не нужна, срок действия кредитов не ограничен.'),
    ('Kiro Pro', 'trial', 'https://kiro.dev/pricing/',
     (r'first (?:time you )?upgrade', r'rest of (?:that|the) month (?:is )?free', r'500 trial credits', r'within 12 months', r'requires a valid credit card', r'first bill arrives on the 1st', r'pro \(\$20/month\)'),
     'Редактор с ИИ бесплатно до конца месяца и 500 пробных кредитов',
     'Только первый переход на Pro. Нужна карта. С 1-го числа следующего месяца — 20 $ в месяц. Кредиты действуют 12 месяцев.'),
    ('Speechmatics', 'credits', 'https://www.speechmatics.com/pricing',
     (r'start free\s*.\s*\$100 in credits', r'sign-up bonus.{0,85}last 12 months', r'free tier.{0,45}(?:paused|stopped)'),
     '100 $ на распознавание речи при регистрации',
     'Бонус действует 12 месяцев. На бесплатном тарифе по исчерпании кредитов доступ приостанавливается. Требование к карте при регистрации не подтверждено.'),
)


def make(product, kind, benefit, conditions, url, now, source):
    stamp = int(now)
    uid = hashlib.sha256(f'{product}|{benefit}|{url}'.encode()).hexdigest()
    return dict(id=uid, product=product, kind=kind, benefit=benefit, conditions=conditions,
                url=url, domain=urlsplit(url).hostname, stamp=stamp, expires=None, source=source)


def partner_card(spec, url, text, now):
    product, kind, original, markers, benefit, conditions = spec
    if url == original and all(re.search(pat, text, re.I) for pat in markers):
        return make(product, kind, benefit, conditions, url, now, 'Условия сервиса')


FREE_CREDIT = re.compile(r'\$(\d+(?:[.,]\d{1,2})?)\s+(?:in\s+|of\s+)?(?:free|bonus|trial|promotional|complimentary)\s+(?:api\s+)?credits?\b', re.I)
TRIAL = re.compile(r'\b(\d{1,3})[ -](day|week|month)s?(?:[ -]free trial|(?: of)? free (?:access|trial)|[ -]trial for free)', re.I)
FREE_CODE = re.compile(r'(?:promo(?:tional)? code|use (?:the )?code)\s*[:“" ]+([A-Z0-9][A-Z0-9_-]{2,24})\b')
RU_CREDIT = re.compile(r'(\d+(?:[.,]\d{1,2})?)\s*(?:\$|доллар\w*)\s+(?:в виде |на баланс |в подарок |бесплатн\w* кредит\w*)', re.I)
RU_TRIAL = re.compile(r'\b(\d{1,3})\s+(дн(?:я|ей)|день|недел[июья]|месяц\w*)\s+(?:бесплатно|в подарок)', re.I)


def infer(text):
    credit = FREE_CREDIT.search(text) or RU_CREDIT.search(text)
    if credit:
        return 'credits', f'{credit[1].replace(".", ",")} $ бесплатных кредитов'
    trial = TRIAL.search(text) or RU_TRIAL.search(text)
    if trial:
        unit = trial[2].lower()
        label = 'дн.' if unit.startswith(('day', 'дн', 'день')) else 'нед.' if unit.startswith(('week', 'нед')) else 'мес.'
        return 'trial', f'Пробный доступ на {trial[1]} {label}'
    code = FREE_CODE.search(text)
    if code and re.search(r'100% off|free access|полностью бесплатно', text, re.I):
        return 'promo', f'Бесплатный доступ по промокоду {code[1]}'


def feed_card(row, url, visible_text):
    _, _, title, body, stamp = row
    snippet = title + ' ' + body
    if NEGATIVE.search(snippet) or not safe_url(url) or urlsplit(url).path in ('', '/'):
        return None
    # Couple the named service to the advertised value in BOTH the feed and the landing page.
    for product in BRANDS:
        brand = re.compile(r'(?<!\w)' + re.escape(product) + r'(?!\w)', re.I)
        hit = brand.search(snippet)
        if not hit:
            continue
        claim = infer(snippet[max(0,hit.start()-100):hit.end()+160])
        if not claim:
            continue
        for mention in brand.finditer(visible_text):
            terms = visible_text[max(0,mention.start()-100):mention.end()+200]
            if infer(terms) != claim or NEGATIVE.search(terms):
                continue
            card = ('Карта не нужна по условиям акции.' if re.search(r'no credit card (?:is )?required|без (?:банковской )?карты', terms, re.I)
                    else 'Требование к карте не подтверждено.')
            note = ' Проверьте на странице, кому доступна акция и начнутся ли списания.'
            return make(product, *claim, card + note, url, stamp, 'Публикация со ссылкой на условия')
    return None