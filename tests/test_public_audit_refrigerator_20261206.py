from pathlib import Path
import re,json
ROOT=Path(__file__).resolve().parents[1]
def test_refrigerator_replacement():
    slug='refrigerators-6-picks'
    doc=(ROOT/f'article/gadget/{slug}.html').read_text()
    ids=re.findall(r'data-asin="([A-Z0-9]{10})"',doc)
    assert len(ids)==len(set(ids))==6 and ids[4]=='B0F21X5YQN'
    assert 'B0G6ZQK9N1' not in doc and doc.count('RCF408LS1JP')==2
    cat=json.loads((ROOT/'json/products.json').read_text())
    current={x['asin']:x for x in cat if x.get('articleSlug')==slug and x['asin'] in ids}
    assert set(ids)==set(current) and '61Q1avvsUnL' in current[ids[4]]['imageUrl'] and '61Q1avvsUnL' in doc
