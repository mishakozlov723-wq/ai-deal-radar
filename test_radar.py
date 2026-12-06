import unittest
from cloud import select, DAY
from offers import direct_url, feed_card, partner_card, PARTNERS

class RadarTests(unittest.TestCase):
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