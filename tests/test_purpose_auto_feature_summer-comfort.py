import json,sqlite3,unittest
from pathlib import Path
class FeatureTest(unittest.TestCase):
 def test_exact_feature(self):
  root=Path(__file__).resolve().parents[1]
  fid='PH-SUMMER-COMFORT';slug='summer-comfort'
  with sqlite3.connect(root/'data/sellemy.db') as c:
   n=c.execute('select count(*) from article_feature_relations where feature_id=? and active=1',(fid,)).fetchone()[0]
  self.assertGreaterEqual(n,6)
  h=(root/'themes'/f'{slug}.html').read_text()
  self.assertEqual(h.count('class="feature-article-card"'),n)
  self.assertIn(f'https://www.sellemy.jp/themes/{slug}.html',(root/'sitemap.xml').read_text())
  self.assertTrue((root/'img/themes'/f'{slug}.png').is_file())
