import json,re,unittest
from pathlib import Path
class CorrectSet(unittest.TestCase):
    def test_compare_two_distinct_sets(self):
        root=Path(__file__).resolve().parents[1]
        slug='kitchen-knives-6-picks'
        h=(root/'article/dailygoods'/(slug+'.html')).read_text()
        ids=re.findall(r'data-asin="([A-Z0-9]{10})"',h)
        self.assertEqual(len(set(ids)),6)
        self.assertCountEqual(ids,[p['asin'] for p in json.loads((root/'json/products.json').read_text()) if p.get('articleSlug')==slug])
        self.assertIn('https://www.amazon.co.jp/dp/B07GBNYBD6?tag=sellemy-22',h)
        self.assertNotIn('B0D2Z6N248',h)
        self.assertIn('ステンレスのセット',h)
