import re
import hashlib
from urllib.parse import urlsplit


def reported_paywall(card):
    # Reported after attempting redemption. Scope to this provider and bonus only.
    host=(urlsplit(card.get('url','')).hostname or '').removeprefix('www.')
    return host=='nrouter.ai' and bool(re.search(r'\b100\s*\$|\$\s*100\b',card['benefit']))


def needs_payment(text):
    text=re.sub(r'(?i)(?:no|without (?:a )?)\s*(?:minimum )?(?:deposit|top[- ]?up|purchase)(?: (?:is )?required)?','',text)
    return bool(re.search(r'(?i)(?:after|upon|requires?|must make|minimum|сначала|после|минимальное)\s+(?:a |your |first |minimum |initial |первого )*(?:\$\s*\d+\s*)?(?:deposit|top[- ]?up|purchase|пополнени\w*)|(?:deposit|top[- ]?up)\s+(?:at least |of )?\$\s*\d+\s+(?:to (?:unlock|claim|activate|get)|required)',text))


def lead(pages,site,now):
    # Keep an actual offer signal, without requiring model and bonus in one sentence.
    all_text=' '.join(pages.values())
    if not re.search(r'(?i)\b(?:claude|opus|astra|chatgpt|llms?|language models?|ai gateway|ai models?)\b|大模型|нейросет',all_text):return None
    patterns=[('credits',r'(?i)\$\s*(\d+(?:\.\d+)?)\s+(?:(?:in|of)\s+)?(?:free|bonus|trial|signup|complimentary|promotional)\s+(?:api\s+)?credits?', 'Бонус на счёт: {} $'),('trial',r'(?i)\b(\d+)\s*[- ]day\s+free trial','Пробный доступ: {} дн.'),('credits',r'(?i)\b(?:free (?:api |starter )?credits|signup (?:bonus|credits)|бонус на баланс|赠送额度)\b','На сайте упоминаются бонусные кредиты'),('trial',r'(?i)\bfree trial\b|пробный период|免费试用','На сайте упоминается пробный доступ')]
    for kind,pattern,template in patterns:
        for url,text in pages.items():
            for m in re.finditer(pattern,text):
                ctx=text[max(0,m.start()-60):m.end()+60]
                if re.search(r"(?i)(?:no |not offer |not provide |ended|expired|discontinued|no longer|cancel your|не предостав|завершена)",ctx.replace('no credit card','')):continue
                value=template.format(m[1]) if m.lastindex else template
                key=hashlib.sha256(f'lead:{site}:{kind}:{value}'.encode()).hexdigest()
                return dict(id=key,kind=kind,product=site,benefit=value,conditions='Для ручной проверки: не подтверждено, что бонус покрывает Opus 5.5+ или Astra 6.2+. Условия оплаты неизвестны.',url=url,domain=urlsplit(url).hostname,stamp=now,expires=None,tier='Для проверки')


def present(c):
    c=dict(c)
    if reported_paywall(c):
        c.update(benefit='100 $ бонусом после пополнения на 5 $',conditions='По проверке пользователя: сначала нужно внести 5 $. Регистрация сложная.',tier='Нужно пополнение')
    elif c.get('payment_signal') or needs_payment(c.get('conditions','')):
        c.update(tier='Возможен платёж',conditions='На странице упоминается оплата или пополнение. '+c['conditions'])
    else:c.setdefault('tier','Для проверки')
    return c