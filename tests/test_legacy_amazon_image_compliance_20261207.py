import json
import unittest
from pathlib import Path
from urllib.parse import urlsplit
from pipeline.listing_static import START, END

ROOT=Path(__file__).resolve().parents[1]
F=json.loads((ROOT/'tests/fixtures/legacy_amazon_image_compliance_20261207.json').read_text())

class TestLegacyAmazonImages(unittest.TestCase):
    def test_all_affected_images_use_amazon(self):
        rows=json.loads((ROOT/'json/products.json').read_text())
        observed={row['imageUrl'] for row in rows}
        rendered=(ROOT/'products.html').read_text()
        static_cards=rendered.split(START)[1].split(END)[0]
        self.assertNotIn('https://www.sellemy.jp/img/',static_cards)
        for old,url in F['additional_static'].items():
            self.assertEqual(urlsplit(url).hostname,'m.media-amazon.com')
            self.assertNotIn(old,static_cards)
            if old not in F.get("retired_static", []):
                self.assertIn(url,static_cards)
        html='\n'.join((ROOT/f).read_text() for f in F['articles'])
        for old, target in F['targets'].items():
            url=target['url']
            self.assertEqual(urlsplit(url).hostname, 'm.media-amazon.com')
            self.assertNotIn(old, html+rendered)
            self.assertTrue(url in observed or url in html, old)

    def test_renamed_same_asin_images_are_preserved(self):
        rows=json.loads((ROOT/'json/products.json').read_text())
        targets={x['asin']:x['url'] for x in F['targets'].values() if x['slug']=='vitamin-c-serums'}
        for asin in ('B01M0EWEZK','B07DH4L2L7'):
            row=next(x for x in rows if x['asin']==asin and x['articleSlug']=='vitamin-c-serums')
            self.assertEqual(row['imageUrl'],targets[asin])
            self.assertEqual(urlsplit(row['amazonUrl']).path,'/dp/'+asin)

    def test_rebased_files_equal_verified_url_only_transformation(self):
        import hashlib
        for path, expected in F["rebase_expected_sha256"].items():
            with self.subTest(path=path):
                self.assertEqual(hashlib.sha256((ROOT/path).read_bytes()).hexdigest(), expected)
