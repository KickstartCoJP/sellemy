from pathlib import Path
import re,json
ROOT=Path(__file__).resolve().parents[1]
def test_rice_bin_replacement():
    slug='rice-storage-bins-6-picks'
    doc=(ROOT/f'article/dailygoods/{slug}.html').read_text()
    ids=re.findall(r'data-asin="([A-Z0-9]{10})"',doc)
    assert len(ids)==len(set(ids))==6 and ids[5]=='B07HMHBMKM'
    assert 'B0GPBL14Z4' not in doc and doc.count('tower%203760')==2 and 'あわせて約1.8kg' not in doc and '1合ずつ12区画' in doc
    cat=json.loads((ROOT/'json/products.json').read_text())
    current={x['asin']:x for x in cat if x.get('articleSlug')==slug and x['asin'] in ids}
    assert set(ids)==set(current) and '71maFfheb8L' in current[ids[5]]['imageUrl'] and '71maFfheb8L' in doc
