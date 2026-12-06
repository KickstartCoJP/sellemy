from pathlib import Path
import re,json
ROOT=Path(__file__).resolve().parents[1]
def test_six_distinct_colored_polishes():
    slug='summer-nail-polish-6-selection'
    doc=(ROOT/f'article/beauty/{slug}.html').read_text()
    ids=re.findall(r'data-asin="([A-Z0-9]{10})"',doc)
    assert ids==['B0C82BTXQD', 'B09V5BC6VV', 'B0BTP4H9GM', 'B07SC25Y74', 'B01CNFB1NO', 'B08KSXGVJQ']
    assert re.findall(r'/dp/([A-Z0-9]{10})[?]tag=sellemy-22',doc)==ids
    assert '淡いグレーのトーン' not in doc and '青い翡翠' in doc
    catalog=[x for x in json.loads((ROOT/'json/products.json').read_text()) if x.get('articleSlug')==slug]
    assert set(x['asin'] for x in catalog)==set(ids) and len({x['brand'] for x in catalog})==6
    assert all(x['imageUrl'] in doc and x['amazonUrl'] in doc for x in catalog)
