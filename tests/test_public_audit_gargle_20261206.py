from pathlib import Path
import re,json
ROOT=Path(__file__).resolve().parents[1]
def test_gargle_products_and_label():
    s=(ROOT/'article/dailygoods/throat-lozenges-gargle-6-picks.html').read_text()
    ids=re.findall(r'/dp/([A-Z0-9]{10})',s)
    assert ids==['B07WT23R35','B0DMRYGLLQ','B0BYZC7HSK','B0BKFJZ2MX','B0FF9JXPLC','B0CPHTK3W2']
    cat={x['asin']:x for x in json.loads((ROOT/'json/products.json').read_text()) if x.get('articleSlug')=='throat-lozenges-gargle-6-picks'}
    assert set(ids)==set(cat)
    assert 'CPC' in cat['B0DMRYGLLQ']['description'] and 'メントール系の有効成分' not in s and '有効成分の強さ' not in s
    for a,img in [('B0BKFJZ2MX','81SFKf3ATuL')]:
        assert img in cat[a]['imageUrl'] and img in s
