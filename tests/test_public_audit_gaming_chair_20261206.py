from pathlib import Path
import re,json
ROOT=Path(__file__).resolve().parents[1]
def test_gaming_chair_replacement():
    slug='gaming-chairs-6-picks'
    doc=(ROOT/f'article/gadget/{slug}.html').read_text()
    ids=re.findall(r'data-asin="([A-Z0-9]{10})"',doc)
    assert len(ids)==len(set(ids))==6 and ids[4]=='B01G8E2ETQ'
    assert 'B0GFM3RMHQ' not in doc and doc.count('AKR-WOLF-GREY')==2
    cat=json.loads((ROOT/'json/products.json').read_text())
    current={x['asin']:x for x in cat if x.get('articleSlug')==slug and x['asin'] in ids}
    assert set(ids)==set(current) and '51sOkrli41L' in current[ids[4]]['imageUrl'] and '51sOkrli41L' in doc
