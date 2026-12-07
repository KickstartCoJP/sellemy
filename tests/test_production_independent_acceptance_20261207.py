"""Independent acceptance counterexamples for TASK-BU002-PRODUCTION-ROUTING-20261207.

No production writes, live model calls, or network. Registry and persisted jobs
are real isolated files; provider responses and process interruptions are fixtures.
This suite is an inspection attachment, not a new production gate.
"""
import copy
import hashlib
import io
import json
import os
import random
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

import pytest
import adaptive_publish as ap
import growth_recovery as gr
import growth_role_business as business
import role_stage_exec as rs
import role_stage_client as client
import unified_article_review as ur
from quality_fixtures import accepted_fixture
from comparison_acceptance import digest, evidence_content
from ai_management_os.local import unified_ceo_review as db

ROOT=Path(__file__).resolve().parents[1]

@pytest.fixture
def isolated(tmp_path,monkeypatch):
    repo=tmp_path/'repo'
    (repo/'config').mkdir(parents=True)
    config=json.loads((ROOT/'config/adaptive_publish.json').read_text())
    config.update(target_seed_feedback_count=0,target_seed_per_day=4,initial_target_per_day=4)
    (repo/'config/adaptive_publish.json').write_text(json.dumps(config))
    state=tmp_path/'state'
    for name,path in {'ROOT':repo,'STATE_ROOT':state,'JOBS_ROOT':state/'jobs','EVENTS_PATH':state/'events.jsonl','EXECUTION_EVENTS_PATH':state/'execution-events.jsonl'}.items():
        monkeypatch.setattr(gr,name,path)
    monkeypatch.setenv('SELLEMY_GROWTH_RECOVERY_ROOT',str(state))
    monkeypatch.setenv('SELLEMY_ADAPTIVE_STATE_DIR',str(tmp_path/'adaptive'))
    monkeypatch.setenv('SELLEMY_AI_OS_CANONICAL_ROOT',str(tmp_path/'registry'))
    monkeypatch.setenv('SELLEMY_REQUIRE_PRODUCT_IMAGE_AUDIT','1')
    monkeypatch.setattr(ur,'_registry',lambda:(db,tmp_path/'registry'))
    # Prevent accidental network use even if an unexpected branch is taken.
    monkeypatch.setattr('socket.socket.connect',Mock(side_effect=AssertionError('live network forbidden in audit')))
    monkeypatch.setattr('socket.socket.connect_ex',Mock(side_effect=AssertionError('live network forbidden in audit')))
    return tmp_path,repo

def image_proof(evidence):
    from PIL import Image
    import product_image_audit as ia
    images={}
    for n,prod in enumerate(evidence['products']):
        rng=random.Random(600+n)
        im=Image.new('RGB',(64,64))
        im.putdata([(rng.randrange(256),rng.randrange(256),rng.randrange(256)) for _ in range(4096)])
        buf=io.BytesIO();im.save(buf,format='PNG');images[prod['ref']]=buf.getvalue()
    proof=ia.audit_product_images(evidence['products'],images)
    assert not proof['issues'] and not proof['hard_fail_pairs']
    proof.update(status='PASS',manifest_sha256=ia.image_manifest(evidence['products']),
                 identity_checks=[{'ref':x['ref'],'sha256':x['sha256'],'verdict':'PASS','reason':'fixture model response'} for x in proof['images']],
                 visual_checks=[{'left':x['left'],'right':x['right'],'verdict':'PASS','reason':'fixture model response','invalid_refs':[]} for x in proof['suspect_pairs']])
    assert ia.valid_image_receipt(proof,evidence['products'])
    return proof


def new_job(slug=None,source='runtime'):
    p,e,a=accepted_fixture()
    if slug is None:slug=p['slug']
    p={**p,'slug':slug};e={**e,'slug':slug}
    from quality_fixtures import independent
    e['product_acceptance']=independent(e)
    gr.create_job(topic={'slug':slug,'category':p['category'],'candidate_first':True},evidence=e,
                  selection={},planning_provider=None,viability_probes=[],source=source)
    gr.write_artifact(slug,'payload.json',p)
    gr.write_artifact(slug,'acceptance.json',independent(e,p))
    gr.write_artifact(slug,'editorial-plan.json',{'requirements':[]})
    gr.write_artifact(slug,'product-image-audit.json',image_proof(e))
    return slug,p,e

def certify(slug,p):
    return gr.save_writer_result(slug,payload=p,qa={'overall_pass':True},findings=[],feedback={},metadata={},passed=True)

def wait_for_registry(slug):
    return ur.reconcile_pending([gr.load_job(slug)],register_missing=False)

