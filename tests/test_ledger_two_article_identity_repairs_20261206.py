import json,re,unittest
from pathlib import Path

class RepairReadback(unittest.TestCase):
    def test_cards_catalog_and_exact_urls(self):
        root=Path(__file__).resolve().parents[1]
        products=json.loads((root/'json/products.json').read_text())
        for folder,slug,added,removed in (
            ('gadget','4k-liquid-crystal-tvs-6-picks',('B0GL4RTZSS','B092VF21ZM'),('B0H1CMJQVP','B0H1C2XSCZ')),
            ('dailygoods','throat-lozenges-gargle-6-picks',('B0BYZC7HSK',),('B0H5HX9K86',)),
        ):
            doc=(root/f'article/{folder}/{slug}.html').read_text()
            cards=re.findall(r'data-asin="([A-Z0-9]{10})"',doc)
            catalog=[p['asin'] for p in products if p.get('articleSlug')==slug]
            self.assertEqual(6,len(set(cards)))
            self.assertCountEqual(cards,catalog)
            self.assertIn(f'https://www.sellemy.jp/article/{folder}/{slug}.html',doc)
            for asin in added:
                self.assertIn(asin,cards)
                self.assertIn(f'https://www.amazon.co.jp/dp/{asin}?tag=sellemy-22',doc)
            for asin in removed:
                self.assertNotIn(asin,doc)
