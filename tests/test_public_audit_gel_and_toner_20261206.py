import json,re,unittest
from pathlib import Path
class AuditGelAndToner(unittest.TestCase):
    def test_article_catalog_pair(self):
        r=Path(__file__).resolve().parents[1]
        prod=json.loads((r/'json/products.json').read_text())
        for slug,old,new,phrase in [
            ('all-in-one-gel-6-picks','B0GR4827GB','B0747S383N','100g入りのオールインワンジェル'),
            ('autumn-facial-toners-6-picks','B0GLF7CT8D','B08B96FV6H','大容量ポンプと100mLの化粧水を比べる')]:
            h=(r/'article'/'beauty'/(slug+'.html')).read_text()
            asins=re.findall(r'data-asin="([A-Z0-9]{10})"',h)
            self.assertEqual(len(set(asins)),6)
            self.assertCountEqual(asins,[p['asin'] for p in prod if p.get('articleSlug')==slug])
            self.assertIn(f'https://www.amazon.co.jp/dp/{new}?tag=sellemy-22',h)
            self.assertNotIn(old,h)
            self.assertIn(phrase,h)
