"""Shared HTTP and text helpers for the radar (the cloud workflow is the only runner)."""
import html
import re
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def request(url, payload=None):
    data = None if payload is None else urlencode(payload).encode()
    with urlopen(Request(url, data=data, headers={'User-Agent': 'AI-Deal-Radar/1.0'}), timeout=18) as r:
        return r.read(4_000_000)


def clean(s):
    return ' '.join(html.unescape(re.sub('<[^>]+>', ' ', s or '')).split())
