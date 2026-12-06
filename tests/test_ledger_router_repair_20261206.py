import json,re,unittest
from pathlib import Path
class RouterRepair(unittest.TestCase):
    def test_exact_products_and_catalog(self):
        root=Path(__file__).resolve().parents[1]
        slug='wifi-routers-6-picks'
        path=f'article/gadget/{slug}.html'
        body=(root/path).read_text()
        cards=re.findall(r'data-asin="([A-Z0-9]{10})"',body)
        rows=[p for p in json.loads((root/'json/products.json').read_text()) if p.get('articleSlug')==slug]
        self.assertCountEqual(cards,[p['asin'] for p in rows])
        self.assertCountEqual(cards,['B0FYNGQP53','B0DRHSSLFS','B0D87CXK9Y','B0BP73KBC2','B0FWQBFZL3','B0HFV84BG4'])
        for asin in cards:
            self.assertIn('https://www.amazon.co.jp/dp/'+asin+'?tag=sellemy-22',body)
        for obsolete in ('B0CCTFRVBK','B0H82HQK8N','モバイルルーター','ポケットWi-Fi'):
            self.assertNotIn(obsolete,body)
        self.assertIn('https://www.sellemy.jp/'+path,body)
        summary=next(a['summary'] for a in json.loads((root/'json/articles.json').read_text()) if a.get('slug')==slug)
        self.assertIn(summary,body)
