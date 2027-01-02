from unittest.mock import Mock
import pytest
import growth_recovery as g
import grouping_full_restoration as f
from comparison_acceptance import digest
from fresh_review_count import POLICY
from test_fresh_review_count_20261205 import row, TOPIC, dedupe
from test_coo_fresh_source_admission import evidenced

@pytest.fixture
def setup(tmp_path,monkeypatch):
    for name,path in {'STATE_ROOT':tmp_path,'JOBS_ROOT':tmp_path/'jobs','EVENTS_PATH':tmp_path/'events.jsonl'}.items():
        monkeypatch.setattr(g,name,path)
    monkeypatch.setattr('unified_article_review.coo_returned_slugs',lambda _:set())
    monkeypatch.setattr('semantic_purchase_intent.snapshot',lambda:[])
    monkeypatch.setattr('product_candidate_registry.is_ng',lambda _:False)
    monkeypatch.setattr(f,'dedupe_content_products',dedupe)
    return tmp_path

def make(slug,n,missing=True):
    topic={**TOPIC,'slug':slug,'candidate_first':True,'review_count_policy':POLICY}
    g.create_job(topic=topic,evidence={'products':[]},selection={},planning_provider=None,viability_probes=[])
    rows=[evidenced(row(i,10+i)) for i in range(1,10)]
    p={'fresh_in_progress':True,'complete':False,'candidates':rows[:n],'raw_candidates':rows,
       'discovery_trace':{'verification_complete':True},'excluded_asins':[]}
    g.write_artifact(slug,'product-search-progress.json',p)
    detail={'reason':'five eligible or missing evidence','shortage':True}
    if missing:detail['missing_verified_product_evidence']=True
    else:detail['excluded_asins']=[rows[0]['asin']]
    g.hold_fresh_grouping(slug,detail,digest(p['candidates']))
    g.write_artifact(slug,'planning-restart-required.json',{'previous_stage':'PRODUCT_HOLD'})
    return g.discard(slug,f.MIGRATION_REASON),p

def test_all_exact_discard_restored_to_original_hold_not_approval(setup):
    inputs={s:make(s,n) for s,n in [('zero',0),('three',3),('five',5)]}
    assert f.restore_all(dry_run=True)['eligible']==3
    assert all(g.load_job(s)==old for s,(old,_) in inputs.items())
    result=f.restore_all()
    assert result['restored']==3 and not result['skipped']
    for s,(old,p) in inputs.items():
        st=g.load_job(s)
        assert (st['status'],st['current_stage'])==('ACTIVE','PRODUCT_HOLD')
        assert st['discard_reason'] is None and st['next_retry_at'] is None
        assert st['last_failure_reason']==old['last_failure_reason']
        assert g.read_artifact(s,'product-search-progress.json')==p
        assert g.read_artifact(s,f.RESTORE)['original_state']==old
        assert f.full_candidate(st)['retained_count']==len(p['candidates'])
    assert f.restore_all()['restored']==0

def test_protected_and_malformed_rows_are_not_changed(setup):
    old,p=make('protected',5)
    g.write_artifact('protected','state.json',{**old,'review_id':'unified:old'})
    old2,p2=make('malformed',4)
    g.write_artifact('malformed','product-search-progress.json',{**p2,'candidates':[]})
    assert f.restore_all()['restored']==0
    assert g.load_job('protected')['status']=='DISCARDED' and g.load_job('malformed')['status']=='DISCARDED'

def test_full_restore_recovery_is_not_limited_to_near_complete(setup,monkeypatch):
    import grouping_snapshot_recovery as r
    old,p=make('zero',0)
    assert f.restore_all()['restored']==1
    topic=g.read_artifact('zero','topic.json')
    monkeypatch.setattr(r,'provider_wait_roles',lambda _:set())
    call=Mock(return_value=([{**topic,'purchase_intent_receipt':{'verdict':'distinct'}}],[]))
    monkeypatch.setattr('semantic_purchase_intent.screen',call)
    monkeypatch.setattr('semantic_purchase_intent.validate_receipt',lambda _:None)
    assert r.recover_one()=={'status':'admitted','slug':'zero','verified':0}
    state=g.load_job('zero')
    current=g.read_artifact('zero','product-search-progress.json')
    assert state['current_stage']=='WRITER_PENDING' and current[f.ADMISSION]['status']=='admitted'
    assert f.ready_recovery_count(state)==1
    assert g.read_artifact('zero',f.PRIOR_PROGRESS)==p
    assert current['raw_candidates']==p['raw_candidates'] and current['candidates']==[]
    assert r.recover_one()['status']=='ready_work_priority'
    call.assert_called_once()

