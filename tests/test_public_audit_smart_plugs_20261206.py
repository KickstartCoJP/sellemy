from pathlib import Path
import re,json
ROOT=Path(__file__).resolve().parents[1]
def test_smart_plug_replacements():
    s=(ROOT/'article/gadget/smart-plugs-6-picks.html').read_text()
    ids=re.findall(r'/dp/([A-Z0-9]{10})',s)
    assert ids==['B0GL817VN7','B0C9PYN7RN','B0GGGZCMWH','B0DT6S7NZ8','B0DT6YMTXH','B08G1G1DVT']
    assert '電気ストーブ' in s and '遠隔操作しない' in s
    cat={x['asin']:x for x in json.loads((ROOT/'json/products.json').read_text()) if x.get('articleSlug')=='smart-plugs-6-picks'}
    assert set(ids)==set(cat)
    for a,img in [('B0C9PYN7RN','51SYSr0DRSL'),('B0GGGZCMWH','51OW7iYmNfL'),('B08G1G1DVT','41njyEwbgtL')]:
        assert img in cat[a]['imageUrl'] and img in s
