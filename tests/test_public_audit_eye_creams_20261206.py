import json,re,unittest
from pathlib import Path
class EyeFormat(unittest.TestCase):
    def test_current_card_and_catalog(self):
        r=Path(__file__).resolve().parents[1]
        slug='eye-creams-for-autumn-dryness-6-picks'
        h=(r/'article/beauty'/(slug+'.html')).read_text()
        ids=re.findall(r'data-asin="([A-Z0-9]{10})"',h)
        self.assertEqual(len(set(ids)),6)
        self.assertCountEqual(ids,[p['asin'] for p in json.loads((r/'json/products.json').read_text()) if p['articleSlug']==slug])
        for x in ('B0CCRFGLN4','B0CB89ZR7C'):
            self.assertIn(f'/dp/{x}?tag=sellemy-22',h)
        for x in ('B0H3Z7W7XC','B0CH83BC21','ヒアルロン酸を上回る'):
            self.assertNotIn(x,h)
