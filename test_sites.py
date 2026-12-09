"""Site check and discovery (hunt.py). The platform fixture mirrors how real chat workspaces
publish offers: the trial on /pricing, the versioned model list on a help subdomain. Its
domain is made up; no real site is seeded anywhere."""
import base64
import io
import json
import os
import pathlib
import re
import tempfile
import unittest
from urllib.error import HTTPError
from urllib.parse import urlsplit

NOW = 1796600000  # 2026-12-07
FILLER = ' '.join(f'Feature {i}: secure document chat, assistants and integrations for teams.' for i in range(250))
PAGES = {
    'https://deskai.io/en/pricing': (
        'Try the full Max plan free for 7 days, no credit card required. After that, a clear price per user per month. '
        + FILLER[:3000] +
        ' Business 29,90 € per user / month. Access to all leading AI models such as Claude Opus or GPT-6.1 Sol. '
        'Max 89,90 € per user / month. GPT-5.6 Sol and Claude Opus are reserved for the Max plan. '
        'What is included in the trial? You try the full Max plan free for 7 days, with no credit card and no contract.'),
    'https://help.deskai.io/docs/chat/available-models': (
        FILLER[:4000] +
        ' All models on the platform are available in every plan, including Claude Opus. '
        'GPT-6.2 Astra: the most capable OpenAI model for complex analysis. GPT-6.2 Sol: versatile model. '
        'GPT-6.1 Sol: Sol model for demanding work. Claude 5.5 Opus: newest and strongest Claude model. '
        'Claude 5 Opus: Opus model of the Claude 5 generation. Claude 4.8 Opus: strong Opus variant. '
        'Gemini 3.8 Flash: newest Flash version. ' + FILLER[:4000]),
}
TARGETS = {'Claude Opus 5.5', 'GPT-6.2 Astra'}
VERDICT = {'is_offer': True, 'models': ['Claude Opus 5.5', 'GPT-6.2 Astra', 'Gemini 9'], 'kind': 'trial', 'trial_days': 7,
           'needs_payment': False, 'no_card': True, 'benefit_ru': 'Бесплатно 7 дней',
           'note_ru': 'Пробный период — полный тариф Max без карты, в нём есть Opus.', 'confidence': 0.9}


class TempCache(unittest.TestCase):
    def setUp(self):
        import llm
        self.llm = llm
        self.tmp = tempfile.TemporaryDirectory()
        self.old_cache, self.old_ask = llm.CACHE, llm.ask_site
        llm.CACHE = pathlib.Path(self.tmp.name) / 'llm.json'

    def tearDown(self):
        self.llm.CACHE, self.llm.ask_site = self.old_cache, self.old_ask
        self.tmp.cleanup()


class SiteEvidence(unittest.TestCase):
    def test_platform_facts_on_two_hosts(self):
        from detect import find_site, site_evidence
        targets, weak, free = site_evidence(PAGES)
        self.assertEqual(set(targets), TARGETS)
        self.assertTrue(weak and free)
        self.assertEqual(targets['Claude Opus 5.5'][1], 'https://help.deskai.io/docs/chat/available-models')
        self.assertFalse(find_site(PAGES, 'deskai.io', NOW))  # the window detector alone cannot see it

    def test_condense_keeps_the_facts_and_the_limit(self):
        from detect import condense
        text = condense(PAGES)
        self.assertLessEqual(len(text), 6500 + 200)
        for fact in ('free for 7 days', 'no credit card', 'Claude 5.5 Opus', 'GPT-6.2 Astra',
                     'reserved for the Max plan', 'available in every plan', '[https://help.deskai.io/'):
            self.assertIn(fact, text)
        self.assertNotIn('Feature 200', text)
        self.assertLess(text.index('[https://deskai.io/en/pricing]'), text.index('[https://help.deskai.io/'))

    def test_no_candidate_without_free_or_target(self):
        from sitecheck import candidate
        self.assertIsNone(candidate('x.io', {'https://x.io/': 'Claude 5.5 Opus costs $20 per month.'}))
        self.assertIsNone(candidate('x.io', {'https://x.io/': 'Start for free with Claude Opus today.'}))
        c = candidate('deskai.io', PAGES, 'search: test')
        self.assertEqual(c['url'], 'https://deskai.io/en/pricing')
        self.assertIn('free for 7 days', c['snippet'])
        self.assertEqual(c['hash'], candidate('deskai.io', PAGES)['hash'])


