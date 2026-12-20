import json,re,unittest
from pathlib import Path
root=Path(__file__).resolve().parents[1]
class ArticleLock(unittest.TestCase):
 def test_listing_scope(self):
  slug='smart-locks-6-picks'
  article=(root/f'article/gadget/{slug}.html').read_text()
  payload=json.loads((root/f'data/payloads/{slug}.json').read_text())
  evidence=json.loads((root/f'data/evidence/{slug}.json').read_text())
  matches=re.findall(r'data-asin="([^"]+)"',article)
  self.assertEqual(matches,[x['asin'] for x in evidence['products']])
  self.assertEqual(len(matches),6)
  self.assertNotIn('SESAME 5',article)
  self.assertIn('SESAME 6＋タッチ2 Pro',article)
  self.assertIn('https://www.amazon.co.jp/dp/B0CJCG4Q4J?tag=',article)
  for product in payload['products'][2:4]: self.assertIn(product['description'],article)
  rows=json.loads((root/'json/products.json').read_text())
  selected=[x for x in rows if x.get('asin')=='B0CJCG4Q4J']
  self.assertEqual(len(selected),1)
  self.assertEqual(selected[0]['articleSlug'],'smart-locks-for-home')
  self.assertIn('セサミ6',selected[0]['name'])
  self.assertIn('SESAME 6',payload['products'][2]['h3'])
  self.assertIn('SESAME%206',article)
