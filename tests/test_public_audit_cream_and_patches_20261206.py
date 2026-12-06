import json,re,unittest
from pathlib import Path
class Scope(unittest.TestCase):
    def test_compare_distinct(self):
        p=Path(__file__).resolve().parents[1]
        products=json.loads((p/'json/products.json').read_text())
        for slug,new,old,phrase in [
            ('acne-spot-patches-6-picks','B0179IBBEE','B0H1RLM2GG','大・中・小の3サイズ'),
            ('seasonal-moisturizing-creams-6','B09T2BB1TK','B0B41KDJ15','顔と体に使える566g')]:
            h=(p/'article/beauty'/(slug+'.html')).read_text()
            ids=re.findall(r'/dp/([A-Z0-9]{10})[?]',h)
            self.assertEqual(len(set(ids)),6)
            self.assertCountEqual(ids,[x['asin'] for x in products if x['articleSlug']==slug])
            self.assertIn(phrase,h)
            self.assertIn(f'/dp/{new}?tag=sellemy-22',h)
            self.assertNotIn(old,h)
