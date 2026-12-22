import json,re,sqlite3
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
SLUG="wash-off-face-masks"
ASIN="B0HGWXMHKV"
IMAGE="61Ri-Da5-3L"
URL="/article/beauty/"+SLUG+".html"
EXPECTED={"B01H6EHVK4","B07JQSQJWY","B084362MGM","B00TESNHLS","B0BTP2D1W3"}
def read(path):return (ROOT/path).read_text()
def test_article():
    h=read(URL[1:])
    assert set(re.findall(r'data-asin="([^"]+)"',h))==EXPECTED
    assert h.count('class="item-card"')==5 and h.count('class="link-button"')==15
    assert ASIN not in h and IMAGE not in h
    assert h.count("ワフードメイド 発酵酒粕パック")==1
    for s in ("HSKパック","4961989609508","指定ロット","すべての製品が対象ではありません","使用を中止","推薦と購入リンクを保留","recallno=2-13094","00000036337","蔵元発 灘 純米酒と酒粕のパック"):
        assert s in h
    assert [x.count('class="item-card"') for x in re.findall(r'<section id="(?:popular|sake_ingredients|five_minute_use)">.*?</section>',h,re.S)]==[2,1,2]
def test_catalog():
    cards=re.findall(r'<a class="item-card" href="'+re.escape(URL)+r'">.*?</a>',read("products.html"),re.S)
    assert len(cards)==5 and all(IMAGE not in x and "ワフードメイド 発酵酒粕パック" not in x for x in cards)
    rows=json.loads(read("json/products.json"))
    assert not any(x.get("asin")==ASIN for x in rows)
    assert {x["asin"] for x in rows if x.get("articleSlug")==SLUG}==EXPECTED
def test_sources_and_database():
    p=json.loads(read("data/payloads/"+SLUG+".json"))
    e=json.loads(read("data/evidence/"+SLUG+".json"))
    assert {x["asin"] for x in e["products"]}==EXPECTED
    assert {x["asin"] for g in e["selection"]["axes"] for x in g["products"]}==EXPECTED
    assert {x["ref"] for x in p["products"]}=={x["ref"] for x in e["products"]}=={r for g in p["comparison_groups"] for r in g["product_refs"]}
    assert "p3" not in {x["ref"] for x in p["products"]}
    assert "product_acceptance" not in e and not (ROOT/"data/acceptance"/(SLUG+".json")).exists()
    with sqlite3.connect("file:"+str(ROOT/"data/sellemy.db")+"?mode=ro",uri=True) as db:
        assert db.execute("pragma integrity_check").fetchone()==("ok",)
        assert not db.execute("select 1 from products where asin=?",(ASIN,)).fetchall()
        assert {r[0] for r in db.execute("select product_id from product_articles where article_slug=?",(SLUG,))}=={"AMZ-"+x for x in EXPECTED}
