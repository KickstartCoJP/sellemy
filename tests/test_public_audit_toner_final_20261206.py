import json,re,unittest
from pathlib import Path

class TonerMatch(unittest.TestCase):
    def test_single_current_toner(self):
        r=Path(__file__).resolve().parents[1]
        slug='autumn-facial-toners-6-picks'
        h=(r/'article'/'beauty'/(slug+'.html')).read_text()
        asins=re.findall(r'data-asin="([A-Z0-9]{10})"',h)
        self.assertEqual(asins,['B098W3VSRD','B0GS4MBC82','B0DJD99XHH','B0FL761H75','B08B96FV6H','B0DGGFJQ7S'])
        self.assertCountEqual(asins,[x['asin'] for x in json.loads((r/'json/products.json').read_text()) if x.get('articleSlug')==slug])
        self.assertIn('https://www.amazon.co.jp/dp/B0FL761H75?tag=sellemy-22',h)
        self.assertIn('71A0MpRQifL.',h)
        self.assertNotIn('B0CLK45RS2',h)
        self.assertNotIn('メンズ時短ケア',h)
