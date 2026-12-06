from pathlib import Path
import re,json
ROOT=Path(__file__).resolve().parents[1]
def test_vr_followup_products():
    s=(ROOT/'article/gadget/vr-headsets-6-picks.html').read_text()
    ids=re.findall(r'/dp/([A-Z0-9]{10})',s)
    assert ids==['B0GSJTCGDX','B0GSJSSY85','B09XQGZCWN','B0GL7RSYTS','B0HGPV7NC2','B0D9K3KLF4']
    cat={x['asin']:x for x in json.loads((ROOT/'json/products.json').read_text()) if x.get('articleSlug')=='vr-headsets-6-picks'}
    assert set(ids)==set(cat)
    assert 'オリジナルリモコン' in cat['B0GSJSSY85']['name'] and 'ヘッドフォンセット' in cat['B0GL7RSYTS']['name'] and 'イヤホン&amp;オリジナルリモコン' not in s
    for a,img in [('B09XQGZCWN','61a7xahuq-L')]:
        assert img in cat[a]['imageUrl'] and img in s
