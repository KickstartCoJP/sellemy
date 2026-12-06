from pathlib import Path
import re,json
ROOT=Path(__file__).resolve().parents[1]
def test_cool_towel_replacement():
    slug='cool-towels-for-summer-6-picks'
    doc=(ROOT/f'article/dailygoods/{slug}.html').read_text()
    ids=re.findall(r'/dp/([A-Z0-9]{10})\?tag=sellemy-22',doc)
    assert len(ids)==len(set(ids))==6 and ids[3]=='B0GQGQ41G4'
    assert 'B0BXP2TGHV' not in doc and '熱中症対策にも効果的' not in doc and 'アイスノン 冷んやりタオル 10包入' in doc
    cat=json.loads((ROOT/'json/products.json').read_text())
    current={x['asin']:x for x in cat if x.get('articleSlug')==slug and x['asin'] in ids}
    assert set(ids)==set(current) and '71i7-fho1pL' in current[ids[3]]['imageUrl'] and '71i7-fho1pL' in doc
