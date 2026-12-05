from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import pytest

import coo_direct_recovery as coo
import growth_recovery as g
from comparison_acceptance import digest, evidence_content
from tests.fixtures import valid_evidence, valid_payload


@pytest.fixture
def job(tmp_path, monkeypatch):
    for path, name in [('STATE_ROOT','store'), ('JOBS_ROOT','store/jobs'),
                       ('EVENTS_PATH','store/events.jsonl'), ('ROOT','repo')]:
        monkeypatch.setattr(g, path, tmp_path/name)
    monkeypatch.setenv('SELLEMY_GROWTH_LOCKED', '1')
    e, p = valid_evidence(), valid_payload()
    slug, cat = e['slug'], e['category']
    e['canonical_url'] = f'https://www.sellemy.jp/article/{cat}/{slug}.html'
    e['selection'] = {}
    file = g.ROOT/'article'/cat/(slug+'.html')
    file.parent.mkdir(parents=True)
    file.write_text('original live content')
    g.create_job(topic={'slug':slug,'category':cat}, evidence=e, selection={},
                 planning_provider={}, viability_probes=[])
    state = g.load_job(slug)
    state = g._save_state({**state,'source':'legacy_repair','current_stage':'WRITER_PENDING',
                          'published_commit':'original-commit'},event='FIXTURE')
    eh = digest(evidence_content(e))
    plan = {'evidence_hash':eh}
    req = dict(job_revision=state['updated_at'],published_commit=state['published_commit'],
               baseline_evidence_sha256=eh,evidence_sha256=eh,payload_sha256=digest(p),
               evidence=e,payload=p,qa={'overall_pass':True},acceptance={'review':{'status':'ACCEPTED'}},
               independent_receipts={'test':'qa-protected'},plan=plan,plan_review={})
    monkeypatch.setattr(coo,'require_receipts',lambda *a: None)
    monkeypatch.setattr(coo,'validate_receipt',lambda *a: [])
    monkeypatch.setattr('unified_article_review.reconcile_pending',lambda *a,**k:{'errors':[],'applied':[]})
    return slug,state,req,file


def test_only_existing_production_consumes_and_assigns_review(job, monkeypatch):
    slug,state,req,file = job
    coo.stage(slug,req)
    assert g.load_job(slug) == state
    assert g.read_artifact(slug,'payload.json') is None
    monkeypatch.delenv('SELLEMY_GROWTH_LOCKED')
    assert coo.consume_pending() == ([],set())
    monkeypatch.setenv('SELLEMY_GROWTH_LOCKED','1')
    rows,excluded = coo.consume_pending()
    assert not excluded and rows[0]['status'] == 'submitted'
    now=g.load_job(slug)
    assert now['current_stage'] == 'COO_REVIEW_PENDING' and now['status'] == 'ACTIVE'
    assert now['review_id'] == rows[0]['review_id']
    assert now['published_commit'] == state['published_commit']
    assert g.read_artifact(slug,'payload.json') == req['payload']
    assert g.read_artifact(slug,'qa-certification.json')['payload_sha256'] == req['payload_sha256']
    assert coo.consume_pending() == ([],set())
    assert g.load_job(slug)['review_id'] == now['review_id']
    assert file.read_text() == 'original live content'


@pytest.mark.parametrize('stale',['job_revision','published_commit','baseline_evidence_sha256','payload_sha256'])
def test_invalid_revision_leaves_artifacts_unchanged(job,stale):
    slug,state,req,_ = job
    fake={**req,stale:'different'}
    with pytest.raises(ValueError):
        coo.stage(slug,fake)
    assert g.load_job(slug)==state and g.read_artifact(slug,coo.INPUT) is None


def test_rejects_new_qa_contract_failure_without_reopening(job, monkeypatch):
    slug,state,req,_ = job
    coo.stage(slug,req)
    def stale(*a): raise ValueError('independent receipt is stale')
    monkeypatch.setattr(coo,'require_receipts',stale)
    result,excluded=coo.consume_pending()
    assert result[0]['status']=='rejected' and not excluded
    assert g.load_job(slug)==state and g.read_artifact(slug,'payload.json') is None


def test_retries_interrupted_artifact_write_and_only_excludes_that_job(job, monkeypatch):
    slug,state,req,_ = job
    e={**req['evidence'],'test': 'new evidence revision'}
    eh=digest(evidence_content(e))
    req={**req,'evidence':e,'evidence_sha256':eh,'plan':{'evidence_hash':eh}}
    coo.stage(slug,req)
    original=g.write_artifact
    def interrupted(slug,name,data):
        if name=='editorial-plan.json': raise OSError('interrupted write')
        return original(slug,name,data)
    with patch.object(g,'write_artifact',side_effect=interrupted):
        rows,excluded=coo.consume_pending()
    assert excluded=={slug} and rows[0]['status']=='retry'
    assert g.load_job(slug)==state and g.read_artifact(slug,'evidence.json')==e
    assert g.eligible_job(lane='production',excluded_slugs=excluded) is None
    rows,excluded=coo.consume_pending()
    assert not excluded and rows[0]['status']=='submitted'


def test_ended_job_reopens_only_with_exact_accepted_review(job):
    slug,state,req,_ = job
    ended=g._save_state({**state,'current_stage':'PRODUCT_FAILED','status':'FAILED'},event='FIXTURE_END')
    coo.stage(slug,{**req,'job_revision':ended['updated_at']})
    assert g.load_job(slug)['status']=='FAILED'
    result,_=coo.consume_pending()
    assert result[0]['status']=='submitted'
    assert g.load_job(slug)['status']=='ACTIVE'


def test_stage_does_not_replace_another_inbox_on_same_job_revision(job):
    slug,state,req,_=job
    coo.stage(slug,req)
    assert coo.stage(slug,req)['payload_sha256']==req['payload_sha256']
    with pytest.raises(ValueError,match='different handoff'):
        coo.stage(slug,{**req,'test-tag':'not identical'})

@pytest.mark.parametrize('decision,raises',[('差戻し',False),('承認',True),(None,True)])
def test_only_canonical_return_can_be_superseded(job,monkeypatch,decision,raises):
    slug,state,req,_=job
    old='unified:BU002-writer-old'
    state=g._save_state({**state,'review_id':old},event='FIXTURE_PRIOR_REVIEW')
    req={**req,'job_revision':state['updated_at']}
    from types import SimpleNamespace
    mock=SimpleNamespace(
       read_one=lambda root,rid:{'producer_kind':'sellemy-prepublish','scope':'BU-002','slug':slug},
       status=lambda root,rid:{'decision':decision,'reviewer_role':'coo'})
    monkeypatch.setattr('unified_article_review._registry',lambda:(mock,None))
    if raises:
        with pytest.raises(ValueError,match='confirmed request'):
            coo.stage(slug,req)
        return
    coo.stage(slug,req)
    result,_=coo.consume_pending()
    assert result[0]['review_id'] != old
