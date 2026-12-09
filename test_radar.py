import unittest

from cloud import DAY, select

NOW = 1796600000  # 2026-12-07


def find(text, stamp=None):
    from detect import find as f
    return f(text, 'https://example.org/promo', 'example.org', NOW, stamp=stamp)


class Detection(unittest.TestCase):
    def test_targets(self):
        self.assertTrue(find('$5 in free credits for Claude Opus 5.5'))
        self.assertTrue(find('GPT-6.10 Astra gets 500 free tokens'))
        self.assertTrue(find('Opus 6 now free for everyone'))
        for s in ('200 free tokens for Nova-3', '$5 in free credits for Opus 5.4', '500 free tokens for GPT-6.2 Sol',
                  'Opus 5.5 excluded from $5 in free credits', 'Opus 5.5 vs GPT-6 Astra 98.4%', 'Astra DB free tier available'):
            self.assertFalse(find(s), s)

    def test_benefit_must_belong_to_target_model(self):
        self.assertFalse(find('Sign up and get $10 in credits. Claude Sonnet 5 is free. Opus 5.5 costs $15/M.'))
        self.assertFalse(find('Claude Opus 5.5 is available on our Pro plan only. Free tier gets 100 free requests.'))
        self.assertFalse(find('Free tier: Gemini 3 Flash is free. Claude Opus 5.5 available.'))

    def test_kinds_and_details(self):
        c = find('Try Claude Opus 5.5 for free this week, no credit card required. Offer ends December 20.')[0]
        self.assertEqual((c['kind'], c['no_card']), ('free', True))
        self.assertTrue(c['expires'] > NOW)
        c = find('Opus 5.5: free for 7 days with promo code OPUS55')[0]
        self.assertEqual((c['kind'], c['trial_days'], c['code']), ('trial', 7, 'OPUS55'))
        self.assertIsNone(c['expires'])  # a trial length is not the end of the offer
        self.assertFalse(find('Claude Opus 5.5 was free until November 1, 2026'))

    def test_payment(self):
        from detect import needs_payment
        self.assertTrue(needs_payment('Bonus after your first $5 deposit'))
        self.assertFalse(needs_payment('No minimum deposit required'))
        self.assertTrue(find('Get $100 bonus credits for Opus 5.5 after your first $5 deposit')[0]['needs_payment'])

    def test_multilingual(self):
        self.assertTrue(find('Стартовая акция: Claude Opus 5.5 получает 5 долларов на баланс'))
        self.assertTrue(find('今日起 Claude Opus 5.5 注册即送5美元额度'))
        self.assertFalse(find('今日起 Claude Opus 5.5 不适用 注册即送5美元额度'))
        self.assertFalse(find('Это не free access к Opus 5.5, а пробный период в обход ограничений.'))
        self.assertFalse(find('Claude Opus 5.5 不是免费额度'))

    def test_dated_window(self):
        self.assertTrue(find('$5 in free credits for Claude Opus 5.5', stamp=NOW - 3600))
        self.assertFalse(find('$5 in free credits for Claude Opus 5.5', stamp=NOW - 4 * DAY))

    def test_free_plan_and_model_page(self):
        from detect import find_site
        pages = {'https://example.org/pricing': 'Free $0 / month $ 10 in credits every month Every model Starter $ 20',
                 'https://example.org/models/showcase': 'Opus 5.5 vs GPT-6 Astra 98.4%'}
        self.assertEqual([c['product'] for c in find_site(pages, 'example.org', NOW)], ['Claude Opus 5.5'])
        pages['https://example.org/pricing'] = 'Free $0 Starter $ 20 Every model $10 in credits'
        self.assertFalse(find_site(pages, 'example.org', NOW))

    def test_diagnostics(self):
        import detect
        detect.reset_stats()
        self.assertFalse(find('Opus 5.5 excluded from $5 in free credits'))
        self.assertFalse(find('Opus 5.4 gets $5 in free credits'))
        self.assertFalse(find('Claude Opus 5.5 is great.'))
        self.assertTrue(find('$5 in free credits for Claude Opus 5.5'))
        self.assertFalse(find('$5 in free credits for Claude Opus 5.5', stamp=NOW - 10 * DAY))
        s = detect.STATS
        self.assertEqual(s['near_miss:restriction_nearby'], 1)
        self.assertEqual(s['model_not_target'], 1)
        self.assertEqual(s['no_benefit_nearby'], 1)
        self.assertEqual(s['card'], 1)
        self.assertEqual(s['text_outside_window'], 1)
        self.assertEqual(detect.SAMPLES[0]['reason'], 'restriction_nearby')
        self.assertIn('Opus 5.5', detect.SAMPLES[0]['text'])

    def test_diagnostics_output_is_log_safe(self):
        import cloud, detect, io, contextlib, os, tempfile
        detect.reset_stats()
        find('::warning::fake Opus 5.5 excluded from $5 in free credits | x')
        with tempfile.NamedTemporaryFile('r', suffix='.md', delete=False) as f:
            path = f.name
        old = os.environ.get('GITHUB_STEP_SUMMARY')
        os.environ['GITHUB_STEP_SUMMARY'] = path
        try:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                cloud.diagnostics()
            with open(path, encoding='utf8') as f:
                md = f.read()
        finally:
            os.unlink(path)
            if old is None:
                os.environ.pop('GITHUB_STEP_SUMMARY')
            else:
                os.environ['GITHUB_STEP_SUMMARY'] = old
        self.assertNotIn('::warning::', out.getvalue())
        self.assertIn('Near miss [restriction_nearby]', out.getvalue())
        self.assertIn('### Near misses', md)
        self.assertIn('\\|', md)

    def test_crumb_filter_keeps_all_trials_and_drops_teasers(self):
        from detect import is_crumb
        self.assertTrue(is_crumb({'kind': 'credits', 'benefit': '0.20 $ бесплатных кредитов'}))
        self.assertTrue(is_crumb({'kind': 'credits', 'benefit': '$0.50 бесплатных кредитов'}))
        self.assertTrue(is_crumb({'kind': 'free', 'benefit': 'Бесплатно 2 раза'}))
        self.assertTrue(is_crumb({'kind': 'free', 'benefit': 'Первый ответ бесплатно'}))
        self.assertTrue(is_crumb({'kind': 'tokens', 'benefit': '1 бесплатный запрос в минуту'}))
        self.assertFalse(is_crumb({'kind': 'credits', 'benefit': '5 $ бесплатных кредитов'}))
        self.assertFalse(is_crumb({'kind': 'tokens', 'benefit': '50 бесплатных запросов'}))
        self.assertFalse(is_crumb({'kind': 'tokens', 'benefit': '1 млн бесплатных токенов'}))
        self.assertFalse(is_crumb({'kind': 'trial', 'benefit': 'Бесплатно 1 день'}))
        self.assertFalse(is_crumb({'kind': 'trial', 'benefit': 'Бесплатно 12 часов'}))

    def test_overrides(self):
        from cloud import present
        rules = [{'domain': 'nrouter.ai', 'benefit_re': r'\b100\b', 'needs_payment': True, 'note': 'x'}]
        c = find('Get $100 in free credits for Claude Opus 5.5')[0]
        c.update(url='https://nrouter.ai/m', domain='nrouter.ai')
        self.assertFalse(present(c, rules)['free'])
        self.assertTrue(present(dict(c, domain='other.ai'), rules)['free'])


