from pathlib import Path
import re,json
ROOT=Path(__file__).resolve().parents[1]
def test_drawer_divider_replacements():
    s=(ROOT/'article/dailygoods/drawer-organizer-dividers.html').read_text()
    ids=re.findall(r'/dp/([A-Z0-9]{10})',s)
    assert ids==['B0GK5NTCR5','B0DRTTT1R8','B09GFJN27K','B06XCRGD3L','B0CR6JVMLL','B0C4L9MTB7']
    cat={x['asin']:x for x in json.loads((ROOT/'json/products.json').read_text()) if x.get('articleSlug')=='drawer-organizer-dividers'}
    assert set(ids)==set(cat)
    for a,img in [('B0DRTTT1R8','81V4Rk5eBrL'),('B06XCRGD3L','51r5I26RTgL')]:
        assert img in cat[a]['imageUrl'] and img in s
