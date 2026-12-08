"""HTTP fetching and visible-text extraction (stdlib only).

- fetch(): trusted JSON/feeds APIs.
- page(): untrusted web pages; only public HTTPS hosts, redirects are followed
  but every hop is re-validated (the old code refused all redirects, so most
  sites were marked "unreadable").
"""
import html
import ipaddress
import json
import re
import socket
import threading
import time
from html.parser import HTMLParser
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

UA = 'Mozilla/5.0 (compatible; AI-Deal-Radar/4.0; +https://github.com/mishakozlov723-wq/ai-deal-radar)'
BROWSER_UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36'
READER = 'https://r.jina.ai/'   # renders JS pages, returns markdown with links; free, no key
READER_MAX = 30                 # per run; the free tier allows about 20 requests a minute
READER_GAP = 3.2                # seconds between reader calls
READER_STATS = {'n': 0, 'last': 0.0}
_READER_LOCK = threading.Lock()
MD_LINK = re.compile(r'\]\((https?://[^)\s]+)\)')
HIDDEN = {'script', 'style', 'noscript', 'template', 'svg'}
BLOCK_TAGS = {'p', 'div', 'li', 'ul', 'ol', 'tr', 'td', 'th', 'table', 'section', 'article', 'header',
              'footer', 'main', 'aside', 'nav', 'br', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'dt', 'dd', 'blockquote'}


def clean(s):
    return ' '.join(html.unescape(re.sub('<[^>]+>', ' ', s or '')).split())


def hostname(url):
    try:
        u = urlsplit(url or '')
        if u.scheme != 'https' or u.username or u.password:
            return None
        return u.hostname
    except ValueError:
        return None


def public_host(host):
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        return False
    try:
        return bool(infos) and all(ipaddress.ip_address(i[4][0]).is_global for i in infos)
    except ValueError:
        return False


def _allowed(url, check_ip=True):
    host = hostname(url)
    try:
        port = urlsplit(url).port
    except ValueError:
        return False
    return bool(host) and port in (None, 443) and (not check_ip or public_host(host))


class SafeRedirect(HTTPRedirectHandler):
    max_redirections = 5

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        newurl = urljoin(req.full_url, newurl)
        if not _allowed(newurl):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(req, timeout):
    try:
        return build_opener(SafeRedirect()).open(req, timeout=timeout)
    except HTTPError as e:
        e.close()  # avoids "I/O operation on closed file" noise at shutdown
        raise


def fetch(url, limit=4_000_000, timeout=15, headers=None, data=None):
    h = {'User-Agent': UA}
    h.update(headers or {})
    with _open(Request(url, data=data, headers=h), timeout) as r:
        raw = r.read(limit + 1)
    if len(raw) > limit:
        raise ValueError('response too large')
    return raw


def _json_strings(value, out, budget=400):
    if len(out) >= budget:
        return
    if isinstance(value, str):
        s = value.strip()
        if 3 <= len(s) <= 600 and re.search(r'[A-Za-zА-Яа-я一-鿿]', s) and not s.startswith(('http', '/', '{', '<')):
            out.append(s)
    elif isinstance(value, dict):
        for v in value.values():
            _json_strings(v, out, budget)
    elif isinstance(value, list):
        for v in value:
            _json_strings(v, out, budget)


class Text(HTMLParser):
    """Visible text + JSON islands (Next.js/ld+json) + meta descriptions."""

    def __init__(self, base='', anchors=None):
        super().__init__(convert_charrefs=True)
        self.base, self.anchors = base, anchors
        self.hidden = 0
        self.words = []
        self.json_buf = None
        self.extra = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == 'script' and (a.get('type') or '').lower() in ('application/json', 'application/ld+json'):
            self.json_buf = []
        if tag in HIDDEN:
            self.hidden += 1
        if tag == 'meta' and (a.get('name') or a.get('property') or '').lower() in ('description', 'og:description', 'twitter:description'):
            if a.get('content'):
                self.extra.append(a['content'])
        if tag in BLOCK_TAGS:
            self.words.append('\n')
        if tag == 'a' and self.anchors is not None and a.get('href'):
            self.anchors.add(urljoin(self.base, a['href']))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag in HIDDEN:
            self.hidden = max(0, self.hidden - 1)

    def handle_endtag(self, tag):
        if tag == 'script' and self.json_buf is not None:
            try:
                found = []
                _json_strings(json.loads(''.join(self.json_buf)), found)
                self.extra.extend(found)
            except ValueError:
                pass
            self.json_buf = None
        if tag in HIDDEN:
            self.hidden = max(0, self.hidden - 1)
        if tag in BLOCK_TAGS:
            self.words.append('\n')

    def handle_data(self, data):
        if self.json_buf is not None:
            self.json_buf.append(data)
        elif not self.hidden:
            self.words.append(data)

    def text(self):
        body = ''.join(w if w == '\n' else ' ' + w + ' ' for w in self.words)
        lines = [' '.join(l.split()) for l in body.split('\n')]
        lines = [l for l in lines if l]
        lines += [' '.join(e.split()) for e in self.extra]
        return '\n'.join(lines)


def html_text(raw, base='', anchors=None):
    p = Text(base, anchors)
    p.feed(raw)
    p.close()
    return p.text()


def reader(url, anchors=None, timeout=30):
    """Rendered text of a public HTTPS page through Jina Reader ('' when the run's budget is
    used up). Markdown links go to `anchors`, like page() does with <a href>."""
    if not _allowed(url, check_ip=False):
        return ''
    with _READER_LOCK:
        if READER_STATS['n'] >= READER_MAX:
            return ''
        READER_STATS['n'] += 1
        wait = READER_STATS['last'] + READER_GAP - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        READER_STATS['last'] = time.monotonic()
    text = fetch(READER + url, 2_000_000, timeout, headers={'X-Retain-Images': 'none'}).decode('utf-8', 'replace')
    if anchors is not None:
        anchors.update(m[1] for m in MD_LINK.finditer(text))
    return text


def page(url, anchors=None, limit=2_000_000, timeout=8):
    """Return visible text of a public HTTPS HTML page ('' when not HTML)."""
    if not _allowed(url):
        return ''
    req = Request(url, headers={'User-Agent': UA, 'Accept': 'text/html,application/xhtml+xml',
                                'Accept-Language': 'en;q=1, ru;q=0.8'})
    with _open(req, timeout) as r:
        if r.headers.get_content_type() not in ('text/html', 'application/xhtml+xml'):
            return ''
        final = r.geturl()
        charset = r.headers.get_content_charset() or 'utf-8'
        raw = r.read(limit)
    try:
        doc = raw.decode(charset, 'replace')
    except LookupError:
        doc = raw.decode('utf-8', 'replace')
    return html_text(doc, final, anchors)
