import json
import re
import sqlite3
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
SLUG = 'wireless-speakers-6-picks'
ASIN = 'B08CXJ3HMF'
EXPECTED = {'B0FDB4KQTK','B0D9YMNXZL','B0CZDPHLB6','B0FBH7BZ19','B0HGL3GFR1'}
TITLE = '気軽に高音質！ワイヤレススピーカー5選'
URL = '/article/gadget/' + SLUG + '.html'

def read(path):
    return (ROOT / path).read_text()

def test_article_safety():
    html = read(URL[1:])
    assert set(re.findall(r'data-asin="([^"]+)"', html)) == EXPECTED
    assert html.count('class="item-card"') == 5
    assert html.count('class="link-button"') == 15
    assert html.count('Soundcore 3') == 1
    assert ASIN not in html and '71MIPdIMnVL' not in html
    assert 'Anker Soundcore 3 (' not in unquote(html)
    assert '<h1>'+TITLE+'</h1>' in html
    assert '6選' not in html and '6商品' not in html
    for item in ['A3117','2022年12月16日〜2025年10月21日','シリアルナンバー','対象と判定された個体','発火','使用を中止','https://corp.ankerjapan.com/news/579','https://www.ankerjapan.com/pages/202510-support']:
        assert item in html
    assert [x.count('class="item-card"') for x in re.findall(r'<section id="(?:lowrange|midrange|highrange)">.*?</section>',html,re.S)] == [2,1,2]

def test_catalog():
    cards = re.findall(r'<a class="item-card" href="'+re.escape(URL)+r'">.*?</a>',read('products.html'),re.S)
    assert len(cards)==5
    assert all('Soundcore 3' not in x and '71MIPdIMnVL' not in x and TITLE in x for x in cards)
    products = [x for x in json.loads(read('json/products.json')) if x.get('articleSlug')==SLUG]
    assert len(products)==5 and {x['asin'] for x in products}==EXPECTED
    assert all(x['articleTitle']==TITLE for x in products)
    article = [x for x in json.loads(read('json/articles.json')) if x['slug']==SLUG]
    assert len(article)==1 and article[0]['title']==TITLE and '5商品' in article[0]['summary']
    for path in ['articles.html','article/gadget/topics/av.html']:
        assert TITLE in read(path) and TITLE.replace('5選','6選') not in read(path)

def test_sources():
    payload=json.loads(read('data/payloads/'+SLUG+'.json'))
    evidence=json.loads(read('data/evidence/'+SLUG+'.json'))
    assert payload['h1']==TITLE
    assert {x['asin'] for x in evidence['products']}==EXPECTED
    refs={x['ref'] for x in payload['products']}
    assert len(refs)==5 and 'p4' not in refs and refs=={x['ref'] for x in evidence['products']}
    assert [len(x['product_refs']) for x in payload['comparison_groups']]==[2,1,2]
    assert {r for x in payload['comparison_groups'] for r in x['product_refs']}==refs
    assert '対象と判定された個体' in payload['lead']
    with sqlite3.connect('file:'+str(ROOT/'data/sellemy.db')+'?mode=ro',uri=True) as db:
        assert db.execute('pragma integrity_check').fetchone()==('ok',)
        assert not db.execute('select 1 from products where asin=?',(ASIN,)).fetchall()
        rows=db.execute('select product_id,article_title from product_articles where article_slug=?',(SLUG,)).fetchall()
        assert {r[0] for r in rows}=={'AMZ-'+x for x in EXPECTED} and all(r[1]==TITLE for r in rows)
        assert db.execute('select title from articles where slug=?',(SLUG,)).fetchone()==(TITLE,)
