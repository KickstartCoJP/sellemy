import json,re,unittest
from pathlib import Path

class PillowPage(unittest.TestCase):
    def test_material_scope(self):
        r=Path(__file__).resolve().parents[1]
        slug='sleep-pillows-6-picks'
        h=(r/'article/dailygoods'/(slug+'.html')).read_text()
        asins=re.findall(r'data-asin="([A-Z0-9]{10})"',h)
        self.assertEqual(asins,'B0HGR43KL1 B0FHGYZMTV B0C22X3W32 B0GT4Z5D6C B0H7XVFPXR B0GR5FSY23'.split())
        items=[x for x in json.loads((r/'json/products.json').read_text()) if x['articleSlug']==slug]
        self.assertCountEqual(asins,[x['asin'] for x in items])
        self.assertIn('ドクターブレイン 格子状のTPE枕',h)
        self.assertIn('本体はシャワーの水で洗い',h)
        for claim in ('肩こり','首こり対策','呼吸がしやすい'):
            self.assertNotIn(claim,h)
