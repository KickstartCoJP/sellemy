from pathlib import Path
import re,json
ROOT=Path(__file__).resolve().parents[1]
def test_fridge_deodorizer_replacement():
    slug='refrigerator-deodorizers'
    doc=(ROOT/f'article/dailygoods/{slug}.html').read_text()
    ids=re.findall(r'data-asin="([A-Z0-9]{10})"',doc)
    assert len(ids)==len(set(ids))==6 and ids[1]=='B071G5JGYR'
    assert 'B082XZX3LZ' not in doc and '厚さ約15mm' in doc and '240gの大型では' not in doc
    cat=json.loads((ROOT/'json/products.json').read_text())
    current={x['asin']:x for x in cat if x.get('articleSlug')==slug and x['asin'] in ids}
    assert set(ids)==set(current) and '81WvH3Bb-tL' in current[ids[1]]['imageUrl'] and '81WvH3Bb-tL' in doc
