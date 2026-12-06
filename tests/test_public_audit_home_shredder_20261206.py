from pathlib import Path
import re,json
ROOT=Path(__file__).resolve().parents[1]
def test_home_shredder_replacement():
    slug='home-paper-shredders-6-picks'
    doc=(ROOT/f'article/gadget/{slug}.html').read_text()
    ids=re.findall(r'data-asin="([A-Z0-9]{10})"',doc)
    assert len(ids)==len(set(ids))==6 and ids[2]=='B0CQ3Z7VTL'
    assert 'B0H98JNQKW' not in doc and doc.count('400-PSD069')==4 and 'iCODIS' not in doc and '13.5L' in doc
    cat=json.loads((ROOT/'json/products.json').read_text())
    current={x['asin']:x for x in cat if x.get('articleSlug')==slug and x['asin'] in ids}
    assert set(ids)==set(current) and '61BqmWpku6L' in current[ids[2]]['imageUrl'] and '61BqmWpku6L' in doc
