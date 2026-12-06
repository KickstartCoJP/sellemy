import json,re,subprocess,unittest
from pathlib import Path
class SewingCurrentCatalog(unittest.TestCase):
    def test_version_residue_only(self):
        root=Path(__file__).resolve().parents[1]; slug='home-sewing-machines-comparison'
        articles=(root/'article/gadget'/f'{slug}.html').read_text()
        shown=re.findall(r'https://www.amazon.co.jp/dp/([A-Z0-9]{10})\?tag=sellemy-22',articles)
        incoming=json.loads(subprocess.check_output(['git','show','HEAD^:json/products.json'],cwd=root))
        out=json.loads((root/'json/products.json').read_text())
        removed={'B0G58PL536','B0HJ1L5MN5','B0HHX3K1S1','B0HGLTCZFX','B0HGL1XHN9','B0HF7NPXQV'}
        self.assertEqual(out,[p for p in incoming if not (p.get('articleSlug')==slug and p['asin'] in removed)])
        self.assertCountEqual(shown,[p['asin'] for p in out if p.get('articleSlug')==slug])
        self.assertEqual(len(set(shown)),6)
