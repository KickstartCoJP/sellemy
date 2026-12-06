from pathlib import Path
import json,re
ROOT=Path(__file__).resolve().parents[1]
def test_bathroom_stools_use_case():
    s=(ROOT/'article/dailygoods/bathroom-stools.html').read_text()
    a=next(x for x in json.loads((ROOT/'json/articles.json').read_text()) if x['slug']=='bathroom-stools')
    assert a['title']=='風呂椅子6選｜座面の高さと収納方法で選ぶ' and a['title'] in s and a['summary'] in s
    assert re.findall(r'/dp/([A-Z0-9]{10})',s)==['B005O64HJK','B08G1CS5CC','B0BS8J6HZ5','B005GNT07K','B0FJR3VFG6','B0DB1XMQRG']
    assert '対応する収納具があるか別に確認' not in s