class SiteVerdicts(TempCache):
    def fake(self, verdicts):
        calls = []

        def ask(site, targets, context, key, model='m', strict=True):
            calls.append((site, tuple(targets)))
            v = verdicts.pop(0) if verdicts else VERDICT
            if isinstance(v, Exception):
                raise v
            return v
        self.llm.ask_site = ask
        return calls

    def test_cards_from_a_verdict(self):
        from sitecheck import candidate, judge_sites
        calls = self.fake([])
        cards, stats, deferred = judge_sites([candidate('deskai.io', PAGES)], NOW, key='k', sleep=lambda s: None)
        self.assertEqual(calls, [('deskai.io', ('Claude Opus 5.5', 'GPT-6.2 Astra'))])
        self.assertEqual({c['product'] for c in cards}, TARGETS)  # 'Gemini 9' was never on the site
        for c in cards:
            self.assertRegex(c['id'], r'^[0-9a-f]{64}$')
            self.assertEqual(c['domain'], urlsplit(c['url']).hostname)
            self.assertEqual((c['kind'], c['trial_days'], c['no_card'], c['needs_payment']), ('trial', 7, True, False))
            self.assertTrue(c['site_judged'] and c['score'] >= 50)
        self.assertEqual((stats['asked'], stats['confirmed'], deferred), (1, 1, set()))
        from cloud import present, select
        shown = [present(c) for c in cards]
        self.assertTrue(all(c['free'] for c in shown))
        self.assertEqual(len(select(shown, {}, NOW)), 2)  # verified by the site check: notified

    def test_cache_reuse_and_change(self):
        from sitecheck import candidate, judge_sites
        calls = self.fake([])
        c = candidate('deskai.io', PAGES)
        judge_sites([c], NOW, key='k', sleep=lambda s: None)
        cards, stats, _ = judge_sites([c], NOW + 3600, key='k', sleep=lambda s: None)
        self.assertEqual((len(calls), stats['cached'], len(cards)), (1, 1, 2))
        changed = dict(PAGES, **{'https://deskai.io/en/pricing': PAGES['https://deskai.io/en/pricing'] + ' Now 14 days.'})
        judge_sites([candidate('deskai.io', changed)], NOW + 7200, key='k', sleep=lambda s: None)
        self.assertEqual(len(calls), 2)

    def test_rejections_and_deferrals(self):
        from sitecheck import candidate, judge_sites, make_cards
        c = candidate('deskai.io', PAGES)
        self.assertEqual(make_cards(c, dict(VERDICT, is_byok=True), NOW), [])
        self.assertEqual(make_cards(c, dict(VERDICT, direct_model_free=False), NOW), [])
        self.assertEqual(make_cards(c, dict(VERDICT, is_own_service=False), NOW), [])
        self.assertEqual(make_cards(c, dict(VERDICT, worth_it=False), NOW), [])
        card_req = make_cards(c, dict(VERDICT, no_card=False), NOW)
        self.assertTrue(card_req and all(x['card_required'] and x['score'] < 50 for x in card_req))
        self.fake([dict(VERDICT, confidence=0.4)])
        cards, stats, _ = judge_sites([c], NOW, key='k', sleep=lambda s: None)
        self.assertEqual((cards, stats['rejected']), ([], 1))
        self.llm.CACHE.unlink()
        cards, stats, deferred = judge_sites([c], NOW, key=None)
        self.assertEqual((cards, stats['deferred'], deferred), ([], 1, {'deskai.io'}))
        limit = lambda: HTTPError('u', 429, 'limit', {}, io.BytesIO())
        self.fake([limit(), limit()])
        cards, stats, deferred = judge_sites([c, dict(c, site='other.io')], NOW, key='k', sleep=lambda s: None)
        self.assertEqual((stats['failed'], stats['rate_limited'], deferred), (1, 1, {'deskai.io', 'other.io'}))
        models = []
        real = self.llm.ask_site
        def ask(site, targets, context, key, model='m', strict=True):
            models.append(model)
            if model == self.llm.MODELS[0]:
                raise limit()
            return VERDICT
        self.llm.ask_site = ask
        cards, stats, deferred = judge_sites([c], NOW, key='k', sleep=lambda s: None)
        self.assertEqual((models, stats['confirmed'], deferred), ([self.llm.MODELS[0], self.llm.MODELS[1]], 1, set()))
        self.llm.ask_site = real

    def test_owner_priority_and_retry_slot_accounting(self):
        import sitecheck
        from sitecheck import candidate, judge_sites
        old_per_run = sitecheck.SITE_PER_RUN
        sitecheck.SITE_PER_RUN = 2
        seen = []
        def ask(site, targets, context, key, model='m', strict=True):
            seen.append((site, strict))
            if site == 'mine.io' and strict:
                raise HTTPError('u', 400, 'bad', {}, io.BytesIO())
            return VERDICT
        self.llm.ask_site = ask
        try:
            c1 = candidate('aaa.io', PAGES)
            c2 = candidate('bbb.io', PAGES)
            c_owner = candidate('mine.io', PAGES, owner=True)
            cards, stats, deferred = judge_sites([c1, c2, c_owner], NOW, key='k', sleep=lambda s: None)
            self.assertEqual(seen[0], ('mine.io', True))
            self.assertEqual(seen[1], ('mine.io', False))
            # Retry on mine.io must not burn the second SITE_PER_RUN slot: aaa.io still gets checked.
            self.assertEqual(stats['asked'], 2)
            self.assertEqual(deferred, {'bbb.io'})
        finally:
            sitecheck.SITE_PER_RUN = old_per_run

    def test_daily_token_budget(self):
        import llm
        from sitecheck import candidate, judge_sites
        calls = self.fake([])
        cache = {}
        llm._budget(cache, NOW)['tokens'] = llm.DAY_TOKENS
        llm._write(cache)
        _, stats, _ = judge_sites([candidate('deskai.io', PAGES)], NOW, key='k')
        self.assertEqual((calls, stats['deferred']), ([], 1))
        _, stats, _ = judge_sites([candidate('deskai.io', PAGES)], NOW + 86400, key='k', sleep=lambda s: None)
        self.assertEqual(len(calls), 1)  # new UTC day, new budget

    def test_usage_is_counted_and_site_cards_skip_card_check(self):
        import llm
        from sitecheck import make_cards, candidate
        real = llm.fetch
        llm.fetch = lambda *a, **k: json.dumps({'usage': {'total_tokens': 1234},
                                                'choices': [{'message': {'content': json.dumps(VERDICT)}}]}).encode()
        try:
            before = llm.USAGE['tokens']
            self.assertTrue(llm.ask_site('deskai.io', sorted(TARGETS), 'ctx', 'k')['is_offer'])
            self.assertEqual(llm.USAGE['tokens'] - before, 1234)
        finally:
            llm.fetch = real
        cards = make_cards(candidate('deskai.io', PAGES), VERDICT, NOW)
        real_ask = llm.ask
        llm.ask = lambda *a, **k: self.fail('site cards must not be asked again')
        try:
            self.assertEqual(llm.judge(cards, NOW, key='k'), cards)
        finally:
            llm.ask = real_ask