class Sources(unittest.TestCase):
    def test_junk_hosts(self):
        from scout import links, valid_host
        for h in ('example.com', 'internal-api.service', 'sentry.example.com', 'slack.com', 'api.stripe.com', 'foo.js'):
            self.assertFalse(valid_host(h), h)
        self.assertTrue(valid_host('nrouter.ai'))
        self.assertEqual(list(links('LLM gateway https://www.openrouter.ai/models and https://t.me/demo_bot')),
                         ['openrouter.ai', 't.me/demo_bot'])

    def test_rotating_provider_search(self):
        from discovery import provider_batch
        names = list(map(str, range(327)))
        seen, cursor = set(), 0
        for _ in range(28):  # any spacing between runs: the cursor is stored, not derived from the clock
            batch, cursor = provider_batch(names, cursor)
            self.assertEqual(len(batch), 12)
            seen.update(batch)
        self.assertEqual(set(names), seen)
        self.assertEqual(provider_batch([], 5), ([], 0))
        self.assertEqual(provider_batch(names, 10 ** 6)[0][0], names[10 ** 6 % 327])

    def test_rotation_state(self):
        import discovery, tempfile, pathlib
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / 'rotation.json'
            self.assertEqual(discovery._rotation(p), {})
            discovery._rotation(p, {'providers': 24})
            self.assertEqual(discovery._rotation(p)['providers'], 24)
            p.write_text('garbage')
            self.assertEqual(discovery._rotation(p), {})

    def test_feed_publication_time_not_edited_time(self):
        from discovery import parse_feed
        from datetime import datetime, timezone
        now = datetime(2026, 12, 6, tzinfo=timezone.utc).timestamp()
        xml = '<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Launch</title><link href="https://example.org/offer"/><published>2026-12-05T00:00:00Z</published><summary>Credits</summary></entry></feed>'
        self.assertEqual(len(parse_feed(xml, now)), 1)
        self.assertFalse(parse_feed(xml.replace('published', 'updated'), now))
        self.assertFalse(parse_feed(xml.replace('2026-12-05', '2025-12-05'), now))

    def test_html_text(self):
        from net import html_text
        anchors = set()
        t = html_text('<html><head><meta name="description" content="Opus 5.5 free"><script>x=1</script>'
                      '<script type="application/json">{"a":"$5 in free credits"}</script></head>'
                      '<body><p>Hello</p><a href="/pricing">p</a></body></html>', 'https://a.io/', anchors)
        self.assertIn('Hello', t)
        self.assertIn('$5 in free credits', t)
        self.assertNotIn('x=1', t)
        self.assertEqual(anchors, {'https://a.io/pricing'})

    def test_scout_offer_owner(self):
        from scout import owner
        self.assertEqual(owner({'domain': 'www.example.com'}), 'example.com')
        self.assertEqual(owner({'domain': 't.me', 'site': 't.me/demo_bot'}), 't.me/demo_bot')


