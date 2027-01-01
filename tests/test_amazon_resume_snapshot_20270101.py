from pathlib import Path
from unittest.mock import Mock
from copy import deepcopy
import sys
import pytest
sys.path[:0] = [str(Path(__file__).resolve().parents[1]/'pipeline'),str(Path(__file__).resolve().parent)]
from fresh_review_count import FreshReviewPool
from product_sources import SourceTemporarilyUnavailable
from test_candidate_first_20261201 import product, dedupe, TOPIC

def item(i):
    return {**product(i,attrs='verified model'), 'review_count':200+i, 'rating':4.5}
def raw(i):
    return {**item(i),'sources':[]}
def make(prior, saved, *, excluded=(), recover=(), verify, checkpoint=None):
    return FreshReviewPool(TOPIC, search=Mock(side_effect=AssertionError('unexpected search')),
                           verify=verify, verify_unrated=Mock(), dedupe=dedupe,
                           prior=prior, exclude=excluded, saved=saved, checkpoint=checkpoint,
                           require_verified_source=True, recover_unverified_asins=recover)
def test_resume_calls_verification_for_old_examined_unverified_only():
    prior=[item(i) for i in range(1,6)]
    missing, rejected, restricted, ng, dup = [raw(i) for i in range(6,11)]
    all_raw=[*prior,missing,rejected,restricted,ng,dup]
    ids={p['asin'] for p in all_raw}
    saved={'raw_candidates':all_raw,'done_queries':[TOPIC['product_theme'],*TOPIC.get('discovery_queries',[])][:3],
           'discovery_trace':{'examined_asins':sorted(ids),'attempts':[], 'review_count_tiers':[],
                             'verification_complete':False,
                             'restricted_items':{restricted['asin']:{'reason':'medical_professional_restriction'}}}}
    excluded={rejected['asin'],ng['asin'],dup['asin']}
    snapshots=[]
    def save(pool,raw,done,excluded,trace):
        snapshots.append({'raw_candidates':list(raw.values()),'done_queries':sorted(done),'excluded_asins':sorted(excluded),'discovery_trace':deepcopy(trace)})
    verify=Mock(side_effect=lambda p,**_:item(6))
    p=make(prior,deepcopy(saved),excluded=excluded,recover=ids-{ng['asin']},verify=verify,checkpoint=save)
    assert len(p.fill())==6
    verify.assert_called_once_with(missing,cache_only=False)
    assert p.trace['source_failure_recheck_v1']['reopened_asins']==[missing['asin']]
    assert {x['asin'] for x in prior}<={x['asin'] for x in p.pool}
    assert {restricted['asin'],rejected['asin'],ng['asin'],dup['asin']}<=p.examined
    assert snapshots[0]['discovery_trace']['source_failure_recheck_v1']['reopened_asins']==[missing['asin']]
    verify=Mock(side_effect=AssertionError('already recovered'))
    resumed=make(p.pool,snapshots[-1],excluded=excluded,recover=ids,verify=verify)
    assert len(resumed.fill())==6
    verify.assert_not_called()

def test_provider_interrupt_keeps_reopened_candidate_pending_not_rejected():
    p1=item(1);candidate=raw(2);aid=candidate['asin']
    saved={'raw_candidates':[candidate],'done_queries':[TOPIC['product_theme'],*TOPIC.get('discovery_queries',[])][:3],
           'discovery_trace':{'examined_asins':[aid],'attempts':[],'review_count_tiers':[],'verification_complete':False}}
    snapshots=[]
    def save(pool,raw,done,ex,trace):
        snapshots.append({'raw_candidates':list(raw.values()),'done_queries':sorted(done),'discovery_trace':deepcopy(trace)})
    verify=Mock(side_effect=SourceTemporarilyUnavailable('manual verification required'))
    a=make([p1],deepcopy(saved),recover=[aid],verify=verify,checkpoint=save)
    with pytest.raises(SourceTemporarilyUnavailable):a.fill()
    assert aid not in a.examined and aid not in a.excluded
    b=make([p1],snapshots[-1],recover=[aid],verify=verify)
    assert aid not in b.examined
    assert b.trace['source_failure_recheck_v1']['reopened_asins']==[aid]
