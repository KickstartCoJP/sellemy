from pathlib import Path
import re,json
ROOT=Path(__file__).resolve().parents[1]
def test_christmas_tree_replacement():
    slug='christmas-trees-ornaments-6-picks'
    doc=(ROOT/f'article/dailygoods/{slug}.html').read_text()
    ids=re.findall(r'data-asin="([A-Z0-9]{10})"',doc)
    assert len(ids)==len(set(ids))==6 and ids[4]=='B07YCD2BCR'
    assert 'B0G1Y97GBZ' not in doc and doc.count('%E3%83%96%E3%83%A9%E3%83%B3%E3%82%B7%E3%82%A7%2028063')==2 and '玄関装飾用リース' not in doc
    cat=json.loads((ROOT/'json/products.json').read_text())
    current={x['asin']:x for x in cat if x.get('articleSlug')==slug and x['asin'] in ids}
    assert set(ids)==set(current) and '71s2O175KPL' in current[ids[4]]['imageUrl'] and '71s2O175KPL' in doc