class Bot(unittest.TestCase):
    def test_digest_message(self):
        from cloud import digest_message
        c = find('$5 in free credits for Claude Opus 5.5, no credit card required')[0]
        text, markup = digest_message([c])
        self.assertIn('Новая акция', text)
        self.assertIn('без карты', text)
        buttons = [b for row in markup['inline_keyboard'] for b in row]
        self.assertEqual(buttons[0]['callback_data'], 'd:' + c['id'][:16] + ':h')
        self.assertTrue(all(len(b.get('callback_data', '').encode()) <= 64 for b in buttons))
        self.assertTrue(any('web_app' in b for b in buttons))

    def test_sync_secret_matches_worker(self):
        from cloud import sync_secret
        import hashlib
        self.assertEqual(sync_secret('t'), hashlib.sha256(b'sync:t').hexdigest())

    def test_digest_selection(self):
        cards = [dict(id=str(i), expires=None, score=60) for i in range(7)]
        now = 10 * DAY
        self.assertEqual(len(select(cards, {}, now)), 5)
        self.assertEqual(select(cards, {'sent': {'0': now}}, now)[0]['id'], '1')
        self.assertFalse(select([dict(id='e', expires=now, score=60)], {}, now))
        self.assertFalse(select([dict(id='p', expires=None, score=60, needs_payment=True)], {}, now))
        self.assertFalse(select([dict(id='cr', expires=None, score=60, card_required=True)], {}, now))
        self.assertFalse(select([dict(id='w', expires=None, score=20)], {}, now))
        self.assertFalse(select([dict(id='u', expires=None, score=60, unverified=True)], {}, now))

    def test_sent_history_pruned_but_live_kept(self):
        from cloud import prune_sent, KEEP_SENT
        now = 100 * DAY
        sent = {'old': now - KEEP_SENT - 1, 'recent': now - DAY, 'old_live': now - KEEP_SENT - 1}
        self.assertEqual(prune_sent(sent, {'old_live'}, now), {'recent': now - DAY, 'old_live': now - KEEP_SENT - 1})

    def test_context_not_published(self):
        from cloud import present, dedupe
        c = find('$5 in free credits for Claude Opus 5.5')[0]
        self.assertIn('context', c)
        self.assertNotIn('context', present(c))
        d = dedupe([{'site': 'a.io', 'product': 'Claude Opus 5.5', 'score': 70},
                    {'site': 'help.a.io', 'product': 'Claude Opus 5.5', 'score': 50},
                    {'site': 'a.io', 'product': 'GPT-6.2 Astra', 'score': 60}])
        self.assertEqual([(x['site'], x['product'], x['score']) for x in d],
                         [('a.io', 'Claude Opus 5.5', 70), ('a.io', 'GPT-6.2 Astra', 60)])


