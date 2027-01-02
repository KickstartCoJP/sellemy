from unittest.mock import Mock
import pytest
import growth_recovery as g
from fresh_review_count import FreshReviewPool
from test_fresh_review_count_20261205 import row, TOPIC, dedupe, official
from test_coo_fresh_source_admission import evidenced
from product_sources import SourceTemporarilyUnavailable

def test_current_grouping_hold_survives_legacy_migration(tmp_path,monkeypatch):
    for name,path in {'STATE_ROOT':tmp_path,'JOBS_ROOT':tmp_path/'jobs','EVENTS_PATH':tmp_path/'events.jsonl'}.items():
        monkeypatch.setattr(g,name,path)
    g.create_job(topic={**TOPIC,'candidate_first':True},evidence={'products':[]},selection={},planning_provider=None,viability_probes=[])
    slug=TOPIC['slug']
    state=g.hold_fresh_grouping(slug,{'reason':'five eligible products','shortage':True},'a'*64)
    assert g.recover_legacy_failed_jobs()==[]
    assert g.load_job(slug)==state
    assert not g.read_artifact(slug,'planning-restart-required.json',{})
    assert g.read_artifact(slug,'product-hold.json')['pool_sha256']=='a'*64

def fixture():
    rows=[evidenced(row(i,20+i)) for i in range(1,10)]
    pool=rows[:6]
    search=Mock(side_effect=AssertionError('additional search forbidden'))
    verify=Mock(side_effect=lambda p,**kw:p)
    saved={'raw_candidates':rows,'done_queries':list(dict.fromkeys([TOPIC['product_theme'],*TOPIC.get('discovery_queries',[])]))[:3],
           'discovery_trace':{'examined_asins':[p['asin'] for p in pool]}}
    return FreshReviewPool(TOPIC,search=search,verify=verify,verify_unrated=official,dedupe=dedupe,prior=pool,saved=saved,require_verified_source=True),rows,search,verify

def test_one_saved_peer_replaces_final_rejection_without_new_search():
    p,rows,search,verify=fixture()
    bad=rows[0]['asin']
    result=p.final_grouping_saved_peers({bad})
    assert len(result)==6 and bad not in [x['asin'] for x in result]
    assert verify.call_count==1
    search.assert_not_called()
    assert p.trace['grouping_saved_peer_final_pass_v1']['status']=='six_verified'
    assert p.final_grouping_saved_peers({rows[1]['asin']}) is None
    assert verify.call_count==1

def test_saved_peer_no_match_or_source_failure_not_accepted():
    p,rows,search,verify=fixture()
    p.examined.update(r['asin'] for r in rows[6:])
    assert p.final_grouping_saved_peers({rows[0]['asin']}) is None
    verify.assert_not_called()
    p,rows,search,verify=fixture()
    verify.side_effect=SourceTemporarilyUnavailable('exact source unavailable',asin=rows[8]['asin'])
    with pytest.raises(SourceTemporarilyUnavailable):
        p.final_grouping_saved_peers({rows[0]['asin']})
    assert len(p.pool)==5
    assert p.trace['verification_complete'] is False
    search.assert_not_called()

def test_business_fourth_grouping_only_with_exact_saved_peer(monkeypatch):
    import growth_role_business as b
    import candidate_first as cf
    from comparison_acceptance import digest
    from quality_fixtures import independent
    from test_candidate_first_20261201 import planned_materialize
    records={'product-search-progress.json':{'fresh_in_progress':True}}
    raw=[evidenced(row(i,20+i)) for i in range(1,11)]
    def read(s,n,d=None): return records.get(n,d)
    def write(s,n,v): records[n]=v
    monkeypatch.setattr(b,'read_artifact',read)
    monkeypatch.setattr(b,'write_artifact',write)
    monkeypatch.setattr(b,'discover_products',Mock(return_value=raw))
    monkeypatch.setattr(b,'_verified_product',lambda p,**kw:p)
    monkeypatch.setattr(b,'dedupe_content_products',dedupe)
    monkeypatch.setattr(g,'defer_if_provider_waiting',lambda *a,**kw:False)
    monkeypatch.setattr('safety_recall.unsafe_products',lambda *a,**kw:([],[]))
    monkeypatch.setattr(b,'independent_review',independent)
    rounds=[]
    def materialize(t,pool):
        rounds.append(list(pool))
        if len(rounds)<4:
            raise cf.GroupingBlocked('five eligible',shortage=True,rejected_asins={pool[0]['asin']})
        return planned_materialize(pool,{'mode':'standard','groups':[]})
    monkeypatch.setattr(cf,'materialize',materialize)
    final,six,probes=b._select_candidate_first_topic(TOPIC,{},cache_only=False,fresh_review_policy=True)
    assert len(rounds)==4 and len(six)==6
    assert not ({r[0]['asin'] for r in rounds[:3]} & {p['asin'] for p in six})
    assert b.discover_products.call_count==len(list(dict.fromkeys([TOPIC['product_theme'],*TOPIC.get('discovery_queries',[])]))[:3])
    assert records['product-search-progress.json']['discovery_trace']['grouping_saved_peer_final_pass_v1']['status']=='six_verified'

