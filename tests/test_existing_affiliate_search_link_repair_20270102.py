"""Independent proof that historical correction changes only the two shop hrefs."""
import re
from html import escape
from urllib.parse import quote, urlencode, urlsplit, parse_qs, unquote
from bs4 import BeautifulSoup

MASK = re.compile(r'href="https://(?:hb\.afl\.rakuten\.co\.jp/hgc/47664979\.04b12aff\.4766497a\.9509b1ad/\?pc=|ck\.jp\.ap\.valuecommerce\.com/servlet/referral\?sid=2770133&amp;pid=891600365&amp;vc_url=)[^"]*"')

def assert_link_only(before, after, payload, evidence):
    assert len(MASK.findall(before))==len(MASK.findall(after))==12
    assert MASK.sub('href="EXACT-SHOP-SEARCH"',before)==MASK.sub('href="EXACT-SHOP-SEARCH"',after)
    products={x['asin']:x for x in evidence['products']}
    names={x['ref']:x for x in payload['products']}
    cards=BeautifulSoup(after,'html.parser').select('.item-card[data-asin]')
    assert len(cards)==6 and set(products)=={c['data-asin'] for c in cards}
    for c in cards:
        x=products[c['data-asin']];p=names[x['ref']];n=' '.join(p['h3'].split())
        assert c['data-product-id']==x['product_id']
        assert c.select_one('h3').get_text()==p['h3']
        assert c.select_one('p').get_text()==p['description']
        assert c.select_one('img')['src']==x['image_url']
        a,r,y=[z['href'] for z in c.select('.links a')]
        assert a=='https://www.amazon.co.jp/dp/'+x['asin']+'?tag=sellemy-22'
        rout=urlsplit(r);yout=urlsplit(y)
        assert (rout.scheme,rout.netloc,rout.path,rout.fragment)==('https','hb.afl.rakuten.co.jp','/hgc/47664979.04b12aff.4766497a.9509b1ad/','')
        assert (yout.scheme,yout.netloc,yout.path,yout.fragment)==('https','ck.jp.ap.valuecommerce.com','/servlet/referral','')
        rq=parse_qs(rout.query);yq=parse_qs(yout.query)
        assert set(rq)=={'pc'} and len(rq['pc'])==1
        assert set(yq)=={'sid','pid','vc_url'} and yq['sid']==['2770133'] and yq['pid']==['891600365'] and len(yq['vc_url'])==1
        rinner=urlsplit(rq['pc'][0]);yinner=urlsplit(yq['vc_url'][0])
        assert (rinner.scheme,rinner.netloc,rinner.query,rinner.fragment)==('https','search.rakuten.co.jp','','')
        assert rinner.path.startswith('/search/mall/') and rinner.path.endswith('/')
        assert unquote(rinner.path[len('/search/mall/'):-1])==n
        assert (yinner.scheme,yinner.netloc,yinner.path,yinner.fragment)==('https','shopping.yahoo.co.jp','/search','')
        assert parse_qs(yinner.query)=={'p':[n]}

def test_link_only_proof_rejects_unrelated_html_or_wrong_model():
    import pytest
    from tests.fixtures import valid_payload,valid_evidence
    from renderer import render_article
    p,e=valid_payload(),valid_evidence()
    doc=render_article(p,e)
    s=BeautifulSoup(doc,'html.parser')
    original=doc
    for c,x in zip(s.select('.item-card'),e['products']):
        t=c.select_one('h3').get_text()
        a,r,y=[z['href'] for z in c.select('.links a')]
        rnew='https://hb.afl.rakuten.co.jp/hgc/47664979.04b12aff.4766497a.9509b1ad/?pc='+quote('https://search.rakuten.co.jp/search/mall/'+quote(t,safe='')+'/',safe='')
        ynew='https://ck.jp.ap.valuecommerce.com/servlet/referral?sid=2770133&pid=891600365&vc_url='+quote('https://shopping.yahoo.co.jp/search?'+urlencode({'p':t}),safe='')
        doc=doc.replace('href="'+escape(r)+'"','href="'+escape(rnew)+'"',1).replace('href="'+escape(y)+'"','href="'+escape(ynew)+'"',1)
    assert_link_only(original,doc,p,e)
    with pytest.raises(AssertionError):
        assert_link_only(original,doc.replace('<h1>','<h1>unexpected ',1),p,e)
    with pytest.raises(AssertionError):
        assert_link_only(original,doc.replace('tag=sellemy-22','tag=wrong',1),p,e)
    with pytest.raises(AssertionError):
        assert_link_only(original,doc.replace('pc=','wrong=',1),p,e)