@pytest.mark.parametrize('failure',['before_feedback','after_feedback','registry_submit'])
def test_arrival_registry_and_feedback_exactly_once_after_interruption(isolated,failure):
    tmp,repo=isolated
    slug,p,e=new_job()
    original=ap.AdaptivePublishController.record_ceo_review_arrival
    orig_submit=ur.submit_article
    def interrupt_feedback(self,*args,**kw):
        if failure=='after_feedback':
            original(self,*args,**kw)
        raise OSError('fixture feedback interruption')
    def interrupt_registry(*args,**kw):
        orig_submit(*args,**kw)
        raise OSError('fixture process lost after registry insert')
    if failure=='registry_submit':
        cm=patch.object(ur,'submit_article',side_effect=interrupt_registry)
    else:
        cm=patch.object(ap.AdaptivePublishController,'record_ceo_review_arrival',interrupt_feedback)
    with cm:
        saved=certify(slug,p)
    rid=saved['review_id']
    assert len(db.items(tmp/'registry'))==1
    assert db.read_one(tmp/'registry',rid)['artifact_sha256']==digest(p)
    for _ in range(3):wait_for_registry(slug)
    events=ap.AdaptivePublishController(repo).feedback()
    assert len(events)==1, 'canonical review exists but arrival missing or duplicated'
    assert events[0]['slug']==slug and events[0]['payload_sha256']==digest(p)
    assert db.status(tmp/'registry',rid)['decision'] is None
    assert len(db.items(tmp/'registry'))==1

def test_arrival_recovery_preserves_actual_registry_day_not_retry_day(isolated):
    tmp,repo=isolated
    slug,p,e=new_job()
    with patch.object(ap.AdaptivePublishController,'record_ceo_review_arrival',side_effect=OSError('fixture arrival loss')):
        saved=certify(slug,p)
    rid=saved['review_id']
    zone=ZoneInfo('Asia/Tokyo')
    submitted=datetime.now(zone)-timedelta(days=1)
    submitted=submitted.replace(hour=23,minute=59,second=30,microsecond=0)
    with sqlite3.connect(db._database(tmp/'registry')) as c:
        c.execute('UPDATE submissions SET submitted_at=? WHERE review_id=?',(submitted.isoformat(),rid))
    assert db.status(tmp/'registry',rid)['submitted_at']==submitted.isoformat()
    wait_for_registry(slug)
    c=ap.AdaptivePublishController(repo)
    assert c._produced_articles_for_local_date(submitted.date(),zone)=={slug}
    assert not c._produced_articles_for_local_date((submitted+timedelta(days=1)).date(),zone)

def test_same_payload_actual_distinct_review_versions_count_by_registry_day(isolated):
    tmp,repo=isolated
    slug,p,e=new_job()
    c=ap.AdaptivePublishController(repo)
    zone=ZoneInfo('Asia/Tokyo')
    today=datetime.now(zone).replace(hour=0,minute=1,second=0,microsecond=0)
    yesterday=today-timedelta(minutes=2)
    class Yesterday(datetime):
        @classmethod
        def now(cls,tz=None):
            return yesterday.astimezone(tz) if tz else yesterday.replace(tzinfo=None)
    class Today(datetime):
        @classmethod
        def now(cls,tz=None):
            return today.astimezone(tz) if tz else today.replace(tzinfo=None)
    from ai_management_os.local import ceo_review_decision as dispatch
    with patch.object(db,'datetime',Yesterday),patch.object(ap,'datetime',Yesterday):
        old=certify(slug,p)['review_id']
    dispatch.complete(tmp/'registry',old,'差戻し','fixture review recheck',{},reviewer_role='coo',reviewer_identity='audit-fixture')
    gr.write_artifact(slug,'acceptance.json',__import__('quality_fixtures').independent(e,p))
    with patch.object(db,'datetime',Today),patch.object(ap,'datetime',Today):
        new=certify(slug,p)['review_id']
    assert new!=old
    assert c._produced_articles_for_local_date(yesterday.date(),zone)=={slug}
    assert c._produced_articles_for_local_date(today.date(),zone)=={slug}, 'a genuinely new review ID on a new local day is not a replay'


