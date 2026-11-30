import json
from pathlib import Path
import pytest
from unittest.mock import patch
import growth_recovery as gr
import unified_article_review as review
from quality_fixtures import accepted_fixture
from ai_management_os.local import unified_ceo_review as db, ceo_review_decision as dispatch

@pytest.fixture
def fresh_writer(tmp_path, monkeypatch):
    payload,evidence,acceptance=accepted_fixture()
    slug=payload['slug']
    jobs=tmp_path/'state'/'jobs'
    registry=tmp_path/'registry'
    monkeypatch.setattr(gr,'JOBS_ROOT',jobs)
    monkeypatch.setattr(gr,'STATE_ROOT',jobs.parent)
    repo=tmp_path/'repo'
    (repo/'config').mkdir(parents=True)
    config=json.loads((Path(__file__).parents[1]/'config'/'adaptive_publish.json').read_text())
    (repo/'config'/'adaptive_publish.json').write_text(json.dumps({**config,'target_seed_feedback_count':0}))
    monkeypatch.setenv('SELLEMY_ADAPTIVE_STATE_DIR',str(tmp_path/'adaptive'))
    monkeypatch.setattr(gr,'ROOT',repo)
    monkeypatch.setattr(gr,'EVENTS_PATH',jobs.parent/'events.jsonl')
    monkeypatch.setattr(review,'_registry',lambda:(db,registry))
    gr.create_job(topic={'slug':slug,'category':payload['category']},evidence=evidence,selection={},planning_provider=None,viability_probes=[])
    gr.write_artifact(slug,'acceptance.json',acceptance)
    def writer():
        return gr.save_writer_result(slug,payload=payload,qa={'overall_pass':True},findings=[],feedback={},metadata={},passed=True)
    return writer,slug,registry,evidence

def test_fresh_accepted_writer_enters_common_review(fresh_writer):
    writer,slug,registry,evidence=fresh_writer
    state=writer()
    items=db.items(registry)
    assert len(items)==1
    item,=items
    rid=item['id']
    assert state['review_id']==rid
    assert item['artifact_sha256']==review.digest(gr.read_artifact(slug,'payload.json'))
    assert item['evidence_sha256']==review.digest(review.evidence_content(evidence))
    assert db.status(registry,rid)['decision'] is None
    gr.eligible_job(lane='production')
    assert [r['id'] for r in db.items(registry)]==[rid]
    dispatch.complete(registry,rid,'承認','fixture',{'editedSellemy':{'h1':'fresh approved edit'}},reviewer_role='coo',reviewer_identity='coo-fixture')
    assert gr.load_job(slug)['current_stage']=='EYECATCH_PENDING'
    assert review.publication_review(slug,payload=gr.read_artifact(slug,'payload.json'),evidence=evidence)['reviewer_role']=='coo'
    assert db.items(registry)==[]
    assert not (gr.job_dir(slug)/'chat-publish-approval.json').exists()

def test_scheduler_retries_same_id_without_creating_legacy_approval(fresh_writer):
    from coo_article_review import decide as old_decide, pending as old_pending
    from ceo_article_edit import apply_approved_edit
    writer,slug,registry,evidence=fresh_writer
    with patch.object(review,'submit_article',side_effect=OSError('fixture registry offline')):
        state=writer()
    rid=state['review_id']
    assert db.items(registry)==[]
    assert gr.eligible_job(lane='production') is None
    assert [r['id'] for r in db.items(registry)]==[rid]
    assert writer()['review_id']==rid
    assert [r['id'] for r in db.items(registry)]==[rid]
    p=gr.read_artifact(slug,'payload.json')
    sha=review.digest(p)
    assert old_pending()==[]
    with pytest.raises(ValueError,match='common CEO review'):
        old_decide(slug,payload_sha=sha,evidence_sha=review.digest(review.evidence_content(evidence)),
                   decision='CERTIFIED',reason='fixture')
    with pytest.raises(ValueError,match='common CEO review'):
        apply_approved_edit(slug,sha,{'h1':'rejected legacy action'})
    assert db.status(registry,rid)['decision'] is None
    assert gr.load_job(slug)==state

def test_recovery_refuses_uncertified_payload_drift(fresh_writer):
    writer,slug,registry,_=fresh_writer
    with patch.object(review,'submit_article',side_effect=OSError('fixture registry offline')):
        state=writer()
    accepted=gr.read_artifact(slug,'payload.json')
    gr.write_artifact(slug,'payload.json',{**accepted,'h1':'uncertified edit'})
    assert gr.eligible_job(lane='production') is None
    assert db.items(registry)==[] and gr.load_job(slug)==state
    gr.write_artifact(slug,'payload.json',accepted)
    assert gr.eligible_job(lane='production') is None
    assert [r['id'] for r in db.items(registry)]==[state['review_id']]

