"""Regression: PH-MAKEUP staged feature preserves linking and exact published relations."""
import json
import sqlite3
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
FEATURE_ID='PH-MAKEUP'


class MakeupFeatureTests(unittest.TestCase):
    def test_page_links_and_published_relation_count(self):
        features=json.loads((ROOT/'config/purpose_features_seed.json').read_text())['features']
        cfg=next(v for v in features if v['feature_id']==FEATURE_ID)
        page=ROOT/'themes'/f"{cfg['slug']}.html"
        html=page.read_text()
        with sqlite3.connect(ROOT/'data/sellemy.db') as conn:
            rel=conn.execute('''SELECT a.slug,a.category FROM article_feature_relations r JOIN articles a ON a.article_id=r.article_id WHERE r.feature_id=? AND r.active=1''',(FEATURE_ID,)).fetchall()
            self.assertEqual(conn.execute("SELECT count(*) FROM features WHERE lifecycle_status='published'").fetchone()[0],8)
        self.assertGreaterEqual(len(rel),6)
        self.assertEqual(html.count('class="feature-article-card"'),len(rel))
        self.assertIn(f'https://www.sellemy.jp/themes/{cfg["slug"]}.html',html)
        self.assertTrue((ROOT/'img/themes'/f"{cfg['slug']}.png").is_file())
        for slug,category in rel:
            page=(ROOT/'article'/category/f'{slug}.html').read_text()
            self.assertIn(f'/themes/{cfg["slug"]}.html',page)

    def test_sitemap_and_themes_index(self):
        features=json.loads((ROOT/'config/purpose_features_seed.json').read_text())['features']
        slug=next(v['slug'] for v in features if v['feature_id']==FEATURE_ID)
        self.assertIn(f'https://www.sellemy.jp/themes/{slug}.html',(ROOT/'sitemap.xml').read_text())
        self.assertIn(f'/themes/{slug}.html',(ROOT/'themes/index.html').read_text())


if __name__=='__main__':unittest.main()
