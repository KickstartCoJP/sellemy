import os
import sys
from pathlib import Path
from unittest.mock import patch
import pytest
import growth_recovery as gr
from quality_fixtures import accepted_fixture
import unified_article_review as review

OS=Path(os.environ.get('SELLEMY_AI_OS_ROOT','/Users/kickstart/ai-management-os'))
sys.path.insert(0,str(OS))
from ai_management_os.local import unified_ceo_review as db, ceo_review_decision as dispatch
@pytest.mark.parametrize('actor,edit',[('ceo',False),('coo',False),('ceo',True),('coo',True)])
def test_one_record_for_exact_approval_and_native_application(tmp_path,actor,edit):
    p,e,a=accepted_fixture();slug=p['slug'];root=tmp_path/'registry';jobs=tmp_path/'jobs';folder=jobs/slug;folder.mkdir(parents=True)
    rid='unified:BU002-test'
    with patch.object(gr,'JOBS_ROOT',jobs),patch.object(gr,'EVENTS_PATH',tmp_path/'events.jsonl'),patch.object(review,'_registry',return_value=(db,root)):
        gr.write_artifact(slug,'payload.json',p);gr.write_artifact(slug,'evidence.json',e);gr.write_artifact(slug,'acceptance.json',a);gr.write_artifact(slug,'state.json',{'slug':slug,'status':'ACTIVE','current_stage':'CEO_REVIEW_PENDING','review_id':rid})
        review.submit_article(slug,p,e,rid)
        assert len(db.items(root))==1
        with pytest.raises(ValueError):review.require_article_approval(slug,payload=p,evidence=e)
        body={'editedSellemy':{'h1':'new exact article title'}} if edit else {}
        result=dispatch.complete(root,rid,'承認','approved',body,reviewer_role=actor,reviewer_identity=actor+"-test")
        assert db.status(root,rid)['reviewer_role']==actor
        assert db.items(root)==[] and result['native_result']['next']=='EYECATCH_PENDING'
        new=gr.read_artifact(slug,'payload.json')
        assert new['h1']==('new exact article title' if edit else p['h1'])
        assert review.require_article_approval(slug,payload=new,evidence=e)['reviewer_role']==actor
        assert not (folder/'chat-publish-approval.json').exists()
        assert gr.read_artifact(slug,'acceptance.json')==a
        assert dispatch.complete(root,rid,'承認','approved',{},reviewer_role=actor,reviewer_identity=actor+"-test")['native_result']['already_applied']
        with pytest.raises(ValueError):dispatch.complete(root,rid,'否認','',{},reviewer_role=actor,reviewer_identity=actor+"-test")
        with pytest.raises(ValueError):review.require_article_approval(slug,payload={**new,'h1':'changed'},evidence=e)


def test_coo_cannot_approve_development(tmp_path):
    db.submit(tmp_path,submission_id='dev',scope='BU-002',producer_kind='development')
    with pytest.raises(PermissionError):dispatch.complete(tmp_path,'unified:dev','承認','',{},reviewer_role='coo',reviewer_identity='coo-test')
    assert db.status(tmp_path,'unified:dev')['decision'] is None

@pytest.mark.parametrize('decision,target',[('差戻し','QA_FAILED'),('否認','STATE_HOLD')])
def test_rejected_or_rework_review_cannot_publish(tmp_path,decision,target):
    p,e,_=accepted_fixture();slug=p['slug'];rid='unified:BU002-test';root=tmp_path/'registry';jobs=tmp_path/'jobs'
    with patch.object(gr,'JOBS_ROOT',jobs),patch.object(gr,'EVENTS_PATH',tmp_path/'events.jsonl'),patch.object(review,'_registry',return_value=(db,root)):
        gr.write_artifact(slug,'payload.json',p);gr.write_artifact(slug,'evidence.json',e);gr.write_artifact(slug,'state.json',{'slug':slug,'status':'ACTIVE','current_stage':'CEO_REVIEW_PENDING','review_id':rid})
        review.submit_article(slug,p,e,rid)
        dispatch.complete(root,rid,decision,'reason',{},reviewer_role='coo',reviewer_identity='coo-test')
        assert gr.load_job(slug)['current_stage']==target
        with pytest.raises(ValueError):review.require_article_approval(slug,payload=p,evidence=e)

