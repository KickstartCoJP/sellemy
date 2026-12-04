import json,sqlite3,unittest
from pathlib import Path
class FeatureTest(unittest.TestCase):
 def test_exact_feature(self):
  root=Path(__file__).resolve().parents[1]
  fid='PH-SUMMER-COMFORT';slug='summer-comfort'
  relations=json.loads((root/'config/purpose_relation_seed.json').read_text())['relations']
  n=sum(r.get('feature_id')==fid for r in relations)
  self.assertEqual(n,8)
  h=(root/'themes'/f'{slug}.html').read_text()
  self.assertEqual(h.count('class="feature-article-card"'),n)
  self.assertIn(f'https://www.sellemy.jp/themes/{slug}.html',(root/'sitemap.xml').read_text())
  self.assertTrue((root/'img/themes'/f'{slug}.png').is_file())
