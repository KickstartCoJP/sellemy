import json,re,unittest
from pathlib import Path
class Match(unittest.TestCase):
    def test_exact_destinations(self):
        root=Path(__file__).resolve().parents[1]
        products=json.loads((root/'json/products.json').read_text())
        for a,s,new,old,marker in [
          ('gadget','air-purifiers-top-6','B07T8YG6K6','B07K7MJ8ZC','室内に置きやすい小型モデル'),
          ('gadget','electric-tire-inflators-6-picks','B0BQ5W9VB4','B0FK4CBDSX','7.4V・2000mAh'),
          ('dailygoods','bamboo-steamers-6-picks','B0G65576DL','B0G65HZM97','蒸し板は28.5cm')]:
            h=(root/'article'/a/(s+'.html')).read_text()
            ids=re.findall(r'data-asin="([A-Z0-9]{10})"',h)
            self.assertEqual(len(set(ids)),6)
            self.assertCountEqual(ids,[p['asin'] for p in products if p.get('articleSlug')==s])
            self.assertIn(f'/dp/{new}?tag=sellemy-22',h)
            self.assertIn(marker,h)
            self.assertNotIn(old,h)
            self.assertNotIn('冷暖房効率を上げる',h)
