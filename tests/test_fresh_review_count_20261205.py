from pathlib import Path
from unittest.mock import Mock, patch
import sys
import pytest

sys.path[:0]=[str(Path(__file__).resolve().parents[1]/'pipeline'),str(Path(__file__).resolve().parent)]
from fresh_review_count import FreshReviewPool, POLICY, eligible_rating
from product_sources import fetch_amazon_item_source, fetch_manufacturer_source
import growth_role_business as b
from test_candidate_first_20261201 import product, TOPIC, dedupe
from test_product_sources import response as amazon_response, ASIN, TITLE, BODY

def row(i,count,rating=4.2):
    return {**product(i), 'review_count':count,'rating':rating}

def official(p):
    return {**p, 'review_count':0, 'rating':None, 'sources':[{'source_type':'manufacturer_official',
        'verified':True,'exact_product_match':True,'url':'https://maker.example/item','excerpt':'exact product'}]}

def pool(rows, prior=None, zero=None):
    find=Mock(return_value=rows)
    verify=Mock(side_effect=lambda p,**_:p)
    zero=zero or Mock(side_effect=official)
    result=FreshReviewPool(TOPIC,search=find,verify=verify,verify_unrated=zero,dedupe=dedupe,prior=prior)
    return result,find,verify,zero

def test_high_review_count_stops_relaxation():
    rows=[row(i,100+i) for i in range(1,8)]+[row(9,4),row(10,None,None)]
    p,find,verify,zero=pool(rows)
    assert len(p.fill())==7
    assert [x['minimum'] for x in p.trace['review_count_tiers']]==[100]
    assert verify.call_count==7
    zero.assert_not_called()
    assert find.call_count==3

def test_progressive_shortage_retains_products_and_stops_at_first_complete_tier():
    rows=[row(i,c) for i,c in enumerate([300,110,55,30,8,5,2],1)]
    p,find,verify,zero=pool(rows)
    assert [x['review_count'] for x in p.fill()]==[300,110,55,30,8,5]
    assert [x['minimum'] for x in p.trace['review_count_tiers']]==[100,50,20,5]
    zero.assert_not_called()
    assert verify.call_count==6
    first={x['asin'] for x in p.pool}
    bad=p.pool[-1]['asin']
    assert {x['asin'] for x in p.reject({bad})} >= first-{bad}
    assert p.pool[-1]['review_count']==2
    assert find.call_count==3 # no repeated search
    assert verify.call_count==7

def test_final_tier_rejects_low_stars_unknown_and_unconfirmed_zero():
    rows=[row(i,c) for i,c in enumerate([200,110,50,20,1],1)]
    rows += [row(6,100,3.9),row(7,0,None),row(8,None,None),row(9,0,None),row(10,None,4.2)]
    zero=Mock(side_effect=lambda p: official(p) if p['asin']==rows[-2]['asin'] else None)
    p,_,_,zero=pool(rows,zero=zero)
    assert len(p.fill())==6
    assert p.pool[-1]['asin']==rows[-2]['asin']
    assert p.pool[-1]['review_count']==0
    assert zero.call_count==3
    assert [x['minimum'] for x in p.trace['review_count_tiers']]==[100,50,20,5,0]

def test_missing_observation_is_not_zero_and_official_requires_exact_proof():
    candidate=row(1,None,None)
    source={'verified':True,'title':candidate['amazon_title'],'brand':'Example'}
    with patch.object(b,'fetch_amazon_item_source',return_value=source),patch.object(b,'research_selected') as search:
        assert b._verified_unrated_product(candidate) is None
        search.assert_not_called()
    with patch.object(b,'fetch_amazon_item_source',return_value={**source,'observed_review_count':0}),patch.object(b,'research_selected',side_effect=lambda rows,**kw:rows) as search:
        assert b._verified_unrated_product(candidate) is None
        assert search.call_args.kwargs=={'exact_identity':True}
    with patch.object(b,'fetch_amazon_item_source',return_value={**source,'observed_review_count':0}),patch.object(b,'research_selected',side_effect=lambda rows,**kw:[official(rows[0])]):
        assert b._verified_unrated_product(candidate)['review_count']==0
    with patch.object(b,'fetch_amazon_item_source',return_value={**source,'observed_review_count':3,'has_observed_rating':True}),patch.object(b,'research_selected') as search:
        assert b._verified_unrated_product(row(1,0,None)) is None
        search.assert_not_called()

