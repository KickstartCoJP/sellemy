"""The actual public lookup strings must preserve the reviewed card identity."""
from html import escape
from urllib.parse import quote, urlencode, unquote, urlsplit, parse_qs
from bs4 import BeautifulSoup
import pytest
from renderer import render_article, _affiliate_links
from qa import product_card_links_match
from affiliate_config import amazon_url
from tests.fixtures import valid_payload, valid_evidence

NAMES=[
    'ware hendey デザインめし碗 プレミアムブラック',
    'Honest Amish クラシック 顎髭オイル 59.15ml',
    'Beardbrand ビアードオイル＆フェイスモイスチャライザー パールスナップの香り',
    'JS Sloane ビアードオイル 60ml',
    '座布団 43×43cm 型番 A-12/B',
    'A&B セット C+ D#2 25.5mm',
]

def decode(card):
    links=[a['href'] for a in card.select('.links a')]
    rakuten=parse_qs(urlsplit(links[1]).query)['pc'][0]
    yahoo=parse_qs(urlsplit(links[2]).query)['vc_url'][0]
    return (links[0],unquote(urlsplit(rakuten).path[len('/search/mall/'):-1]),
            parse_qs(urlsplit(yahoo).query)['p'][0])

def fixtures():
    p,e=valid_payload(),valid_evidence()
    for item, row, name in zip(p['products'],e['products'],NAMES):
        item['h3']=name
        row['brand']='conflicting source brand'
    return p,e

def test_render_decodes_to_complete_reviewed_names_and_amazon_unchanged():
    p,e=fixtures()
    doc=render_article(p,e)
    cards=BeautifulSoup(doc,'html.parser').select('.item-card')
    assert len(cards)==6
    for card, row, name in zip(cards,e['products'],NAMES):
        assert decode(card)==(amazon_url(row['asin']),name,name)
    assert product_card_links_match(doc,p,e)

@pytest.mark.parametrize('index,wrong',[
    (0,'ware hendey ware hendey デザインめし碗 プレミアムブラッ'),
    (1,'Honest Amish Honest Amish クラシック 顎髭オイル 59'),
    (2,'Beardbrand ビアードオイル フェイスモイスチャラ'),
    (3,'JS Sloane ビアードオイル 60'),
    (4,'座布団 43 4 型番 A 12 B'),
    (5,'A B セット C D2 25 5mm'),
])
def test_qa_detects_actual_truncated_or_changed_search_even_if_generator_would_accept(index,wrong):
    p,e=fixtures()
    doc=render_article(p,e);asin=e['products'][index]['asin']
    correct=_affiliate_links(NAMES[index],asin,'')
    broken=_affiliate_links(wrong,asin,'')
    for dest in (1,2):
        assert not product_card_links_match(doc.replace(escape(correct[dest]),escape(broken[dest]),1),p,e)

def test_qa_rejects_wrong_nested_site_extra_query_and_swapped_search():
    p,e=fixtures();doc=render_article(p,e);first=e['products'][0]['asin']
    a=_affiliate_links(NAMES[0],first,'')
    b=_affiliate_links(NAMES[1],first,'')
    assert not product_card_links_match(doc.replace(escape(a[1]),escape(b[1]),1),p,e)
    wrong=a[2].replace(quote('https://shopping.yahoo.co.jp/search?',safe=''),quote('https://other.example/search?',safe=''))
    assert wrong!=a[2]
    assert not product_card_links_match(doc.replace(escape(a[2]),escape(wrong),1),p,e)
    wrong=a[2]+quote('&p=wrong',safe='')
    assert not product_card_links_match(doc.replace(escape(a[2]),escape(wrong),1),p,e)
