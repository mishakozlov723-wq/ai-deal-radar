import unittest
from cloud import select, DAY
from offers import direct_url, feed_card, partner_card, PARTNERS

class RadarTests(unittest.TestCase):
    def test_manual_review_not_hidden(self):
        from eligibility import lead,present
        u='https://example.org/pricing'
        c=lead({u:'LLM gateway with a 7-day free trial'},'example.org',100)
        self.assertEqual(present(c)['tier'],'Для проверки')
        self.assertEqual(present(dict(c,url='https://nrouter.ai/pricing',benefit='100 $ бесплатных кредитов'))['tier'],'Нужно пополнение')
        self.assertFalse(lead({u:'A calendar with a free trial'},'example.org',100))
    def test_owner_report(self):
        from cloud import report_id
        k='a'*64; msg={'chat':{'type':'private','id':9},'from':{'id':9},'text':'/start bad_'+k[:32]}
        self.assertEqual(report_id(msg,'9',{k}),k)
        self.assertIsNone(report_id(msg,'8',{k}))
        self.assertIsNone(report_id(msg,'9',{k,k[:32]+'b'*32}))
    def test_payment_required(self):
        from eligibility import needs_payment,reported_paywall
        self.assertTrue(needs_payment('Bonus after your first $5 deposit'))
        self.assertFalse(needs_payment('No minimum deposit required'))
        self.assertTrue(reported_paywall({'url':'https://nrouter.ai/promo','benefit':'100 $ бесплатных кредитов'}))
        self.assertFalse(reported_paywall({'url':'https://nrouter.ai/promo','benefit':'10 $ бесплатных кредитов'}))
    def test_free_plan_and_model_page(self):
        from scout import plan_cards
        pages={'https://example.org/pricing':'Free $0 / month $ 10 in credits every month Every model Starter $ 20', 'https://example.org/models/showcase':'Opus 5.5 vs GPT-6 Astra 98.4%'}
        self.assertEqual([c['product'] for c in plan_cards(pages,'example.org',123)],['Claude Opus 5.5'])
        pages['https://example.org/pricing']='Free $0 Starter $ 20 Every model $10 in credits'
        self.assertFalse(plan_cards(pages,'example.org',123))
    def test_multilingual(self):
        from frontier import card
        def match(text):return card(text,100,100,'https://example.org/promo','example.org')
        self.assertTrue(match('Стартовая акция: Claude Opus 5.5 получает 5 долларов на баланс'))
        self.assertTrue(match('今日起 Claude Opus 5.5 注册即送5美元额度'))
        self.assertFalse(match('今日起 Claude Opus 5.5 不适用 注册即送5美元额度'))
    def test_rotating_provider_search(self):
        from discovery import provider_batch
        names=list(map(str,range(327)))
        self.assertEqual(set(names),{n for tick in range(28) for n in provider_batch(names,tick*900)})

    def test_feed_publication_time_not_edited_time(self):
        from discovery import parse_feed
        from datetime import datetime, timezone
        now=datetime(2026,12,6,tzinfo=timezone.utc).timestamp()
        xml='<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Launch</title><link href="https://example.org/offer"/><published>2026-12-05T00:00:00Z</published><summary>Credits</summary></entry></feed>'
        self.assertEqual(len(parse_feed(xml,now)),1)
        self.assertFalse(parse_feed(xml.replace('published','updated'),now))
        self.assertFalse(parse_feed(xml.replace('2026-12-05','2025-12-05'),now))
    def test_frontier_selection(self):
        from frontier import card, WINDOW
        def check(s, age=0):
            return card('Launch offer: '+s, 999999-age, 999999, 'https://github.com/a/b/releases/tag/v2','a/b')
        self.assertTrue(check('$5 in free credits for Claude Opus 5.5'))
        self.assertTrue(check('GPT-6.10 Astra gets 500 free tokens'))
        for s in ('200 free tokens for Nova-3','$5 in free credits for Opus 5.4','500 free tokens for GPT-6.2 Sol','Opus 5.5 excluded from $5 in free credits'):
            self.assertFalse(check(s))
        self.assertFalse(check('Opus 5.5 gets 500 free tokens',WINDOW+1))
    def test_throttle_and_duplicates(self):
        cards=[dict(id=str(i),expires=None) for i in range(5)]
        now=10*DAY
        self.assertEqual(len(select(cards,{},now)),3)
        self.assertFalse(select(cards,{'last':now-60},now))
        self.assertEqual(select(cards,{'last':now-DAY,'sent':{'0':now}},now)[0]['id'],'1')
        self.assertFalse(select([dict(id='expired',expires=now)],{},now))

    def test_reject_bad_links_and_irrelevant_news(self):
        for url in ['https://bit.ly/offer','https://news.google.com/rss/articles/foo','http://kiro.dev/','https://kiro.dev.attacker.com/promo']:
            self.assertFalse(direct_url(url))
        url='https://kiro.dev/pricing/'
        self.assertFalse(feed_card(('',url,'Free cash flow in AI','',0),url,'free cash flow'))
        self.assertFalse(partner_card(PARTNERS[1],url,'This trial ended',0))

    def test_english_input_russian_output(self):
        url='https://cursor.com/students'
        text='Cursor offers a 7-day free trial'
        card=feed_card(('',url,text,'',123),url,text)
        self.assertIn('Пробный доступ',card['benefit'])
        self.assertNotIn('free trial',str(card))