class SiteReading(unittest.TestCase):
    def test_next_pages(self):
        from scout import next_pages
        anchors = {'https://deskai.io/en/pricing-plans', 'https://deskai.io/preise', 'https://deskai.io/blog/post',
                   'https://help.deskai.io/docs/chat-und-modelle/verfuegbare-ki-modelle', 'https://deskai.io/about',
                   'https://other.io/pricing', 'https://deskai.io/en/pricing#faq', 'https://help.deskai.io/docs/sso',
                   'https://evil-deskai.io/models', 'https://deskai.io/models?ref=x', 'https://deskai.io/plattform/modelle'}
        self.assertEqual(next_pages(anchors, 'deskai.io'), [
            'https://deskai.io/preise', 'https://deskai.io/en/pricing', 'https://deskai.io/en/pricing-plans',
            'https://deskai.io/plattform/modelle', 'https://help.deskai.io/docs/chat-und-modelle/verfuegbare-ki-modelle'])

    def test_parent_domain(self):
        from scout import parent
        self.assertEqual(parent('help.deskai.io'), 'deskai.io')
        self.assertEqual(parent('api.deskai.io'), 'deskai.io')
        self.assertIsNone(parent('deskai.io'))
        self.assertIsNone(parent('shop.deskai.io'))

    def test_reader(self):
        import net
        real, gap, n = net.fetch, net.READER_GAP, net.READER_STATS['n']
        seen = []
        net.fetch = lambda url, *a, **k: seen.append(url) or b'Title: X\n[Pricing](https://deskai.io/pricing) text'
        net.READER_GAP = 0
        try:
            anchors = set()
            self.assertIn('text', net.reader('https://deskai.io/', anchors))
            self.assertEqual((seen, anchors), (['https://r.jina.ai/https://deskai.io/'], {'https://deskai.io/pricing'}))
            self.assertEqual(net.reader('http://deskai.io/'), '')  # https only
            net.READER_STATS['n'] = net.READER_MAX
            self.assertEqual(net.reader('https://deskai.io/'), '')  # run budget used up
        finally:
            net.fetch, net.READER_GAP, net.READER_STATS['n'] = real, gap, n

    def test_verify_renders_linked_spa_pricing_not_unlinked_guess(self):
        import scout
        real_page, real_render = scout.page, scout.render
        rendered = []
        def fake_page(u, anchors=None):
            if u == 'https://spa.io':
                anchors.add('https://spa.io/pricing')
                return 'Welcome to SPA AI workspace with leading models. ' * 20
            return ''  # JS-empty shell for /pricing and /models
        def fake_render(u, anchors=None):
            rendered.append(u)
            return 'Pricing: Try Claude Opus 5.5 free for 7 days, no credit card required. ' * 10
        scout.page, scout.render = fake_page, fake_render
        try:
            seen, cards, _, pages = scout.verify('spa.io', NOW)
            self.assertTrue(seen)
            self.assertEqual(rendered, ['https://spa.io/pricing'])
            self.assertIn('https://spa.io/pricing', pages)
            self.assertNotIn('https://spa.io/models', rendered)
        finally:
            scout.page, scout.render = real_page, real_render


