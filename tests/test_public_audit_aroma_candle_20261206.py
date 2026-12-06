from pathlib import Path
import re,json
ROOT=Path(__file__).resolve().parents[1]
def test_aroma_candle_replacement():
    slug='easy-aroma-candles-6-picks'
    doc=(ROOT/f'article/dailygoods/{slug}.html').read_text()
    ids=list(dict.fromkeys(re.findall(r'/dp/([A-Z0-9]{10})\?tag=sellemy-22',doc)))
    assert len(ids)==len(set(ids))==6 and ids[5]=='B001MJ065C'
    assert 'B01N3AQ355' not in doc and 'レモンラベンダー' in doc
    cat=json.loads((ROOT/'json/products.json').read_text())
    current={x['asin']:x for x in cat if x.get('articleSlug')==slug and x['asin'] in ids}
    assert set(ids)==set(current) and '719G2xV2x1L' in current[ids[5]]['imageUrl'] and '719G2xV2x1L' in doc
