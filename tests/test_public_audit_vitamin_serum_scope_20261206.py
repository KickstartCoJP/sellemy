import json,re,unittest
from pathlib import Path
class VitaminSerumScope(unittest.TestCase):
    def test_compare_catalog_and_form(self):
        root=Path(__file__).resolve().parents[1]
        products=json.loads((root/'json/products.json').read_text())
        for slug in ['vitamin-c-serums','best-vitamin-e-serums-for-summer']:
            article=(root/'article'/'beauty'/(slug+'.html')).read_text()
            cards=re.findall(r'https://www.amazon.co.jp/dp/([A-Z0-9]{10})\?tag=sellemy-22',article)
            catalog=[p['asin'] for p in products if p.get('articleSlug')==slug]
            self.assertCountEqual(cards,catalog)
            self.assertEqual(len(set(cards)),6)
            if slug=='vitamin-c-serums':
                self.assertIn('B0DVZ5YFVY',cards)
                self.assertNotIn('B0DVZ5YX2J',article)
                self.assertIn('二層式の美容液',article)
                self.assertNotIn('4,000〜5,000円台',article)
            else:
                self.assertIn('化粧水で肌を整えた後に使う美容液',article)
                self.assertNotIn('毎日のスキンケアに輝きをもたらす化粧水です',article)
