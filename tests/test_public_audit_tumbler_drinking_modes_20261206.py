import json,re,subprocess,unittest
from pathlib import Path
class TumblerModes(unittest.TestCase):
    def test_drink_modes_and_unchanged_links(self):
        r=Path(__file__).resolve().parents[1]
        s='insulated-tumblers-for-autumn-6-picks'
        p=next((r/'article').glob('*/'+s+'.html'))
        t=p.read_text()
        self.assertIn('保温できることと、熱い飲み物をストローで飲めることは別',t)
        self.assertIn('冷たい飲み物に使うストロー付き大容量タイプ',t)
        self.assertNotIn('運転中',t)
        orig=subprocess.check_output(['git','show','HEAD^:'+str(p.relative_to(r))],cwd=r).decode()
        self.assertEqual(re.findall(r'href="([^"]+)"',orig),re.findall(r'href="([^"]+)"',t))
        products=json.loads((r/'json/products.json').read_text())
        for asin in ('B0FJ7XDH7M','B0D1BW5BFP'):
            row=next(x for x in products if x['articleSlug']==s and x['asin']==asin)
            self.assertIn('熱い飲み物をストローで飲める',row['description'])
