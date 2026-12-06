from pathlib import Path
import json,re
ROOT=Path(__file__).resolve().parents[1]
def test_nail_curing_copy():
    doc=(ROOT/'article/beauty/press-on-nail-stickers-6-picks.html').read_text()
    a=next(x for x in json.loads((ROOT/'json/articles.json').read_text()) if x['slug']=='press-on-nail-stickers-6-picks')
    assert a['title']=='硬化タイプのジェルネイルシール｜ランプで仕上げる6つのデザイン' and a['summary'] in doc
    assert '貼るだけ' not in doc and '色柄違い' in doc and 'ジェルランプで硬化' in doc
    assert re.findall(r'/dp/([A-Z0-9]{10})',doc)==['B0F5PWLG3Y','B0FLPSQY5C','B0GRYKVJ8D','B0GRXYBSF6','B0GRY7WGCY','B0FW4RHH8J']
