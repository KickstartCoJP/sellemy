import io
import json
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch
from PIL import Image

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'pipeline'))
import cover_webp
import listing_static
import production_deploy


class CoverWebPTest(unittest.TestCase):
    def test_encoded_derivative_keeps_size_and_bindings(self):
        original = io.BytesIO()
        Image.new('RGB', (1536, 1024), (41, 83, 120)).save(original, 'PNG')
        raw = original.getvalue()
        result, receipt = cover_webp.make_webp(raw)
        with Image.open(io.BytesIO(result)) as pic:
            self.assertEqual((pic.format, pic.size), ('WEBP', (1536, 1024)))
        import hashlib
        self.assertEqual(receipt['master_sha256'], hashlib.sha256(raw).hexdigest())
        self.assertEqual(receipt['public_sha256'], hashlib.sha256(result).hexdigest())
        with self.assertRaises(ValueError):
            cover_webp.make_webp(result)

    def test_catalog_uses_declared_asset_and_does_not_accept_external_store(self):
        row = dict(slug='s1', category='gadget', title='T', img='https://www.sellemy.jp/img/s1/s1.webp')
        self.assertIn('src="/img/s1/s1.webp"', listing_static.article_card(row))
        row['img'] = 'https://elsewhere.example/img/s1/s1.webp'
        self.assertNotIn('elsewhere', listing_static.article_card(row))
        self.assertEqual(cover_webp.cover_display_url('/img/s1/s1.png', 's1'), '/img/s1/s1.webp')
        with self.assertRaises(ValueError):
            cover_webp.cover_display_url('/img/s2/s2.png', 's1')

    def test_readback_rejects_missing_hero_different_bytes_or_wrong_mime(self):
        url = 'https://www.sellemy.jp/img/s1/s1.webp'
        hero = '<div class="item-eyecatch"><img src="' + url + '"></div>'
        png = io.BytesIO()
        Image.new('RGB', (12, 12)).save(png, 'PNG')
        data, _ = cover_webp.make_webp(png.getvalue())
        cat = (200, '', json.dumps([{'slug':'s1','img':url}]).encode())
        with tempfile.TemporaryDirectory() as work:
            local = pathlib.Path(work) / 'img/s1/s1.webp'
            local.parent.mkdir(parents=True)
            local.write_bytes(data)
            with patch.object(production_deploy, '_get', return_value=cat), patch.object(production_deploy, '_get_public_cover') as remote:
                remote.return_value = (200, url, 'image/webp', data)
                self.assertEqual(production_deploy._verify_webp_cover('s1', hero, url, pathlib.Path(work)), (200, url))
                with self.assertRaises(production_deploy.ProductionDeployError):
                    production_deploy._verify_webp_cover('s1', '<img src="/wrong.png">', url, pathlib.Path(work))
                remote.return_value = (200, url, 'image/png', data)
                with self.assertRaises(production_deploy.ProductionDeployError):
                    production_deploy._verify_webp_cover('s1', hero, url, pathlib.Path(work))
                remote.return_value = (200, url, 'image/webp', data + b'altered')
                with self.assertRaises(production_deploy.ProductionDeployError):
                    production_deploy._verify_webp_cover('s1', hero, url, pathlib.Path(work))
