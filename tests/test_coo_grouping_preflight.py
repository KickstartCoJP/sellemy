from unittest.mock import patch
import pytest
import planning_runtime as planner
import growth_recovery as growth
from candidate_first import GroupingBlocked, materialize
from fresh_review_count import FreshReviewPool

topic={'slug':'test-hand-soaps','product_theme':'ハンドソープ','category':'dailygoods'}
wanted=[f'Q{i:09}' for i in range(3,9)]
names=['業務用 泡 詰め替え 2L','業務用 泡 詰め替え 4L',
       '本体ユーカリ','無香料 泡ハンドソープ 本体','泡ハンドソープ ポンプ',
       '泡 ハンドソープ 本体','アロマのジェル 本体','金木犀の香り 本体']
pool=[{'asin':f'Q{i:09}','amazon_title':name,'image_url':f'https://example.test/{i}.png',
       'review_count':1000-(i if i!=7 else 5.5),'rating':4.5}
      for i,name in enumerate(names+['別の既取得品 '+str(i) for i in range(9,31)],1)]
pool=[dict(p, review_count=int(p['review_count']*10)) for p in pool]
def entry(asin,quote): return dict(asin=asin,source_url='https://www.amazon.co.jp/dp/'+asin,quote=quote)
def group(id,label,products): return dict(id=id,label=label,products=products)
good=dict(eligible_asins=wanted[::-1],mode='features',reason='',groups=[
 group('foam','泡で出る製品',[entry(wanted[2],'泡ハンドソープ'),entry(wanted[3],'泡 ハンドソープ')]),
 group('scent','香りのある製品',[entry(wanted[4],'アロマ'),entry(wanted[5],'金木犀の香り')])])
def run(response):
    with patch.object(planner,'route',return_value=(response,{'provider':'isolated fixture'})) as route:
        value=materialize(topic,pool)
    assert route.call_count==1
    return value
def test_saved_30_pool_then_popular_pair():
    t,s,z=run({'candidates':[good]})
    assert [p['asin'] for p in s] == wanted
    assert [len(g['products']) for g in z['axes']]==[2,2,2]
    assert z['candidate_count']==30
@pytest.mark.parametrize('mode',['standard','unavailable'])
def test_six_minimum_even_in_fallback(mode):
    with pytest.raises(GroupingBlocked) as e:
        run({'candidates':[dict(good,mode=mode,groups=[],eligible_asins=wanted[:5],reason='刊行可能な本体が5点')]})
    assert e.value.shortage and len(e.value.rejected_asins)==25
def test_empty_is_not_provider_error():
    with pytest.raises(GroupingBlocked,match='no six-product'):
        run({'candidates':[]})
    with patch.object(growth,'defer_provider') as defer:
        assert growth.handle_role_failure('product',topic['slug'],GroupingBlocked('no arrangement')) is None
        defer.assert_not_called()
def test_unknown_asin_never_enters_plan():
    with pytest.raises(GroupingBlocked, match='do not match'):
        run({'candidates':[dict(good,eligible_asins=wanted+['UNKNOWN001'])]})
def test_standard_uses_eligible_rank_not_model_order():
    _,s,z=run({'candidates':[dict(good,mode='standard',groups=[])]})
    assert [p["asin"] for p in s]==[wanted[i] for i in (0,1,2,4,3,5)]
    assert z['grouping_mode']=='standard'
def test_price_mode_same_quality_rules():
    invalid=dict(good,mode='price',groups=[
        group('price_lower','低い側',[entry(wanted[2],''),entry(wanted[3],'')]),
        group('price_higher','高い側',[entry(wanted[4],''),entry(wanted[5],'')])])
    # a pair overlap is rejected in either grouped mode, not silently accepted
    invalid['groups'][1]['products'][0]=entry(wanted[2],'')
    with pytest.raises(ValueError,match='duplicate'):
        run({'candidates':[invalid]})
def test_one_shortage_supplement_no_same_retry():
    jobs={}
    def lookup(t,cache_only):
        jobs.setdefault('calls',[]).append((t['query'],t['_exclude_asins']))
        return []
    f=FreshReviewPool(topic,search=lookup,verify=lambda r,cache_only:r,
                      verify_unrated=lambda r:None,dedupe=lambda rs:(rs,[]),
                      prior=pool[:5],saved={'done_queries':['ハンドソープ'],'discovery_trace':{'attempts':[],'review_count_tiers':[]}})
    assert len(f.supplement_shortage())==5
    assert len(f.supplement_shortage())==5
    assert len(jobs['calls'])==1 and len(jobs['calls'][0][1])==5
def test_hold_does_not_modify_review_or_live_article():
    for bad in [dict(review_id='unified:old'),dict(published_commit='deadbeef'),dict(current_stage='COO_REVIEW_PENDING')]:
        s=dict(source='runtime',status='ACTIVE',current_stage='WRITER_PENDING',**{})|bad
        with patch.object(growth,'load_job',return_value=s),patch.object(growth,'write_artifact') as write:
            with pytest.raises(ValueError):growth.hold_fresh_grouping('x',{'reason':'no plan'},'abc')
            write.assert_not_called()
