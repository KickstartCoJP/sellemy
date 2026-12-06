from pathlib import Path
import re,json
ROOT=Path(__file__).resolve().parents[1]
def test_binocular_replacement():
    s=(ROOT/'article/gadget/compact-binoculars-for-outings.html').read_text()
    ids=re.findall(r'/dp/([A-Z0-9]{10})',s)
    assert ids==['B00S5XU4DW','B0GJS172ZB','B08L69JY5G','B0DRFG5J47','B0G2B5RFQF','B0FYY4VHTW']
    cat={x['asin']:x for x in json.loads((ROOT/'json/products.json').read_text()) if x.get('articleSlug')=='compact-binoculars-for-outings' and x.get('articleTitle')=='日帰りの行楽に持っていく双眼鏡6選｜重さ・収納・倍率で比較'}
    assert set(ids)==set(cat)
    for a,img in [('B00S5XU4DW','51GNF13b9lL')]:
        assert img in cat[a]['imageUrl'] and img in s
