from pathlib import Path
import re,json
ROOT=Path(__file__).resolve().parents[1]
def test_drawer_divider_replacements():
    s=(ROOT/'article/dailygoods/wool-knitting-yarns.html').read_text()
    ids=re.findall(r'/dp/([A-Z0-9]{10})',s)
    assert ids==['B098QMGG3C','B098QNK8VJ','B07D11663L','B01N7Z8PH6','B00AUC7G6O','B0CVH7WB9B']
    cat={x['asin']:x for x in json.loads((ROOT/'json/products.json').read_text()) if x.get('articleSlug')=='wool-knitting-yarns'}
    assert set(ids)==set(cat)
    for a,img in [('B01N7Z8PH6','71-VG46mvGL')]:
        assert img in cat[a]['imageUrl'] and img in s
