from pathlib import Path
import re,json
ROOT=Path(__file__).resolve().parents[1]
def test_winter_pajama_replacement():
    s=(ROOT/'article/dailygoods/winter-loungewear-pajamas-6-picks.html').read_text()
    ids=re.findall(r'/dp/([A-Z0-9]{10})',s)
    assert ids==['B0BHNBVTRZ','B0FNL6VBLD','B0FTLDZ9CV','B0FN7BYG14','B0H9694L4T','B0FN78ZWNR']
    cat={x['asin']:x for x in json.loads((ROOT/'json/products.json').read_text()) if x.get('articleSlug')=='winter-loungewear-pajamas-6-picks'}
    assert set(ids)==set(cat)
    for a,img in [('B0H9694L4T','71Zzot0r6lL')]:
        assert img in cat[a]['imageUrl'] and img in s