class Hunt(unittest.TestCase):
    def test_result_links_decode_redirects(self):
        from hunt import result_links
        b64 = base64.urlsafe_b64encode(b'https://deskai.io/').decode().rstrip('=')
        page = ('<a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fdeskai.io%2Fpricing&amp;rut=1">x</a>'
                f'<a href="https://www.bing.com/ck/a?!&amp;&amp;p=1&amp;u=a1{b64}&amp;ntb=1">y</a>')
        links = result_links(page)
        self.assertIn('https://deskai.io/pricing', links)
        self.assertIn('https://deskai.io/', links)

    def test_parse_results(self):
        from hunt import parse_results, site_of
        page = ('<div class="result results_links"><a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fdeskai.io%2Fen%2Fpricing">'
                'DeskAI</a><a class="result__snippet">Try Claude Opus 5.5 free for 7 days</a></div>'
                '<div class="result results_links"><a href="https://t.me/freeai">tg</a><a href="https://www.wikipedia.org/x">w</a></div>'
                '<div class="result results_links"><a href="https://blog.aitools.dev/opus-free">Best ways</a> Opus for free</div>')
        items = parse_results(page)
        self.assertEqual([u for u, _ in items], ['https://deskai.io/en/pricing', 'https://blog.aitools.dev/opus-free'])
        self.assertIn('free for 7 days', items[0][1])
        self.assertEqual([u for u, _ in parse_results('[a](https://deskai.io/x) [b](https://duckduckgo.com/y)')], ['https://deskai.io/x'])
        for bad in ('https://duckduckgo.com/', 'https://t.me/x', 'https://cdn.cloudflare.com/a', 'https://localhost/',
                    'https://zhuanlan.zhihu.com/p/123', 'https://x.com/user/status/1', 'https://www.producthunt.com/posts/demo'):
            self.assertIsNone(site_of(bad), bad)
        self.assertEqual(site_of('https://www.deskai.io/a'), 'deskai.io')
        disc = ('<li class="b_algo"><a href="https://x.com/ai/status/123">Launch</a> Get $10 free credits for Opus 5.5 at newai.io</li>'
                '<li class="b_algo"><a href="https://www.producthunt.com/posts/newai">NewAI</a> Free trial for Claude Opus 5.5</li>')
        self.assertEqual([u for u, _ in parse_results(disc)], ['https://x.com/ai/status/123', 'https://www.producthunt.com/posts/newai'])

    def test_channels(self):
        from hunt import channel_rows, channels_in
        text = 'see t.me/freeai_news and https://t.me/s/ainews_ru/12, https://t.me/opus_helper_bot, t.me/joinchat/abc'
        self.assertEqual(channels_in(text), ['freeai_news', 'ainews_ru'])
        html_page = ''.join(
            f'<div class="tgme_widget_message_wrap"><div class="tgme_widget_message" data-post="freeai_news/{i}">'
            f'<div class="tgme_widget_message_text js-message_text" dir="auto">Claude Opus 5.5 бесплатно<br/>7 дней '
            f'<a href="https://deskai.io/">deskai.io</a></div><time datetime="{when}" class="time"></time></div></div>'
            for i, when in ((1, '2026-12-06T10:00:00+00:00'), (2, '2026-11-01T10:00:00+00:00')))
        rows = channel_rows('freeai_news', html_page, NOW)
        self.assertEqual(len(rows), 1)
        text, stamp, url, site = rows[0]
        self.assertEqual((url, site), ('https://t.me/freeai_news/1', 't.me/freeai_news'))
        self.assertIn('7 дней', text)
        self.assertIn('LLM link: https://deskai.io/', text)

    def test_dated_forums(self):
        from hunt import arctic_rows, discourse_rows, reddit_rows, v2ex_rows
        r = json.dumps({'data': {'children': [
            {'data': {'title': 'Opus 5.5 free trial', 'selftext': 'found one', 'created_utc': NOW - 3600,
                      'permalink': '/r/ClaudeAI/comments/1/x/', 'url': 'https://deskai.io/', 'subreddit': 'ClaudeAI'}},
            {'data': {'title': 'old', 'created_utc': NOW - 9 * 86400, 'permalink': '/r/x/2/'}}]}})
        rows = reddit_rows(r, NOW)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][2], 'https://www.reddit.com/r/ClaudeAI/comments/1/x/')
        self.assertIn('LLM link: https://deskai.io/', rows[0][0])
        a = json.dumps({'data': [
            {'title': 'Opus 5.5 free credits', 'selftext': 'no card', 'created_utc': NOW - 1800,
             'permalink': '/r/vibecoding/comments/9/y/', 'url': 'https://newai.io/', 'subreddit': 'vibecoding'},
            {'title': 'old', 'created_utc': NOW - 9 * 86400, 'permalink': '/r/x/3/'}]})
        arows = arctic_rows(a, NOW)
        self.assertEqual(len(arows), 1)
        self.assertEqual(arows[0][2:], ('https://www.reddit.com/r/vibecoding/comments/9/y/', 'reddit.com/r/vibecoding'))
        self.assertIn('LLM link: https://newai.io/', arows[0][0])
        d = json.dumps({'topics': [{'id': 7, 'title': 'Opus 5.5 免费试用'}],
                        'posts': [{'topic_id': 7, 'blurb': '注册即送', 'created_at': '2026-12-06T08:00:00.000Z'}]})
        self.assertEqual(discourse_rows(d, NOW)[0][2:], ('https://linux.do/t/topic/7', 'linux.do'))
        v = json.dumps([{'title': 'Astra 6.2', 'content': '免费', 'created': NOW - 60, 'url': 'https://www.v2ex.com/t/1'}])
        self.assertEqual(v2ex_rows(v, NOW)[0][3], 'v2ex.com')

    def test_get_falls_back_to_the_bot_then_the_reader(self):
        import hunt
        real_fetch, real_reader, env = hunt.fetch, hunt.reader, os.environ.get('TELEGRAM_BOT_TOKEN')
        os.environ['TELEGRAM_BOT_TOKEN'] = 't'
        hunt.STATUS.clear()

        def fetch(url, *a, **k):
            if url.endswith('/api/fetch'):
                assert k['headers']['Authorization'].startswith('Bearer ')
                return json.dumps({'ok': True, 'status': 200, 'body': '<html>results</html>'}).encode()
            raise HTTPError(url, 403, 'blocked', {}, io.BytesIO())
        hunt.fetch = fetch
        hunt.reader = lambda url, *a: 'markdown results'
        try:
            self.assertEqual(hunt.get('https://html.duckduckgo.com/html/?q=x', 'search:ddg'), '<html>results</html>')
            hunt.fetch = lambda url, *a, **k: b'<title>Just a moment...</title> cf-chl-'
            self.assertEqual(hunt.get('https://www.bing.com/search?q=x', 'search:bing'), 'markdown results')
            self.assertIsNone(hunt.get('https://www.reddit.com/x.json', 'reddit', reader_ok=False))
            self.assertEqual(dict(hunt.STATUS['search:ddg']), {'proxy': 1})
            self.assertEqual(dict(hunt.STATUS['search:bing']), {'reader': 1})
            self.assertEqual(dict(hunt.STATUS['reddit']), {'blocked': 1})
        finally:
            hunt.fetch, hunt.reader = real_fetch, real_reader
            if env is None:
                os.environ.pop('TELEGRAM_BOT_TOKEN')
            else:
                os.environ['TELEGRAM_BOT_TOKEN'] = env

    def test_plan_rotates_and_snowballs(self):
        import hunt
        with tempfile.TemporaryDirectory() as d:
            old = hunt.ROOT, hunt.ADDED, hunt.STATE
            hunt.ROOT, hunt.ADDED, hunt.STATE = pathlib.Path(d), pathlib.Path(d) / 'added.json', pathlib.Path(d) / 'hunt.json'
            try:
                (hunt.ROOT / 'scout.json').write_text(json.dumps({'offers': {'x': {'site': 'deskai.io'}}}))
                hunt.ADDED.write_text(json.dumps(['mine.ai']))
                st = hunt.load_state()
                jobs = hunt.plan(st)
                self.assertEqual(len(jobs), hunt.QUERIES_PER_RUN + 2)
                self.assertEqual({j[0] for j in jobs[:2]}, {'duckduckgo', 'bing'})
                self.assertEqual([j[3] for j in jobs[-2:]], ['deskai.io', 'mine.ai'])
                self.assertIn('%22deskai%22+alternatives', jobs[-2][1])
                self.assertEqual(st['cursor'], hunt.QUERIES_PER_RUN)
                st['snowball'] += ['deskai.io', 'mine.ai']
                seen = set()
                for _ in range(len(hunt.QUERIES)):
                    seen.update(j[2] for j in hunt.plan(st))
                self.assertEqual(seen, set(hunt.QUERIES))  # every query comes round
            finally:
                hunt.ROOT, hunt.ADDED, hunt.STATE = old