def test_projection_restarts_after_common_db_commit(tmp_path):
    p,e,_=accepted_fixture();slug=p['slug'];rid='unified:BU002-test';root=tmp_path/'registry';jobs=tmp_path/'jobs'
    with patch.object(gr,'JOBS_ROOT',jobs),patch.object(gr,'EVENTS_PATH',tmp_path/'events.jsonl'),patch.object(review,'_registry',return_value=(db,root)):
        gr.write_artifact(slug,'payload.json',p);gr.write_artifact(slug,'evidence.json',e);gr.write_artifact(slug,'state.json',{'slug':slug,'category':p['category'],'schema_version':1,'status':'ACTIVE','current_stage':'CEO_REVIEW_PENDING','review_id':rid,'created_at':gr._iso(),'updated_at':gr._iso(),'next_retry_at':None})
        review.submit_article(slug,p,e,rid)
        with patch.object(review,'apply_result',side_effect=RuntimeError('simulated interruption')):
            with pytest.raises(RuntimeError):dispatch.complete(root,rid,'承認','approved',{'editedSellemy':{'h1':'approved edit'}},reviewer_role='coo',reviewer_identity='coo-test')
        assert db.status(root,rid)['decision']=='承認'
        assert gr.load_job(slug)['current_stage']=='CEO_REVIEW_PENDING'
        assert review.reconcile_pending()['applied'][0]['next']=='EYECATCH_PENDING'
        assert gr.read_artifact(slug,'payload.json')['h1']=='approved edit'
        assert review.reconcile_pending()['applied']==[]

def test_unregistered_pending_submission_is_reconciled(tmp_path):
    p,e,_=accepted_fixture();slug=p['slug'];rid='unified:BU002-retry';root=tmp_path/'registry';jobs=tmp_path/'jobs'
    with patch.object(gr,'JOBS_ROOT',jobs),patch.object(gr,'EVENTS_PATH',tmp_path/'events.jsonl'),patch.object(review,'_registry',return_value=(db,root)):
        gr.write_artifact(slug,'payload.json',p);gr.write_artifact(slug,'evidence.json',e);gr.write_artifact(slug,'state.json',{'slug':slug,'category':p['category'],'schema_version':1,'status':'ACTIVE','current_stage':'CEO_REVIEW_PENDING','review_id':rid,'created_at':gr._iso(),'updated_at':gr._iso(),'next_retry_at':None})
        assert review.reconcile_pending()['errors']==[]
        assert db.status(root,rid)['decision'] is None
        assert review.reconcile_pending()['errors']==[]
        assert len(db.items(root))==1

@pytest.mark.parametrize('bad',[{'category':'gadget'},{'products':[{'ref':'other'}]*6},{'h1':42}])
def test_edits_cannot_change_product_identity_or_structure(bad):
    p,e,_=accepted_fixture()
    with pytest.raises(ValueError):review.prepare_edit(p,bad)

def test_real_designer_and_materialization_intake_uses_approved_shared_bytes(tmp_path):
    import role_execution_publish as graph
    p,e,a=accepted_fixture();slug=p['slug'];rid='unified:BU002-publish-intake'
    root=tmp_path/'registry'; jobs=tmp_path/'jobs'; folder=jobs/slug;folder.mkdir(parents=True)
    repo=tmp_path/'materialized'
    with patch.object(gr,'JOBS_ROOT',jobs),patch.object(gr,'EVENTS_PATH',tmp_path/'events.jsonl'),patch.object(review,'_registry',return_value=(db,root)):
        gr.write_artifact(slug,'payload.json',p);gr.write_artifact(slug,'evidence.json',e);gr.write_artifact(slug,'acceptance.json',a)
        gr.write_artifact(slug,'topic.json',{'slug':slug})
        gr.write_artifact(slug,'state.json',{'slug':slug,'category':p['category'],'status':'ACTIVE','current_stage':'CEO_REVIEW_PENDING','review_id':rid})
        review.submit_article(slug,p,e,rid)
        with pytest.raises(ValueError): graph._preflight(slug)
        dispatch.complete(root,rid,'承認','approved',{'editedSellemy':{'h1':'approved edit'}},reviewer_role='coo',reviewer_identity='coo-test')
        assert graph._preflight(slug)[2]['h1']=='approved edit'
        new=gr.read_artifact(slug,'payload.json')
        assert review.publication_review(slug,payload=new,evidence=e)['reviewer_role']=='coo'
        assert not (folder/'chat-publish-approval.json').exists()
        gr.set_stage(slug,'PUBLISH_PENDING')
        with pytest.raises(RuntimeError,match='eyecatch'): gr.materialize_for_publish(slug,repo)
        from PIL import Image
        Image.new('RGB',(4,4)).save(folder/'eyecatch.png')
        gr.materialize_for_publish(slug,repo)
        import json
        assert json.loads((repo/'data'/'payloads'/f'{slug}.json').read_text())==new
        assert not (repo/'img'/slug/f'{slug}.png').exists()
        with Image.open(repo/'img'/slug/f'{slug}.webp') as public:
            assert (public.format, public.size)==('WEBP',(4,4))
        gr.write_artifact(slug,'payload.json',{**new,'h1':'post-approval drift'})
        with pytest.raises(ValueError): graph._preflight(slug)
        with pytest.raises(ValueError): gr.materialize_for_publish(slug,repo)