@pytest.fixture
def historical(tmp_path,monkeypatch):
    from comparison_acceptance import digest
    from fresh_review_count import POLICY
    import grouping_snapshot_recovery as r
    for name,path in {'STATE_ROOT':tmp_path,'JOBS_ROOT':tmp_path/'jobs','EVENTS_PATH':tmp_path/'events.jsonl'}.items():
        monkeypatch.setattr(g,name,path)
    rows=[evidenced(row(i,20+i)) for i in range(1,10)]
    topic={**TOPIC,'candidate_first':True,'review_count_policy':POLICY}
    slug=topic['slug']
    g.create_job(topic=topic,evidence={'products':[]},selection={},planning_provider=None,viability_probes=[])
    selected=rows[:6]; rejected=selected[0]['asin']
    progress={'fresh_in_progress':True,'complete':False,'reuse_previous_products':False,
              'candidates':selected,'raw_candidates':rows,'excluded_asins':[],
              'done_queries':list(dict.fromkeys([topic['product_theme'],*topic.get('discovery_queries',[])]))[:3],
              'discovery_trace':{'verification_complete':True,'examined_asins':[p['asin'] for p in selected]}}
    g.write_artifact(slug,'product-search-progress.json',progress)
    g.hold_fresh_grouping(slug,{'reason':'five eligible products','shortage':True,'excluded_asins':[rejected]},digest(selected))
    old=g.discard(slug,r.MIGRATION_REASON)
    monkeypatch.setattr('product_candidate_registry.is_ng',lambda _:False)
    monkeypatch.setattr('unified_article_review.coo_returned_slugs',lambda _:set())
    monkeypatch.setattr(r,'provider_wait_roles',lambda _:set())
    monkeypatch.setattr(r,'dedupe_content_products',dedupe)
    monkeypatch.setattr('semantic_purchase_intent.snapshot',lambda:[])
    monkeypatch.setattr('semantic_purchase_intent.validate_receipt',lambda row:None)
    return r,slug,topic,progress,old

def test_exact_historical_recovery_only_after_current_distinct_and_once(historical,monkeypatch):
    r,slug,topic,progress,old=historical
    call=Mock(return_value=([{**topic,'purchase_intent_receipt':{'verdict':'distinct'}}],[]))
    monkeypatch.setattr('semantic_purchase_intent.screen',call)
    assert r._candidate(old)['retained_count']==5
    assert r.recover_one()=={'status':'admitted','slug':slug,'verified':5}
    state=g.load_job(slug)
    assert state['status']=='ACTIVE' and state['current_stage']=='WRITER_PENDING'
    assert state.get('review_id') is None and state.get('published_commit') is None
    marker=g.read_artifact(slug,'product-search-progress.json')[r.MARKER]
    assert marker['old_state']==old and marker['status']=='admitted'
    assert g.read_artifact(slug,'product-hold.json')['excluded_asins']==marker['excluded_asins']
    assert r.recover_one()['status']=='ready_work_priority'
    call.assert_called_once()
    assert r._candidate(state) is None

@pytest.mark.parametrize('verdict',['same','uncertain'])
def test_historical_non_distinct_does_not_reopen(historical,monkeypatch,verdict):
    r,slug,topic,progress,old=historical
    call=Mock(return_value=([],[{'purchase_intent_receipt':{'verdict':verdict}}]))
    monkeypatch.setattr('semantic_purchase_intent.screen',call)
    assert r.recover_one()['status']=='not_admitted'
    assert g.load_job(slug)==old
    assert g.read_artifact(slug,'product-search-progress.json')[r.MARKER]['status']=='not_admitted'
    assert r.recover_one()['status']=='no_candidate'
    call.assert_called_once()