@pytest.mark.parametrize('artifact,value',[('gate-feedback.json',{'review_resume':['invalid']}),('product-search-progress.json',['invalid']),('product-blocker.json',['invalid']),('eyecatch-receipt.json',{'pending_visual_qa':True,'visual_qa':['invalid']})])
def test_invalid_pending_artifact_does_not_starve_unrelated_approved_publication(isolated,artifact,value):
    slug,p,e=new_job('bad-checkpoint')
    gr.write_artifact(slug,artifact,value)
    if artifact=='eyecatch-receipt.json':
        gr.set_stage(slug,'EYECATCH_PENDING')
        gr.defer_provider(slug,role='designer',reason='fixture image retry')
    elif artifact=='gate-feedback.json':
        gr.defer_provider(slug,role='writer',reason='fixture writer retry')
    healthy,pp,ee=new_job('healthy-approved')
    gr.set_stage(healthy,'PUBLISH_PENDING')
    assert gr.eligible_job(lane='publication')['slug']==healthy
    # Expire the failed job retry. Scheduler must still enumerate healthy
    # production work even when another artifact has the wrong JSON type.
    if gr.load_job(slug).get('provider_retry'):
        gr.write_artifact(slug,'state.json',{**gr.load_job(slug),'next_retry_at':gr.utcnow().isoformat()})
    healthy2,_,_=new_job('healthy-draft')
    assert gr.eligible_job(lane='production',excluded_slugs=(slug,))['slug']==healthy2
    try:
        outcome=rs._inspect(slug,cache_only=True)
    except (ValueError,RuntimeError,TypeError,AttributeError):
        return
    assert outcome['action']!='publish'


def test_corrupt_quality_journal_does_not_stop_unrelated_publication_lane(isolated):
    slug,p,e=new_job('broken-quality-job')
    healthy,pp,ee=new_job('unrelated-publish-ready')
    gr.set_stage(healthy,'PUBLISH_PENDING')
    path=gr.STATE_ROOT/'quality-failure-streak.json'
    path.write_text('{"pending_quality_transition":')
    raw=path.read_bytes()
    row=gr.eligible_job(lane='publication')
    assert row and row['slug']==healthy
    assert path.read_bytes()==raw, 'do not overwrite unverified quality transaction'

def test_parallel_child_progress_then_kill_is_not_a_stale_request(isolated):
    slug,p,e=new_job('primary')
    peer,pp,ee=new_job('progressing-peer','legacy_repair')
    gr.write_artifact(peer,'state.json',{**gr.load_job(peer),'published_commit':'historical-published-revision'})
    gr.write_artifact(peer,'legacy-repair.json',{'phase':'regular_repair'})
    gr.write_artifact(peer,'product-blocker.json',{'needs_product_reselection':True,'reasons':['fixture Product search exhausted']})
    gr.write_artifact(peer,'product-qa-remediation.json',{'exact_review_return':True,'needs_remediation_asins':[ee['products'][0]['asin']]})
    row=gr.load_job(peer)
    revision=row['updated_at']
    assert rs._parallel_product_ready(row,gr.utcnow())
    start=client._start
    script="""import os,sys,signal
import growth_recovery as g
import growth_role_business as b
import role_stage_exec as rs
slug=sys.argv[1]
def interrupted(*args,**kwargs):
    os.kill(os.getpid(),signal.SIGKILL)
g.mark_failure=interrupted
def product(*args,**kwargs):
    g.request_product_reselection(slug,['fixture candidate shortage after verified child start'])
b._reselect_products=product
sys.argv=['role_stage_exec.py','--role','product','--slug',slug]
rs.main()
"""
    def launch(role,identity,cache_only):
        if role=='recovery':return start(role,identity,cache_only)
        command=[sys.executable,'-c',script,identity] if identity==peer else [sys.executable,'-c','print(\'{"ok":true,"result":{}}\')']
        return subprocess.Popen(command,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,start_new_session=True)
    with patch.object(client,'_start',side_effect=launch):
        results=client.execute_product_batch(slug,[(peer,revision)])
    assert isinstance(results[peer],client.RoleStageFailure)
    current=gr.load_job(peer)
    assert current['updated_at']!=revision
    assert 'PRODUCT_RESELECTION_REQUESTED' in (gr.job_dir(peer)/'history.jsonl').read_text()
    assert (current.get('provider_retry') or {}).get('role')=='product', 'valid pinned child itself advanced a partial state, then was killed'
    assert current.get('consecutive_quality_failures',0)==0
    assert gr.read_artifact(peer,'payload.json')==pp


def test_unhandled_writer_receipt_type_cannot_make_old_draft_review_ready(isolated):
    slug,p,e=new_job()
    gr.write_artifact(slug,'gate-feedback.json',{'review_resume':{'payload_sha256':digest(p),'evidence_sha256':digest(evidence_content(e))},'writer_pending_commit':[]})
    # An explicit pending key with invalid value is not "no pending".
    assert gr.reviewer_resume(slug) is None