@pytest.mark.parametrize('failure',[None,'conflict','cert-drift','evidence-drift','state-bound-elsewhere'])
def test_existing_queue_identity_without_rewriting_the_card(tmp_path,failure):
    from qa_certification import certify
    p,e,a=accepted_fixture();slug=p['slug'];rid='unified:BU002-existing-queue'
    root=tmp_path/'registry'; jobs=tmp_path/'jobs'; (jobs/slug).mkdir(parents=True)
    with patch.object(gr,'JOBS_ROOT',jobs),patch.object(gr,'EVENTS_PATH',tmp_path/'events.jsonl'),patch.object(review,'_registry',return_value=(db,root)):
        qa={'overall_pass':True}; cert=certify(p,e,qa,a)
        if failure=='cert-drift':cert={}
        data={'slug':slug,'category':p['category'],'status':'ACTIVE','current_stage':'COO_REVIEW_PENDING'}
        if failure=='state-bound-elsewhere':data['review_id']='unified:BU002-not-this-card'
        for name, value in [('payload',p),('evidence',e),('acceptance',a),('qa',qa),('qa-certification',cert),('state',data)]:
            gr.write_artifact(slug,name+'.json',value)
        metadata={'scope':'BU-002','producer_kind':'sellemy-prepublish','slug':slug,'artifact_sha256':review.digest(p)}
        db.submit(root,submission_id=rid.removeprefix('unified:'),**metadata)
        if failure=='conflict':db.submit(root,submission_id='BU002-competing',**metadata)
        if failure=='evidence-drift':gr.write_artifact(slug,'evidence.json',{**e,'items':[]})
        before=db.read_one(root,rid)
        if failure:
            with pytest.raises(ValueError):
                dispatch.complete(root,rid,'承認','',{},reviewer_role='coo',reviewer_identity='coo-test')
            assert db.status(root,rid)['decision'] is None and gr.load_job(slug)==data
        else:
            result=dispatch.complete(root,rid,'承認','',{'editedSellemy':{'h1':'restored'}},reviewer_role='coo',reviewer_identity='coo-test')
            assert result['native_result']['next']=='EYECATCH_PENDING'
            assert gr.load_job(slug)['review_id']==rid
            assert review.publication_review(slug,payload=gr.read_artifact(slug,'payload.json'),evidence=e)['reviewer_role']=='coo'
            assert db.read_one(root,rid)==before

@pytest.mark.parametrize('decision,stage',[('承認','EYECATCH_PENDING'),('差戻し','QA_FAILED')])
def test_scheduler_repairs_interrupted_existing_unbound_decision(tmp_path,decision,stage):
    from qa_certification import certify
    p,e,a=accepted_fixture();slug=p['slug'];rid='unified:BU002-existing-queue'
    root=tmp_path/'registry'; jobs=tmp_path/'jobs'; (jobs/slug).mkdir(parents=True)
    with patch.object(gr,'JOBS_ROOT',jobs),patch.object(gr,'EVENTS_PATH',tmp_path/'events.jsonl'),patch.object(review,'_registry',return_value=(db,root)):
        qa={'overall_pass':True}; cert=certify(p,e,qa,a)
        state={'slug':slug,'category':p['category'],'schema_version':1,'status':'ACTIVE',
               'current_stage':'COO_REVIEW_PENDING','created_at':gr._iso(),'updated_at':gr._iso()}
        for name, value in [('payload',p),('evidence',e),('acceptance',a),('qa',qa),('qa-certification',cert),('state',state)]:
            gr.write_artifact(slug,name+'.json',value)
        metadata={'scope':'BU-002','producer_kind':'sellemy-prepublish','slug':slug,'artifact_sha256':review.digest(p)}
        db.submit(root,submission_id='older-review',**metadata)
        db.decide(root,'unified:older-review','承認','historical',reviewer_role='ceo',reviewer_identity='test')
        db.submit(root,submission_id=rid.removeprefix('unified:'),**metadata)
        before=db.read_one(root,rid)
        assert gr.eligible_job(lane='production') is None and gr.load_job(slug)==state
        edits={'editedSellemy':{'h1':'approved edit'}} if decision=='承認' else {}
        with patch.object(review,'apply_result',side_effect=RuntimeError('simulated interruption')):
            with pytest.raises(RuntimeError,match='simulated interruption'):
                dispatch.complete(root,rid,decision,'reason',edits,reviewer_role='coo',reviewer_identity='test')
        recorded=db.status(root,rid)
        assert recorded['decision']==decision and db.items(root)==[] and gr.load_job(slug)==state
        due=gr.eligible_job(lane='production')
        assert due['current_stage']==stage and due['review_id']==rid
        assert db.read_one(root,rid)==before and db.status(root,rid)==recorded
        assert review.reconcile_pending()=={'applied':[],'errors':[]}
        if decision=='承認':
            assert gr.read_artifact(slug,'payload.json')['h1']=='approved edit'
        else:
            assert gr.read_artifact(slug,'gate-feedback.json')['ceo_rework']=='reason'
