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


@pytest.mark.parametrize('starting_stage,starting_status',[('STATE_HOLD','ACTIVE'),('WRITER_FAILED','FAILED')])
def test_normal_return_moves_only_certified_coo_draft_to_a_fresh_review(job,monkeypatch,starting_stage,starting_status):
    from types import SimpleNamespace
    slug,state,req,old_file=job
    old_file.unlink()  # A normal draft has never been publicly released.
    rid='unified:BU002-writer-exact-old'
    now=g._save_state({**state,'source':'runtime','current_stage':starting_stage,'status':starting_status,
                       'published_commit':None,'review_id':rid},event='FIXTURE')
    registry=SimpleNamespace(
        read_one=lambda root, review_id:{'scope':'BU-002','producer_kind':'sellemy-prepublish','slug':slug},
        status=lambda root, review_id:{'decision':'差戻し','reviewer_role':'coo','archived':False})
    monkeypatch.setattr('unified_article_review._registry',lambda:(registry,None))
    req={**req,'job_revision':now['updated_at'],'published_commit':None,'returned_review_id':rid}
    with pytest.raises(ValueError,match='returned review ID'):
        coo.stage(slug,{**req,'returned_review_id':'unified:wrong'})
    coo.stage(slug,req)
    assert g.load_job(slug)==now
    assert not old_file.exists()
    result,_=coo.consume_pending()
    after=g.load_job(slug)
    assert result[0]['status']=='submitted' and after['current_stage']=='COO_REVIEW_PENDING'
    assert after['review_id']!=rid and after['status']=='ACTIVE' and after['published_commit'] is None
    assert not old_file.exists()
    assert coo.consume_pending()==([],set())


def test_machine_retry_filters_only_bound_returned_normal_job(job,tmp_path,monkeypatch):
    import sqlite3
    from types import SimpleNamespace
    import unified_article_review as u
    db=tmp_path/'reviews.sqlite3'
    with sqlite3.connect(db) as con:
        con.execute('CREATE TABLE submissions(review_id,exact_payload,decision,reviewer_role,archived)')
        for rid,slug,decision,archived in [('unified:r','returned','差戻し',0),
                ('unified:a','approved','承認',0),('unified:x','archived','差戻し',1),
                ('unified:m','wrong-slug','差戻し',0)]:
            import json
            con.execute('INSERT INTO submissions VALUES(?,?,?,?,?)',
               (rid,json.dumps({'slug':slug,'scope':'BU-002','producer_kind':'sellemy-prepublish'}),decision,'coo',archived))
    monkeypatch.setattr(u,'_registry',lambda:(SimpleNamespace(_database=lambda _:db),tmp_path))
    def row(slug,rid,status='ACTIVE',stage='QA_FAILED'):
        return {'slug':slug,'review_id':'unified:'+rid,'source':'runtime','status':status,'current_stage':stage}
    rows=[row('returned','r'),row('approved','a'),row('archived','x'),row('wrong-row','m'),
          row('republished','r','PUBLISHED','PUBLISHED'),row('fresh','n','ACTIVE','COO_REVIEW_PENDING')]
    assert u.coo_returned_slugs(rows)=={'returned'}


def test_return_does_not_inject_operating_text_or_route_to_writer(monkeypatch):
    import unified_article_review as u
    rid='unified:BU002-writer-exact'
    item={'id':rid,'scope':'BU-002','producer_kind':'sellemy-prepublish','slug':'mount-hooks'}
    e={'products':[{'ref':'p2','asin':'B01ZZZ0000'}]}; p={'slug':'mount-hooks'}
    cert={'payload_sha256':digest(p),'evidence_sha256':digest(evidence_content(e)),
          'qa_sha256':digest({}),'acceptance_sha256':digest({})}
    rec={'decision':'差戻し','reviewer_role':'coo','handoff':'[商品再選定:p2] 社内レビュー証跡を確認。',
         'decision_data':{'payload_sha256':digest(p),'evidence_sha256':digest(evidence_content(e)),
                          'existing_qa_certification_sha256':digest(cert)}}
    item['artifact_sha256']=digest(p)
    state={'slug':'mount-hooks','status':'ACTIVE','source':'runtime','current_stage':'COO_REVIEW_PENDING','review_id':rid}
    monkeypatch.setattr(u,'_decision',lambda v:(item,rec))
    monkeypatch.setattr(u,'load_job',lambda _:state)
    monkeypatch.setattr(u,'read_artifact',lambda _,k:{'evidence.json':e,'payload.json':p,'qa-certification.json':cert}.get(k,{}))
    def unexpected(*args,**kwargs):raise AssertionError('machine work or gate feedback must not run')
    monkeypatch.setattr(u,'write_artifact',unexpected)
    monkeypatch.setattr(u,'record_review_product_rejection',unexpected)
    calls=[]
    monkeypatch.setattr(u,'set_stage',lambda *args,**kw:calls.append((args,kw)))
    assert u.apply_result(rid)['next']=='STATE_HOLD'
    assert calls[0][1]['detail']['recovery_owner']=='coo'
    state['current_stage']='STATE_HOLD'
    assert u.apply_result(rid)['already_applied']
    assert len(calls)==1


