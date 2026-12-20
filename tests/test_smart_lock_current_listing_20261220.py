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

 def test_regenerated_lists_match_exact_source(self):
  import sys
  sys.path.insert(0,str(root/'pipeline'))
  from listing_static import article_card, product_card, START, END
  for file, data, render in (
   ('articles.html','articles.json',article_card),
   ('products.html','products.json',product_card),
  ):
   rows=json.loads((root/'json'/data).read_text())
   cards=(root/file).read_text().split(START,1)[1].split(END,1)[0].strip('\n').splitlines()
   expected=[render(row).replace('\r','&#13;').replace('\n','&#10;') for row in rows]
   self.assertEqual(cards,expected)
  for slug in ('wired-computer-keyboards','powder-eyeshadows-for-daily-makeup'):
   self.assertEqual((root/'articles.html').read_text().count('/'+slug+'.html"'),1)