def test_historical_receipt_cas_and_wrong_scope_fail_closed(historical,monkeypatch):
    r,slug,topic,progress,old=historical
    assert r._candidate({**old,'review_id':'other'}) is None
    assert r._candidate({**old,'published_commit':'old'}) is None
    assert r._candidate({**old,'discard_reason':'other'}) is None
    g.write_artifact(slug,'product-search-progress.json',{**progress,'candidates':progress['candidates'][:-1]})
    assert r._candidate(old) is None
    assert g.load_job(slug)==old

def test_historical_admission_crash_marker_revalidates_exact_old_state(historical,monkeypatch):
    from comparison_acceptance import digest
    r,slug,topic,progress,old=historical
    hold=g.read_artifact(slug,'product-hold.json')
    g.write_artifact(slug,'product-search-progress.json',{**progress,r.MARKER:{
        'old_state':old,'snapshot_sha256':digest(progress),'hold_sha256':digest(hold),
        'status':'admitted','excluded_asins':hold['excluded_asins']}})
    monkeypatch.setattr('semantic_purchase_intent.screen',lambda *a:([{**topic,'purchase_intent_receipt':{'verdict':'distinct'}}],[]))
    assert r.recover_one()['status']=='admitted'
    assert g.load_job(slug)['current_stage']=='WRITER_PENDING'

def test_final_peer_source_retry_resumes_exact_choice_without_search(monkeypatch):
    from copy import deepcopy
    p,rows,search,verify=fixture()
    snapshots=[]
    p.checkpoint=lambda pool,raw,done,excluded,trace:snapshots.append(deepcopy((pool,raw,done,excluded,trace)))
    verify.side_effect=SourceTemporarilyUnavailable('source blocked',asin=rows[8]['asin'])
    bad=rows[0]['asin']
    with pytest.raises(SourceTemporarilyUnavailable):
        p.final_grouping_saved_peers({bad})
    prior,raw,done,ex,trace=snapshots[-1]
    choice=trace['grouping_saved_peer_final_pass_v1']['chosen_asins'][0]
    verify2=Mock(side_effect=lambda item,**kw:item)
    p2=FreshReviewPool(TOPIC,search=search,verify=verify2,verify_unrated=official,dedupe=dedupe,
        prior=prior,exclude=ex,saved={'raw_candidates':list(raw.values()),'done_queries':list(done),'discovery_trace':trace},require_verified_source=True)
    assert len(p2.final_grouping_saved_peers({bad}))==6
    assert verify2.call_count==1 and verify2.call_args.args[0]['asin']==choice
    search.assert_not_called()

def test_historical_bounded_product_route_reuses_exact_pool(historical,monkeypatch):
    import growth_role_business as b
    import candidate_first as cf
    from quality_fixtures import independent
    from test_candidate_first_20261201 import planned_materialize
    r,slug,topic,progress,old=historical
    monkeypatch.setattr('semantic_purchase_intent.screen',lambda *a:([{**topic,'purchase_intent_receipt':{'verdict':'distinct'}}],[]))
    assert r.recover_one()['status']=='admitted'
    search=Mock(side_effect=AssertionError('new search forbidden'))
    verify=Mock(side_effect=lambda p,**kw:p)
    monkeypatch.setattr(b,'discover_products',search)
    monkeypatch.setattr(b,'_verified_product',verify)
    monkeypatch.setattr(b,'dedupe_content_products',dedupe)
    monkeypatch.setattr(g,'defer_if_provider_waiting',lambda *a,**kw:False)
    monkeypatch.setattr('safety_recall.unsafe_products',lambda *a,**kw:([],[]))
    monkeypatch.setattr(b,'independent_review',independent)
    materialize=Mock(side_effect=lambda t,pool:planned_materialize(sorted(pool,key=cf._rank),{'mode':'standard','groups':[]}))
    monkeypatch.setattr(cf,'materialize',materialize)
    final,six,probes=b._select_candidate_first_topic(g.read_artifact(slug,'topic.json'),{},
        cache_only=False,prior=progress['candidates'],fresh_review_policy=True)
    assert len(six)==6 and progress['candidates'][0]['asin'] not in {p['asin'] for p in six}
    assert verify.call_count==1 and materialize.call_count==1
    search.assert_not_called()

def test_intent_provider_failure_does_not_change_job_and_cools_down(historical,monkeypatch):
    from semantic_purchase_intent import IntentScreenError
    r,slug,topic,progress,old=historical
    call=Mock(side_effect=IntentScreenError('local provider unavailable'))
    monkeypatch.setattr('semantic_purchase_intent.screen',call)
    assert r.recover_one()['status']=='intent_unavailable'
    assert g.load_job(slug)==old and r.recover_one()['status']=='no_candidate'
    call.assert_called_once()