@pytest.mark.parametrize('value',[{},[],{'broken':True}])
def test_malformed_fresh_commit_marker_never_routes_old_writer_or_reviewer(isolated,value):
    slug,p,e=new_job()
    gr.write_artifact(slug,'gate-feedback.json',{'review_resume':{'payload_sha256':digest(p),'evidence_sha256':digest(evidence_content(e))}})
    gr.write_artifact(slug,'product-search-progress.json',{'complete':True,'commit_pending':value})
    # Exact pending identity is required, even if the old payload is valid.
    assert gr._retry_role(gr.load_job(slug))=='product'
    assert rs._inspect(slug,cache_only=True)['action']=='product'

@pytest.mark.parametrize('role',['ceo','coo'])
def test_actual_registry_approval_requires_exact_payload_and_evidence(isolated,role):
    tmp,repo=isolated
    slug,p,e=new_job()
    rid=certify(slug,p)['review_id']
    from ai_management_os.local import ceo_review_decision as dispatch
    dispatch.complete(tmp/'registry',rid,'承認','audit fixture',{},reviewer_role=role,reviewer_identity='audit-fixture')
    approved=gr.read_artifact(slug,'payload.json')
    assert ur.publication_review(slug,payload=approved,evidence=e)['reviewer_role']==role
    with pytest.raises(ValueError):
        ur.publication_review(slug,payload={**approved,'h1':approved['h1']+' changed'},evidence=e)
    changed=copy.deepcopy(e);changed['products'][0]['amazon_title']+=' changed'
    with pytest.raises(ValueError):
        ur.publication_review(slug,payload=approved,evidence=changed)
    assert db.status(tmp/'registry',rid)['decision']=='承認'

@pytest.mark.parametrize('slug',['manual-nail-files','laptop-stands','door-mounted-hooks','shaving-gel'])
def test_actual_failed_job_snapshot_recovery_preserves_original(isolated,slug):
    import shutil
    tmp,repo=isolated
    contract=json.loads((ROOT/'change-contracts/bu002-production-routing-20261207.json').read_text())
    item=next(x for x in contract['recovery_scope_after_approved_deployment'] if x['slug']==slug)
    src=Path.home()/'Library/Application Support/Sellemy/growth-recovery/jobs'/slug
    assert src.is_dir()
    original={f.name:hashlib.sha256(f.read_bytes()).hexdigest() for f in src.iterdir() if f.is_file()}
    shutil.copytree(src,gr.job_dir(slug))
    state=gr.load_job(slug)
    assert state['updated_at']==item['state_revision'] and state['status']=='FAILED'
    history=(gr.job_dir(slug)/'history.jsonl').read_bytes()
    draft=gr.read_artifact(slug,'payload.json')
    case=item['prepared_owner_case'];gr.write_artifact(slug,'owner-quality-case.json',case)
    gr.reopen_writer_failed_after_owner_remediation(slug,reason=case['owner_analysis']['reason'],verified_revision='independent-isolated-audit')
    if slug=='shaving-gel':
        gr.request_product_verification(slug,gr.read_artifact(slug,'evidence.json'),['p2'],case['owner_analysis']['reason'])
    assert gr._retry_role(gr.load_job(slug))=='product'
    assert rs._inspect(slug,cache_only=True)['action']=='product'
    assert gr.read_artifact(slug,'payload.json')==draft
    assert (gr.job_dir(slug)/'history.jsonl').read_bytes().startswith(history)
    assert original=={f.name:hashlib.sha256(f.read_bytes()).hexdigest() for f in src.iterdir() if f.is_file()}


