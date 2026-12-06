import re
from urllib.parse import urlsplit


def reported_paywall(card):
    # Reported after attempting redemption. Scope to this provider and bonus only.
    host=(urlsplit(card.get('url','')).hostname or '').removeprefix('www.')
    return host=='nrouter.ai' and bool(re.search(r'\b100\s*\$|\$\s*100\b',card['benefit']))


def needs_payment(text):
    text=re.sub(r'(?i)(?:no|without (?:a )?)\s*(?:minimum )?(?:deposit|top[- ]?up|purchase)(?: (?:is )?required)?','',text)
    return bool(re.search(r'(?i)(?:after|upon|requires?|must make|minimum|сначала|после|минимальное)\s+(?:a |your |first |minimum |initial |первого )*(?:\$\s*\d+\s*)?(?:deposit|top[- ]?up|purchase|пополнени\w*)|(?:deposit|top[- ]?up)\s+(?:at least |of )?\$\s*\d+\s+(?:to (?:unlock|claim|activate|get)|required)',text))