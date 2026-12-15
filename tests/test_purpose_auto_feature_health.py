import json,sqlite3,unittest
from pathlib import Path
class FeatureTest(unittest.TestCase):
 def test_exact_feature(self):
  root=Path(__file__).resolve().parents[1]
  fid='PH-HEALTH';slug='health-routine'
  relations=json.loads((root/'config/purpose_relation_seed.json').read_text())['relations']
  n=sum(r.get('feature_id')==fid for r in relations)
  self.assertGreaterEqual(n,6)
  h=(root/'themes'/f'{slug}.html').read_text()
  self.assertEqual(h.count('class="feature-article-card"'),n)
  self.assertIn(f'https://www.sellemy.jp/themes/{slug}.html',(root/'sitemap.xml').read_text())
  image=root/'img/themes'/f'{slug}.png'
  self.assertTrue(image.is_file())
  self.assertEqual(image.read_bytes()[:8],b'\x89PNG\r\n\x1a\n')
  article_paths=[root/'article/gadget'/f'{name}.html' for name in (
   'body-composition-scales-6-picks','digital-thermometers-6-picks',
   'fitness-smartwatches-6-picks','health-management-blood-pressure-monitors',
   'home-exercise-bikes-6-picks','smart-rings-6-picks')]
  self.assertEqual(len(article_paths),6)
  for article in article_paths:
   body=article.read_text()
   self.assertEqual(body.count(f'href="/themes/{slug}.html"'),1,article.name)
   self.assertIn(f'src="/img/themes/{slug}.png"',body)
   self.assertIn('class="item-card"',body)
   self.assertGreaterEqual(body.count('m.media-amazon.com'),6,article.name)
  for article in article_paths:
   self.assertIn('/article/gadget/'+article.name,h)
  self.assertIn(f'src="/img/themes/{slug}.png"',h)