def test_full_admission_keeps_exact_exclusions_and_verified_candidates(setup,monkeypatch):
    old,p=make('three',3,missing=False)
    assert f.restore_all()['restored']==1
    c=f.full_candidate(g.load_job('three'))
    memo={'old_state':c['state'],'hold_sha256':digest(c['hold']),'intent':{'verdict':'distinct'}}
    p2=f.prepare_full_progress(c,memo)
    bad=p['candidates'][0]['asin']
    assert bad in p2['excluded_asins']
    assert bad not in {x['asin'] for x in p2['candidates']+p2['raw_candidates']}
    assert len(p2['candidates'])==2 and p2['discovery_trace']['verification_complete'] is False
    assert g.read_artifact('three',f.PRIOR_PROGRESS)==p

def test_failed_migration_does_not_discard_any_active_incomplete_selection(setup):
    g.create_job(topic={**TOPIC,'slug':'active'},evidence={'products':[]},selection={},planning_provider=None,viability_probes=[])
    before=g.load_job('active')
    assert g.recover_legacy_failed_jobs()==[]
    assert g.load_job('active')==before

def test_scheduled_restored_zero_candidate_continues_existing_product_not_fresh_slot(monkeypatch):
    import growth_runtime as rt
    job={'slug':'restored-zero','source':'runtime','status':'ACTIVE','current_stage':'WRITER_PENDING'}
    calls=[]
    def role(name,slug='',**kw):
        calls.append(name)
        if name=='recovery':return {}
        if name=='state_queue':return {'eligible':job,'unfinished':[job],'provider_wait_roles':[],
            'grouping_recovery_due':{'slug':job['slug'],'verified_candidates':0}}
        if name=='inspect':return {'action':'coo_review'}
        raise AssertionError(name)
    monkeypatch.setattr(rt,'execute_role',role)
    monkeypatch.setattr(rt,'load_job',lambda _:job)
    out=rt.run(publish=True,scheduled=True,lane='production',report_path=None)
    assert out['grouping_recovery_priority']['verified_candidates']==0
    assert out['status']=='awaiting_coo_final_review' and not out['published']
    assert 'scheduler' not in calls and 'planning' not in calls

@pytest.mark.parametrize('verdict',['same','uncertain'])
def test_all_restore_never_automatically_approves_or_admits_uncertain(setup,monkeypatch,verdict):
    import grouping_snapshot_recovery as r
    old,p=make('zero',0)
    assert f.restore_all()['restored']==1
    state=g.load_job('zero')
    monkeypatch.setattr(r,'provider_wait_roles',lambda _:set())
    monkeypatch.setattr('semantic_purchase_intent.screen',lambda *a:([],[{'purchase_intent_receipt':{'verdict':verdict}}]))
    assert r.recover_one()['status']=='not_admitted'
    assert g.load_job('zero')==state and state['current_stage']=='PRODUCT_HOLD'
    assert g.read_artifact('zero','product-search-progress.json')[f.ADMISSION]['status']=='not_admitted'
    assert r.recover_one()['status']=='no_candidate'

def test_crash_after_prepared_full_progress_is_resumable(setup,monkeypatch):
    import grouping_snapshot_recovery as r
    old,p=make('three',3)
    assert f.restore_all()['restored']==1
    state=g.load_job('three');c=f.full_candidate(state)
    receipt={'old_state':state,'hold_sha256':digest(c['hold']),'intent':{'verdict':'distinct'}}
    g.write_artifact('three','product-search-progress.json',f.prepare_full_progress(c,receipt))
    assert f.full_candidate(state)['retained_count']==3
    monkeypatch.setattr(r,'provider_wait_roles',lambda _:set())
    topic=g.read_artifact('three','topic.json')
    monkeypatch.setattr('semantic_purchase_intent.screen',lambda *a:([{**topic,'purchase_intent_receipt':{'verdict':'distinct'}}],[]))
    monkeypatch.setattr('semantic_purchase_intent.validate_receipt',lambda _:None)
    assert r.recover_one()=={'status':'admitted','slug':'three','verified':3}
    assert g.load_job('three')['current_stage']=='WRITER_PENDING'
    assert g.read_artifact('three',f.PRIOR_PROGRESS)==p
