from pathlib import Path
import re,json
ROOT=Path(__file__).resolve().parents[1]
def test_halloween_treat_replacement():
    s=(ROOT/'article/dailygoods/halloween-candy-treat-sets-6-picks.html').read_text()
    ids=re.findall(r'/dp/([A-Z0-9]{10})',s)
    assert ids==['B0HJNGV3CJ','B0HJNCVJBD','B0HJNZN58K','B0HHHM5FTS','B0H3P2N4W7','B0HHDT4JYK']
    cat={x['asin']:x for x in json.loads((ROOT/'json/products.json').read_text()) if x.get('articleSlug')=='halloween-candy-treat-sets-6-picks'}
    assert set(ids)==set(cat)
    assert '小さな子どもへの配布は避けてください' in cat['B0HHDT4JYK']['description'] and '小さな子どもへの配布は避けてください' in s
    for a,img in [('B0H3P2N4W7','819OJSLrSmL')]:
        assert img in cat[a]['imageUrl'] and img in s