def test_fresh_preview_uses_original_hash(fresh_writer, monkeypatch):
    from ai_management_os.local import sellemy_prepublication_preview as preview
    writer,slug,registry,_=fresh_writer
    state=writer()
    item=db.read_one(registry,state['review_id'])
    monkeypatch.setattr(preview,'GROWTH',Path(__file__).parents[1])
    monkeypatch.setattr(preview,'JOBS',gr.JOBS_ROOT)
    assert '未公開原稿'.encode() in preview.preview_html(slug,item['artifact_sha256'][:12])
    with pytest.raises(ValueError,match='outdated'):
        preview.preview_html(slug,'0'*12)

def test_fresh_arrival_does_not_duplicate_existing_open_slug(fresh_writer):
    writer,slug,registry,_=fresh_writer
    db.submit(registry,submission_id='existing',scope='BU-002',producer_kind='sellemy-prepublish',slug=slug)
    before=db.items(registry)
    state=writer()
    assert db.items(registry)==before
    assert gr.eligible_job(lane='production') is None
    assert db.items(registry)==before and gr.load_job(slug)==state

def test_fresh_decision_recovery_keeps_record_and_accepted_bytes(fresh_writer):
    writer,slug,registry,evidence=fresh_writer
    rid=writer()['review_id']
    with patch.object(review,'apply_result',side_effect=RuntimeError('fixture halted after decision')):
        with pytest.raises(RuntimeError,match='fixture halted'):
            dispatch.complete(registry,rid,'承認','fixture',{'editedSellemy':{'h1':'after recovery'}},
                              reviewer_role='coo',reviewer_identity='coo-fixture')
    before=db.status(registry,rid)
    assert before['decision']=='承認'
    assert gr.load_job(slug)['current_stage']=='COO_REVIEW_PENDING'
    assert gr.eligible_job(lane='production')['current_stage']=='EYECATCH_PENDING'
    payload=gr.read_artifact(slug,'payload.json')
    assert payload['h1']=='after recovery'
    assert review.publication_review(slug,payload=payload,evidence=evidence)==before
    assert db.status(registry,rid)==before

@pytest.mark.parametrize('product_replacement',[False,True])
def test_exact_common_return_then_one_fresh_certified_version(fresh_writer,product_replacement):
    from copy import deepcopy
    from quality_fixtures import independent
    writer,slug,registry,evidence=fresh_writer
    old=writer()['review_id']
    original=gr.read_artifact(slug,'payload.json')
    note='check product identity before rewrite' if product_replacement else 'revise wording only'
    result=dispatch.complete(registry,old,'差戻し',note,{},reviewer_role='coo',reviewer_identity='coo-fixture')
    assert result['native_result']['next']=='QA_FAILED'
    assert gr.load_job(slug)['review_id']==old
    assert gr.read_artifact(slug,'gate-feedback.json')['ceo_rework']==note
    prior=db.status(registry,old)
    assert prior['decision']=='差戻し' and prior['handoff']==note
    assert db.items(registry)==[]
    revision={**original,'h1':'fresh certified rework'}
    if product_replacement:
        evidence=deepcopy(evidence)
        source=evidence['products'][0]
        source.update(asin='B0DEMO0099',product_id='AMZ-B0DEMO0099',
                      amazon_title=source['amazon_title'].replace('A10','A99'))
        source['sources'][0]={'source_type':'manufacturer_official','verified':True,
                             'url':'https://example.com/mock/B0DEMO0099','excerpt':source['amazon_title']}
        evidence['product_acceptance']=independent(evidence)
        gr.replace_product_evidence(slug,evidence,{})
        revision['products']=[{k:v.replace('A10','A99') if isinstance(v,str) else v for k,v in r.items()}
                              for r in revision['products']]
        assert gr.read_artifact(slug,'gate-feedback.json')=={}
        assert db.status(registry,old)==prior
    gr.write_artifact(slug,'acceptance.json',independent(evidence,revision))
    state=gr.save_writer_result(slug,payload=revision,qa={'overall_pass':True},findings=[],feedback={},metadata={},passed=True)
    new=state['review_id']
    assert new!=old
    assert [(x['id'],x['artifact_sha256'],x['evidence_sha256']) for x in db.items(registry)]==[
        (new,review.digest(revision),review.digest(review.evidence_content(evidence)))]
    assert db.status(registry,new)['decision'] is None
    for _ in range(2):assert gr.eligible_job(lane='production') is None
    assert db.status(registry,old)==prior
    assert len(db.items(registry))==1
    with pytest.raises(ValueError):
        review.publication_review(slug,payload=revision,evidence=evidence)
