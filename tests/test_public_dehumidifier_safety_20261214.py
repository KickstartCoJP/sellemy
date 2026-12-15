import json
import re
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
SLUG='home-dehumidifiers-6-picks'
OLD='B088H9DDP8'
NEW='B0BXNC7JZD'
UNCHANGED={'B088H9DDP8','B0BHWW7FVJ','B0GTLKB22D','B0GVSPKJCX','B0H4QY4JCB','B0H951WGVV'}-{OLD}

class DehumidifierSafety(unittest.TestCase):
    def test_exact_announcement_and_links(self):
        html=(ROOT/'article/gadget'/f'{SLUG}.html').read_text()
        self.assertNotIn(OLD,html)
        self.assertEqual(html.count('IJD-I50-WH'),1)
        self.assertIn('https://www.irisohyama.co.jp/safetyinfo/dd_dehumidifier.html',html)
        self.assertIn('https://www.amazon.co.jp/dp/'+NEW,html)
        self.assertEqual(set(re.findall(r'data-asin="([A-Z0-9]+)"',html)),UNCHANGED|{NEW})

    def test_data_sources_match_the_rendered_product(self):
        rows=json.loads((ROOT/'json/products.json').read_text())
        self.assertFalse(any(x.get('asin')==OLD for x in rows))
        record=[x for x in rows if x.get('articleSlug')==SLUG]
        self.assertEqual({x['asin'] for x in record},UNCHANGED|{NEW})
        payload=json.loads((ROOT/'data/payloads'/f'{SLUG}.json').read_text())
        evidence=json.loads((ROOT/'data/evidence'/f'{SLUG}.json').read_text())
        sku=next(x for x in evidence['products'] if x['ref']=='p2')
        card=next(x for x in payload['products'] if x['ref']=='p2')
        index=next(x for x in record if x['asin']==NEW)
        self.assertEqual(sku['asin'],NEW)
        self.assertEqual(card['h3'],index['name'])
        self.assertEqual(card['description'],index['description'])
        self.assertEqual(sku['image_url'],index['imageUrl'])
        self.assertIn('4967576651158',sku['manufacturer_support_url'])
        self.assertEqual({x['asin'] for x in evidence['products']},UNCHANGED|{NEW})
