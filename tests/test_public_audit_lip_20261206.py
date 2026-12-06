import json,re,unittest
from pathlib import Path
class LipScope(unittest.TestCase):
    def test_title_and_pinned_catalog(self):
        root=Path(__file__).resolve().parents[1]
        slug='autumn-lip-balms-6-picks'
        h=(root/'article/beauty'/(slug+'.html')).read_text()
        p=json.loads((root/'json/products.json').read_text())
        ids=set(re.findall(r'data-asin="([A-Z0-9]{10})"',h))
        self.assertEqual(len(ids),6)
        self.assertIn('メイク前の保湿と唇の角質ケア',h)
        self.assertEqual(ids-{'B09LTNQ5MR'},{x['asin'] for x in p if x['articleSlug']==slug})
        self.assertEqual(['lip-scrubs-6-picks'],[x['articleSlug'] for x in p if x['asin']=='B09LTNQ5MR'])