class LLM(unittest.TestCase):
    def setUp(self):
        import llm, tempfile, pathlib
        self.llm = llm
        self.tmp = tempfile.TemporaryDirectory()
        self.old = llm.CACHE
        llm.CACHE = pathlib.Path(self.tmp.name) / 'llm.json'

    def tearDown(self):
        self.llm.CACHE = self.old
        self.tmp.cleanup()

    def test_parse(self):
        self.assertEqual(self.llm.parse('text {"is_offer": true, "confidence": 1} tail')['is_offer'], True)
        self.assertIsNone(self.llm.parse('no json'))
        self.assertIsNone(self.llm.parse('{"foo": 1}'))

    def test_apply(self):
        c = find('$5 in free credits for Claude Opus 5.5')[0]
        self.assertIsNone(self.llm.apply(c, {'is_offer': False, 'confidence': 0.9}))
        self.assertIsNone(self.llm.apply(c, {'is_offer': True, 'model_ok': False, 'confidence': 0.8}))
        self.assertIsNone(self.llm.apply(c, {'is_offer': True, 'is_byok': True, 'confidence': 0.8}))
        self.assertIsNone(self.llm.apply(c, {'is_offer': True, 'direct_model_free': False, 'confidence': 0.8}))
        self.assertIsNone(self.llm.apply(c, {'is_offer': True, 'is_own_service': False, 'confidence': 0.8}))
        self.assertIsNone(self.llm.apply(c, {'is_offer': True, 'worth_it': False, 'confidence': 0.8}))
        self.assertEqual(self.llm.apply(c, {'is_offer': False, 'confidence': 0.3})['id'], c['id'])  # unsure: keep
        v = {'is_offer': True, 'model_ok': True, 'needs_payment': True, 'no_card': False, 'benefit_ru': '5 $ на баланс',
             'note_ru': 'Бонус начисляют после пополнения на 5 $.', 'expires': '2026-12-31', 'confidence': 0.9}
        out = self.llm.apply(c, v)
        self.assertEqual((out['needs_payment'], out['benefit'], out['ai']), (True, '5 $ на баланс', 0.9))
        self.assertEqual(out['ai_note'], 'Бонус начисляют после пополнения на 5 $.')
        self.assertTrue(out['expires'] > NOW)

    def test_judge_uses_cache_and_budget(self):
        calls = []
        def fake(card, key, model='m', strict=True):
            calls.append(card['id'])
            return {'is_offer': card['product'] != 'Claude Opus 6', 'model_ok': True, 'confidence': 0.9}
        self.llm.ask, real = fake, self.llm.ask
        try:
            cards = find('$5 in free credits for Claude Opus 5.5') + find('$7 in free credits for Claude Opus 6')
            kept = self.llm.judge(cards, NOW, key='k', sleep=lambda s: None)
            self.assertEqual([c['product'] for c in kept], ['Claude Opus 5.5'])
            self.llm.judge(cards, NOW + 60, key='k', sleep=lambda s: None)
            self.assertEqual(len(calls), 2)  # second run answered from cache
            self.assertEqual(self.llm.judge(cards, NOW, key=None), cards)  # no key: untouched
            self.assertFalse(any(c.get('unverified') for c in kept))
        finally:
            self.llm.ask = real

    def test_unchecked_cards_are_marked(self):
        from urllib.error import HTTPError
        def limited(card, key, model='m', strict=True):
            raise HTTPError('u', 429, 'rate limited', {}, None)
        def broken(card, key, model='m', strict=True):
            raise OSError('down')
        self.llm.ask, real = limited, self.llm.ask
        try:
            cards = find('$5 in free credits for Claude Opus 5.5') + find('$7 in free credits for Claude Opus 6')
            kept = self.llm.judge(cards, NOW, key='k', sleep=lambda s: None)
            self.assertEqual(len(kept), 2)
            self.assertTrue(all(c['unverified'] for c in kept))
            self.llm.ask = broken
            kept = self.llm.judge(cards, NOW, key='k', sleep=lambda s: None)
            self.assertTrue(all(c['unverified'] for c in kept))
        finally:
            self.llm.ask = real

    def test_catalog_carries_bot_address(self):
        import cloud, tempfile, pathlib
        old = cloud.CAT
        with tempfile.TemporaryDirectory() as d:
            cloud.CAT = pathlib.Path(d) / 'docs' / 'catalog.json'
            try:
                cloud.ensure_catalog()
                self.assertEqual(cloud.read(cloud.CAT, {})['api'], cloud.WORKER)
            finally:
                cloud.CAT = old


if __name__ == '__main__':
    unittest.main()