class Control(unittest.TestCase):
    def test_probe_and_added(self):
        import cloud
        with tempfile.TemporaryDirectory() as d:
            old = cloud.ROOT, cloud.CAT
            cloud.ROOT, cloud.CAT = pathlib.Path(d), pathlib.Path(d) / 'catalog.json'
            try:
                self.assertEqual(cloud.probe('deskai.io'), {'stage': 'not discovered'})
                (cloud.ROOT / 'scout.json').write_text(json.dumps({'sites': {'deskai.io': {
                    'status': 'offer', 'source': 'search: "Opus 5.5" free', 'evidence': {'targets': ['Claude Opus 5.5']}}}}))
                (cloud.ROOT / 'llm.json').write_text(json.dumps({'site:deskai.io': {'at': NOW, 'v': VERDICT}}))
                cloud.CAT.write_text(json.dumps({'offers': [{'site': 'deskai.io'}, {'site': 'x.io'}]}))
                p = cloud.probe('deskai.io')
                self.assertEqual((p['stage'], p['cards'], p['verdict']['trial_days']), ('offer', 1, 7))
            finally:
                cloud.ROOT, cloud.CAT = old
        self.assertEqual(cloud.clean_added(['WWW.DeskAI.io', 'deskai.io', 'bad host', 'x', '<script>', 7]), ['deskai.io'])
        self.assertEqual(cloud.clean_added('nope'), [])
        self.assertEqual(cloud.PROBES, ('logicc.com',))


if __name__ == '__main__':
    unittest.main()
