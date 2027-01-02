from test_fresh_review_count_20261205 import row,dedupe
from test_coo_fresh_source_admission import evidenced
import grouping_verified_peer_pool as m

def test_verified_union_reuses_complementary_six(monkeypatch):
    monkeypatch.setattr(m,'dedupe_content_products',dedupe)
    monkeypatch.setattr('product_candidate_registry.is_ng',lambda _:False)
    rows=[evidenced(row(i,20+i)) for i in range(1,8)]
    a={'candidates':rows[:5]};b={'candidates':rows[:4]+rows[5:6]}
    out=m.verified_union(a,{},b,{})
    assert len(out['pool'])==6 and out['imported']==[rows[5]['asin']]
    assert m.verified_union(a,{},b,{'excluded_asins':[rows[5]['asin']]}) is None
    b['candidates'][-1]['sources']=[]
    assert m.verified_union(a,{},b,{}) is None

def test_no_same_name_only(monkeypatch):
    monkeypatch.setattr(m,'dedupe_content_products',dedupe)
    monkeypatch.setattr('product_candidate_registry.is_ng',lambda _:False)
    rows=[evidenced(row(i,20+i)) for i in range(1,10)]
    assert m.verified_union({'candidates':rows[:3]},{},{'candidates':rows[3:8]},{}) is None

from unittest.mock import Mock
import pytest
import growth_recovery as g
import grouping_full_restoration as f
import grouping_snapshot_recovery as r
import semantic_purchase_intent as sem
from comparison_acceptance import digest
from fresh_review_count import FreshReviewPool
from test_coo_full_grouping_restoration import setup, make
from test_coo_grouping_peer_arbitration import fixture_call

@pytest.fixture
def union_pair(setup,monkeypatch):
    make('winner',5);old,p=make('peer',5)
    rows=[evidenced(row(i,20+i)) for i in range(1,10)]
    # Keep exact four shared products; replace the fifth with a verified peer.
    p['candidates']=p['candidates'][:4]+[rows[5]]
    g.write_artifact('peer','product-search-progress.json',p)
    h=g.read_artifact('peer','product-hold.json')
    g.write_artifact('peer','product-hold.json',{**h,'pool_sha256':digest(p['candidates'])})
    assert f.restore_all()['restored']==2
    topics=[g.read_artifact(s,'topic.json') for s in ('winner','peer')]
    inv=sem.build_inventory([{'slug':'published-example','category':topics[0]['category'],
                            'product_theme':'別の商品','title':'別の商品比較','status':'published'}],topics)
    monkeypatch.setattr(sem,'snapshot',lambda:inv)
    monkeypatch.setattr(r,'provider_wait_roles',lambda _:set())
    monkeypatch.setattr(m,'dedupe_content_products',dedupe)
    real=sem.screen
    monkeypatch.setattr(sem,'screen',lambda cs,inv,**kw:([],[{'purchase_intent_receipt':{'verdict':'uncertain','incumbent_slug':{'winner':'peer','peer':'winner'}[cs[0]['slug']]}}]))
    assert r.recover_one()['status']=='not_admitted'
    assert r.recover_one()['status']=='not_admitted'
    monkeypatch.setattr(sem,'screen',lambda cs,inv,**kw:real(cs,inv,call=fixture_call(kw['arbitration']),**kw))
    return inv

def test_reciprocal_initial_admission_uses_already_verified_six(union_pair,monkeypatch):
    prior=g.load_job('peer');peer=g.read_artifact('peer','product-search-progress.json')
    winner_old=g.read_artifact('winner','product-search-progress.json')
    result=r.recover_one()
    assert result=={'status':'admitted','slug':'winner','verified':6}
    assert g.load_job('peer')==prior and g.read_artifact('peer','product-search-progress.json')==peer
    current=g.read_artifact('winner','product-search-progress.json')
    assert g.read_artifact('winner',m.PRIOR)==winner_old
    assert len(current['candidates'])==6 and current['discovery_trace']['verification_complete'] is True
    assert current['grouping_full_recovery_v1']['intent']['verdict']=='distinct'
    assert f.ready_recovery_count(g.load_job('winner'))==7
    search=Mock(side_effect=AssertionError('new search not allowed'))
    verify=Mock(side_effect=AssertionError('new verify not allowed'))
    pool=FreshReviewPool(g.read_artifact('winner','topic.json'),search=search,verify=verify,
                        verify_unrated=verify,dedupe=dedupe,prior=current['candidates'],saved=current,require_verified_source=True)
    assert len(pool.fill())==6
    search.assert_not_called();verify.assert_not_called()

def test_already_admitted_insufficient_can_reuse_peer_once(union_pair,monkeypatch):
    real=m.verified_union
    monkeypatch.setattr(m,'verified_union',lambda *a:None)
    assert r.recover_one()=={'status':'admitted','slug':'winner','verified':5}
    monkeypatch.setattr(m,'verified_union',real)
    progress=g.read_artifact('winner','product-search-progress.json')
    g.hold_fresh_grouping('winner',{'reason':'Only 5 candidates have verified product-page evidence; six required before Writer','shortage':True,'missing_verified_product_evidence':True},digest(progress['candidates']))
    # Peer/old state evidence is still exactly what #1605 proved.
    assert m.candidate_from_admitted(g.load_job('winner'),g.load_job,g.read_artifact,union_pair)
    assert r.recover_one()=={'status':'admitted','slug':'winner','verified':6}
    assert r.recover_one()['status']=='ready_work_priority'

def test_crash_before_state_recovers_exact_prepared_pool(union_pair,monkeypatch):
    exact_save=r._save_state
    monkeypatch.setattr(r,'_save_state',Mock(side_effect=OSError('fixture interrupted before state')))
    with pytest.raises(OSError):r.recover_one()
    assert g.load_job('winner')['current_stage']=='PRODUCT_HOLD'
    prepared=g.read_artifact('winner','product-search-progress.json')
    assert len(prepared['candidates'])==6
    monkeypatch.setattr(r,'_save_state',exact_save)
    assert r.recover_one()=={'status':'admitted','slug':'winner','verified':6}
