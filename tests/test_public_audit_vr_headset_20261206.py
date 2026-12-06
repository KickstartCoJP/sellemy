from pathlib import Path
import re,json
ROOT=Path(__file__).resolve().parents[1]
def test_vr_headset_replacement():
    slug='vr-headsets-6-picks'
    doc=(ROOT/f'article/gadget/{slug}.html').read_text()
    ids=re.findall(r'data-asin="([A-Z0-9]{10})"',doc)
    assert len(ids)==len(set(ids))==6 and ids[5]=='B0D9K3KLF4'
    assert 'B0F8VJ57Q1' not in doc and doc.count('PICO%204%20Ultra%20256GB')==2 and not re.search(r'p[1-6]は|p[1-6]とp[1-6]',doc)
    cat=json.loads((ROOT/'json/products.json').read_text())
    current={x['asin']:x for x in cat if x.get('articleSlug')==slug and x['asin'] in ids}
    assert set(ids)==set(current) and '51210pn05eL' in current[ids[5]]['imageUrl'] and '51210pn05eL' in doc
