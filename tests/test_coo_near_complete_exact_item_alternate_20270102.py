from unittest.mock import Mock
from datetime import datetime, timezone, timedelta
import pytest
from fresh_review_count import FreshReviewPool
from product_sources import SourceTemporarilyUnavailable
import growth_role_business as b
from test_candidate_first_20261201 import product, TOPIC, dedupe

def row(i,count=500):
    p=product(i)
    return {**p,'review_count':count-i,'rating':4.4,'sources':[{'source_type':'marketplace_item','verified':True,'url':'https://www.amazon.co.jp/dp/'+p['asin'],'excerpt':'Verified exact model '+str(i)}]}

def fixture(n, *, verify=None, marker=None, complete_queries=True):
    prior=[row(i) for i in range(1,n+1)]
    failed=row(n+1)
    choices=[row(i) for i in range(n+2,n+6)]
    trace={'verification_complete':False,'examined_asins':[p['asin'] for p in prior]}
    if marker:trace['near_complete_item_alternate_v1']=marker
    saved={'raw_candidates':[failed,*choices],'done_queries':list(dict.fromkeys([TOPIC['product_theme'].strip(),*TOPIC.get('discovery_queries',[])]))[:3] if complete_queries else [],'discovery_trace':trace}
    find=Mock();verify=verify or Mock(side_effect=lambda p,**_:p)
    pool=FreshReviewPool(TOPIC,search=find,verify=verify,verify_unrated=Mock(),dedupe=dedupe,prior=prior,saved=saved,require_verified_source=True,checkpoint=Mock())
    return pool,failed,choices,find,verify

@pytest.mark.parametrize('n',[4,5])
def test_exact_source_pending_is_not_rejected_and_only_needed_peers_verified(n):
    p,failed,choices,find,verify=fixture(n)
    assert len(p.complete_from_saved_peers(failed['asin']))==6
    assert [c.args[0]['asin'] for c in verify.call_args_list]==[c['asin'] for c in choices[:6-n]]
    assert failed['asin'] in p.raw and failed['asin'] not in p.examined|p.excluded
    assert p.trace['near_complete_item_alternate_v1']['status']=='six_verified'
    assert p.trace['verification_complete'] is True
    find.assert_not_called()
    assert p.complete_from_saved_peers(failed['asin']) is None

def test_next_source_failure_propagates_once_no_new_search():
    verify=Mock(side_effect=SourceTemporarilyUnavailable('alternate source unavailable',asin='B000000007'))
    p,failed,choices,find,_=fixture(4,verify=verify)
    with pytest.raises(SourceTemporarilyUnavailable):p.complete_from_saved_peers(failed['asin'])
    verify.assert_called_once();find.assert_not_called()
    assert len(p.pool)==4 and not p.excluded and failed['asin'] not in p.examined
    assert p.trace['near_complete_item_alternate_v1']['status']=='source_failed'
    assert p.complete_from_saved_peers(failed['asin']) is None

def test_ineligible_peer_is_not_a_source_shortage_or_new_search():
    p,failed,choices,find,verify=fixture(5,verify=Mock(return_value=None))
    with pytest.raises(SourceTemporarilyUnavailable,match='previous exact item source still pending'):
        p.complete_from_saved_peers(failed['asin'])
    verify.assert_called_once();find.assert_not_called()
    assert len(p.pool)==5 and failed['asin'] not in p.excluded
    assert p.trace['verification_complete'] is False

@pytest.mark.parametrize('n,queries,marker',[(3,True,None),(5,False,None),(5,True,{'status':'source_failed'})])
def test_not_applied_outside_eligible_saved_pool(n,queries,marker):
    p,failed,_,find,verify=fixture(n,complete_queries=queries,marker=marker)
    assert p.complete_from_saved_peers(failed['asin']) is None
    verify.assert_not_called();find.assert_not_called()

def state():
    asin='B000000001'
    return {'source':'runtime','status':'ACTIVE','current_stage':'WRITER_PENDING','provider_retry':{'role':'product','scope':'item','asin':asin},'last_failure_code':'PROVIDER_TEMPORARILY_UNAVAILABLE','last_failure_reason':'SourceTemporarilyUnavailable: mandatory Amazon review-status source unavailable for '+asin,'runtime_retries':{'product':3},'next_retry_at':(datetime.now(timezone.utc)-timedelta(minutes=1)).isoformat()}
def test_due_exact_only():
    progress={'fresh_in_progress':True,'complete':False,'discovery_trace':{'verification_complete':False}}
    s=state();assert b._near_complete_exact_item_retry(s,progress)==s['provider_retry']['asin']
    for overrides in [{'review_id':'existing'},{'published_commit':'x'},{'source':'legacy_repair'},{'provider_retry':{'role':'product','scope':'shared'}},{'last_failure_reason':'manual verification required'},{'runtime_retries':{'product':2}},{'next_retry_at':(datetime.now(timezone.utc)+timedelta(minutes=1)).isoformat()}]:
        assert b._near_complete_exact_item_retry({**s,**overrides},progress) is None
    assert b._near_complete_exact_item_retry(s,{**progress,'complete':True}) is None