@pytest.mark.parametrize('fault',['identity_fail','identity_unknown','same_bytes','http','content_type','foreign_host','success'])
def test_image_pipeline_exact_manifest_and_actual_bytes(isolated,fault):
    import product_image_audit as ia
    from PIL import Image
    slug,p,e=new_job()
    products=[{**x,'image_url':f'https://m.media-amazon.com/images/I/audit{i}.png'} for i,x in enumerate(e['products'])]
    if fault=='foreign_host':products[2]['image_url']='https://untrusted.example/audit.png'
    responses={}
    first=None
    for i,prod in enumerate(products):
        rng=random.Random(i+180)
        im=Image.new('RGB',(64,64))
        im.putdata([(rng.randrange(256),rng.randrange(256),rng.randrange(256)) for _ in range(4096)])
        out=io.BytesIO();im.save(out,format='PNG')
        raw=out.getvalue()
        if i==0:first=raw
        if i==2 and fault=='same_bytes':raw=first
        responses[prod['image_url']]=Mock(status_code=503 if i==2 and fault=='http' else 200,
            headers={'content-type':'text/html' if i==2 and fault=='content_type' else 'image/png'},content=raw)
    def visual(cmd,**kw):
        assert cmd.count('--image')==6
        verdict='FAIL' if fault=='identity_fail' else 'UNKNOWN' if fault=='identity_unknown' else 'PASS'
        Path(cmd[cmd.index('--output-last-message')+1]).write_text(json.dumps({'identities':[
            {'ref':row['ref'],'verdict':verdict if i==2 else 'PASS','reason':'specific fixture model observation'} for i,row in enumerate(products)],'pairs':[]}))
        return Mock(returncode=0,stderr='')
    with patch('requests.get',side_effect=lambda url,**kw:responses[url]) as get,patch('api_role_binding.require_codex_settings',return_value=('fixture','low')),patch('core_codex_environment.prepare',return_value=(None,{},[])),patch('core_codex_environment.command_with_policy',side_effect=lambda cmd,policy:cmd),patch('subprocess.run',side_effect=visual) as model:
        receipt=ia.audit_remote_product_images(products,resolve_similar=True)
    assert ia.valid_image_receipt(receipt,products) is (fault=='success')
    if fault=='success':
        assert model.call_count==1 and get.call_count==6
        assert all(row['sha256']==hashlib.sha256(responses[prod['image_url']].content).hexdigest() for row,prod in zip(receipt['images'],products))
        changed=copy.deepcopy(products);changed[2]['asin']='B0AUDIT099'
        assert not ia.valid_image_receipt(receipt,changed)
    elif fault in {'identity_fail','identity_unknown'}:
        assert model.call_count==1
        assert receipt['status']==('FAIL' if fault=='identity_fail' else 'REVIEW_REQUIRED')
    else:
        model.assert_not_called()
        assert receipt['status']=='FAIL'


@pytest.mark.parametrize('stage',['planner','writer'])
@pytest.mark.parametrize('escalate',[False,True])
def test_api_zero_actual_normal_router_config_no_api_call(isolated,monkeypatch,stage,escalate):
    import responses_provider as rp
    import normal_provider_routing as nr
    for key in ('SELLEMY_'+stage.upper()+'_API_WEIGHT','SELLEMY_'+stage.upper()+'_CODEX_WEIGHT'):
        monkeypatch.delenv(key,raising=False)
    assert nr.get_route(stage)['api_weight']==0
    schema={'type':'object','properties':{'ok':{'type':'boolean'}},'required':['ok']}
    local=Mock(return_value=({'ok':True},{'fallback_used':False,('planning' if stage=='planner' else 'writer')+'_provider_used':'codex'}))
    with patch.object(rp,'generate',side_effect=AssertionError('API path forbidden')) as api:
        value,receipt=rp.route(stage,schema,'offline fixture',local,escalate=escalate)
        assert value=={'ok':True}
        assert receipt['route_weights']=={'api':0.0,'codex':100.0}
        assert receipt['route_selected']=='codex'
        api.assert_not_called()
        local.assert_called_once()


def test_actual_scheduler_same_minute_concurrent_claim_only_one(isolated):
    from concurrent.futures import ThreadPoolExecutor
    tmp,repo=isolated
    now=datetime.now(ZoneInfo('Asia/Tokyo')).replace(hour=0,minute=0,second=0,microsecond=0)
    def admit(_):
        return ap.AdaptivePublishController(repo).admit_scheduled(now)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results=list(pool.map(admit,range(8)))
    assert sum(x['allowed'] for x in results)==1
    c=ap.AdaptivePublishController(repo)
    rows=[json.loads(x) for x in c.admissions_path.read_text().splitlines()]
    assert len(rows)==1


def test_diagnostic_only_text_lengths_do_not_trigger_writer_return(isolated):
    from renderer import render_article
    from qa import run_qa
    from qa_return import writer_feedback
    from quality_fixtures import independent
    slug,p,e=new_job()
    p={**p,'summary':'読書台を用途に合わせて選べます。','how_to_choose':''}
    a=independent(e,p)
    qa=run_qa(render_article(p,e),p,e,acceptance=a,image_audit=gr.read_artifact(slug,'product-image-audit.json'),require_product_image_audit=True)
    assert qa['summary_in_range'] is False and qa['how_to_choose_in_range'] is False
    assert qa['overall_pass'] is True
    clean=writer_feedback({'qa_failures':{k:v for k,v in qa.items() if isinstance(v,bool) and not v}})
    assert 'summary_in_range' not in str(clean) and 'how_to_choose_in_range' not in str(clean)