def test_amazon_actual_review_absence_vs_missing_or_positive():
    for extra,expected in [('',None),('<div id="customerReviews">評価はまだありません</div>',0),
                            ('<div id="customerReviews">まだカスタマーレビューはありません</div>',0),
                            ('<span id="acrCustomerReviewText">3個の評価</span>',3)]:
        with patch('product_sources.requests.get',return_value=amazon_response(body=BODY+extra)):
            assert fetch_amazon_item_source(ASIN,TITLE,review_status=True).get('observed_review_count')==expected
            assert 'observed_review_count' not in fetch_amazon_item_source(ASIN,TITLE)

@pytest.mark.parametrize('heading,expected', [
    ('Example 2027年 手帳 AB-123 A5',True),
    ('Example 2026年 手帳 AB-123 A5',False),
    ('Example 2027年 手帳 AB-124 A5',False),
    ('Example 2027年 手帳 AB-123 B6',False),
    ('Example 手帳',False),
])
def test_exact_annual_product_confirmation(heading,expected):
    title='Example 2027年 手帳 AB-123 A5'
    url='https://example.jp/product/ab123'
    html=f'<html><title>{heading}</title><main><h1>{heading}</h1><p>メーカー Example</p></main></html>'
    with patch('product_sources.requests.get',return_value=Mock(status_code=200,url=url,text=html)):
        result=fetch_manufacturer_source(url,{'brand':'Example','amazon_title':title},exact_identity=True)
    assert bool(result)==expected
    if result:assert result['exact_product_match']

def test_old_discovery_rating_filter_remains_identical():
    def raw(i,count,rating):
        return {'asin':f'B{i:09d}','title':f'Unique item {i}', 'image_url':f'https://example.jp/{i}.png',
                'review_count':count,'rating':rating}
    rows=[raw(1,100,4),raw(2,99,4),raw(3,0,None),raw(4,100,3.9),raw(5,None,None)]
    with patch.object(b,'AutositeDiscoveryAdapter') as a,patch('product_candidate_registry.is_ng',return_value=False):
        a.return_value.search_amazon_live.return_value=rows
        old=b.discover_products({'query':'test','_raw_only':True},cache_only=False)
        fresh=b.discover_products({'query':'test','_raw_only':True,'_fresh_review_candidates':True},cache_only=False)
    assert [p['asin'] for p in old]==[rows[0]['asin']]
    assert {p['asin'] for p in fresh}=={rows[i]['asin'] for i in (0,1,2,4)}

def test_fresh_entry_passes_six_through_existing_safety_and_qa():
    rows=[{**row(i,c),'sources':[dict(source_type='marketplace_item',verified=True,
           url=f'https://example.test/dp/fixture-{i}',excerpt=f'Verified model {i}')]}
          for i,c in enumerate([120,105,80,25,5,1],1)]
    with patch.object(b,'discover_products',return_value=rows),patch.object(b,'_verified_product',side_effect=lambda p,**_:p),\
         patch('planning_runtime.plan_candidate_groups',return_value=({'mode':'standard','groups':[]},{'source':'test'})) as planner,\
         patch('safety_recall.unsafe_products',return_value=([],{})) as safety,\
         patch.object(b,'independent_review',return_value={'receipt':'accepted'}) as review,\
         patch.object(b,'receipt_issues',return_value=[]):
        topic,six,probes=b._select_candidate_first_topic(TOPIC,{},cache_only=False,fresh_review_policy=True)
    assert topic['review_count_policy']==POLICY
    planner.assert_called_once()
    assert len(planner.call_args.args[1])==6
    assert len(six)==6
    assert len(safety.call_args.args[0])==6
    assert [p['asin'] for p in review.call_args.args[0]['products']]==[p['asin'] for p in six]
    assert probes[0]['discovery']['review_count_tiers'][-1]['minimum']==0

@pytest.mark.parametrize('state,marker,expected',[
    ({'source':'legacy_repair','published_commit':'abc'},POLICY,False),
    ({'source':'legacy_repair'},POLICY,False),
    ({'source':'runtime','published_commit':'abc'},POLICY,False),
    ({'source':'runtime'},None,False),
    ({'source':'runtime'},POLICY,True),
])
def test_existing_recovery_never_enters_relaxation(state,marker,expected):
    topic={**TOPIC,'review_count_policy':marker}
    with patch('product_candidate_registry.is_ng',return_value=False),\
         patch.object(b,'read_artifact',return_value={}),patch.object(b,'load_job',return_value=state),\
         patch.object(b,'_select_candidate_first_topic',return_value=({'_verified_candidate_pool':[],
             '_accepted_selection_metadata':{}},[],[])) as select,\
         patch.object(b,'build_evidence',return_value={}),patch.object(b,'write_artifact'),patch.object(b,'replace_product_evidence'):
        b._reselect_candidate_first('test',topic,{'reuse_previous_products':False},cache_only=False)
    assert select.call_args.kwargs['fresh_review_policy'] is expected