def product_image_fixture(products):
    """Synthetic validator fixture; never used as a production receipt."""
    from product_image_audit import canonical_image_url, image_manifest
    patterns = (0, 0xffff, 0xffff0000, 0xffff00000000, 0xffff000000000000, 2**64-1)
    images = [dict(ref=p['ref'], asin=p['asin'], url=canonical_image_url(p['image_url']),
                   sha256=f'{i+1:064x}', dhash=patterns[i]) for i,p in enumerate(products)]
    return dict(status='PASS', manifest_sha256=image_manifest(products), images=images,
                issues=[], hard_fail_pairs=[], suspect_pairs=[], visual_checks=[],
                identity_checks=[dict(ref=i['ref'], sha256=i['sha256'], verdict='PASS',
                                      reason='synthetic fixture') for i in images])


@pytest.mark.parametrize('proof', ['missing', 'stale', 'qa-mismatch', 'current', 'retry'])
def test_returned_source_edit_requires_current_image_manifest(job,monkeypatch,proof):
    from types import SimpleNamespace
    from product_image_audit import valid_image_receipt
    slug,state,req,live_file=job
    live_file.unlink()
    rid='unified:BU002-writer-source-edit-old'
    now=g._save_state({**state,'source':'runtime','current_stage':'STATE_HOLD',
                       'published_commit':None,'review_id':rid},event='FIXTURE')
    reg=SimpleNamespace(
        read_one=lambda root,i:{'scope':'BU-002','producer_kind':'sellemy-prepublish','slug':slug},
        status=lambda root,i:{'decision':'差戻し','reviewer_role':'coo','archived':False})
    monkeypatch.setattr('unified_article_review._registry',lambda:(reg,None))
    before=req['evidence']
    old_audit=product_image_fixture(before['products'])
    assert valid_image_receipt(old_audit,before['products'])
    g.write_artifact(slug,'product-image-audit.json',old_audit)
    after=deepcopy(before)
    after['products'][3]['sources']=[{'verified':True,'excerpt':'Synthetic manufacturer correction'}]
    sha=digest(evidence_content(after))
    req={**req,'job_revision':now['updated_at'],'published_commit':None,'returned_review_id':rid,
         'evidence':after,'evidence_sha256':sha,'plan':{'evidence_hash':sha}}
    assert not valid_image_receipt(old_audit,after['products'])
    if proof=='missing':
        with pytest.raises(ValueError,match='requires fresh product image'):
            coo.stage(slug,req)
    elif proof=='stale':
        with pytest.raises(ValueError,match='does not match recovery evidence'):
            coo.stage(slug,{**req,'product_image_audit':old_audit})
    elif proof=='qa-mismatch':
        audit=product_image_fixture(after['products'])
        with pytest.raises(ValueError,match='does not match recovery evidence'):
            coo.stage(slug,{**req,'product_image_audit':audit,
                            'qa':{**req['qa'],'product_image_audit_pass':True,'product_image_audit':old_audit}})
    else:
        audit=product_image_fixture(after['products'])
        assert valid_image_receipt(audit,after['products'])
        coo.stage(slug,{**req,'product_image_audit':audit,
                        'qa':{**req['qa'],'product_image_audit_pass':True,'product_image_audit':audit}})
        assert g.read_artifact(slug,'product-image-audit.json')==old_audit
        if proof=='retry':
            original=g.write_artifact
            def interrupted(s,name,data):
                if name=='product-image-audit.json':
                    raise OSError('synthetic interruption before storing image receipt')
                return original(s,name,data)
            with patch.object(g,'write_artifact',side_effect=interrupted):
                rows,excluded=coo.consume_pending()
            assert rows[0]['status']=='retry' and excluded=={slug}
            assert g.load_job(slug)['review_id']==rid
        rows,excluded=coo.consume_pending()
        assert rows[0]['status']=='submitted' and not excluded
        assert g.read_artifact(slug,'product-image-audit.json')==audit
        reloaded=g.load_job(slug)
        assert reloaded['review_id']==rows[0]['review_id']!=rid
        assert reloaded['current_stage']=='COO_REVIEW_PENDING'
        assert not live_file.exists()
        assert coo.consume_pending()==([],set())
        return
    assert g.load_job(slug)==now and g.read_artifact(slug,coo.INPUT) is None
    assert g.read_artifact(slug,'product-image-audit.json')==old_audit
