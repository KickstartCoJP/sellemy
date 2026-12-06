from pathlib import Path
import re,json
ROOT=Path(__file__).resolve().parents[1]
def test_oil_pot_replacement():
    s=(ROOT/'article/dailygoods/kitchen-oil-pots-6-picks.html').read_text()
    ids=re.findall(r'/dp/([A-Z0-9]{10})',s)
    assert ids==['B0FLX8JNN5','B08K8WZFQT','B0HB2TNFNZ','B0H5NH79YP','B0F1FPXFQ7','B0F2F4DWD5']
    cat={x['asin']:x for x in json.loads((ROOT/'json/products.json').read_text()) if x.get('articleSlug')=='kitchen-oil-pots-6-picks'}
    assert set(ids)==set(cat)
    assert '3.5L' in cat['B0F2F4DWD5']['name'] and '3.5L' in s and '2Lステンレス' not in s
    for a,img in [('B08K8WZFQT','41cqQjyqyRL')]:
        assert img in cat[a]['imageUrl'] and img in s
