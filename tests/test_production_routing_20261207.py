"""Regression of the exact CEO-directed ordinary-production routing repairs."""
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from unittest.mock import patch, Mock
from zoneinfo import ZoneInfo
import json
import pytest

import adaptive_publish as ap
import candidate_first as cf
import eyecatch_router as er
import eyecatch_visual_qa
import growth_recovery as gr
import growth_role_business as b
import role_stage_exec as rs
import role_execution_writer as rw
import role_execution_publish as pub
import product_image_audit as ia
from quality_fixtures import accepted_fixture
from test_candidate_first_20261201 import product, TOPIC, grouped, planned_materialize, evidence

ROOT=Path(__file__).resolve().parents[1]

@pytest.mark.parametrize('remaining',[0,20,100])
def test_zero_api_even_at_reserve(remaining):
    c={'mode':'weighted_random','codex_share':100,'api_share':0,'codex_reserve_percent':20}
    assert er._choose_route(c,{'remaining_percent':remaining})[0]=='codex'

def test_only_rejected_product_and_its_slot_change():
    rows=[product(i,('soft' if i in (3,4,7) else 'firm'),100*i) for i in range(1,9)]
    t,six,selection=planned_materialize(rows,grouped(rows))
    old=evidence(t,six,selection)
    replacement=grouped(rows,indexes=((6,3),(4,5)))
    with patch('planning_runtime.plan_candidate_groups',return_value=(replacement,{})):
        final,new,sel=cf.materialize_replacement(t,rows,old,{six[2]['asin']})
    assert [p['asin'] for p in new]==[six[0]['asin'],six[1]['asin'],rows[6]['asin'],*[p['asin'] for p in six[3:]]]
    assert final['comparison_axes']==t['comparison_axes']
    for i in (0,1,3,4,5):
        for key in ('asin','amazon_title','sources','image_url'):
            assert new[i][key]==old['products'][i][key]
    changed=deepcopy(replacement);changed['groups'][0]['label']='new valid grouping'
    with patch('planning_runtime.plan_candidate_groups',return_value=(changed,{})):
        final,new,sel=cf.materialize_replacement(t,rows,old,{six[2]['asin']})
    assert final['comparison_axes'][1]['label']=='new valid grouping'
    cf.validate_group_evidence(final['comparison_axes'],sel,new)


def controller(tmp_path):
    conf=json.loads((ROOT/'config/adaptive_publish.json').read_text())
    conf.update(initial_target_per_day=4)
    conf.pop('target_seed_per_day',None);conf.pop('target_seed_feedback_count',None)
    path=tmp_path/'conf.json';path.write_text(json.dumps(conf))
    return ap.AdaptivePublishController(ROOT,state_dir=tmp_path,config_path=path)

def test_green_count_distinct_same_day_excludes_recovery(tmp_path):
    c=controller(tmp_path)
    for slug,h,source in [('a','v1','runtime'),('a','v2','runtime'),('b','v1','legacy_repair')]:
        c.record_ceo_review_arrival(slug,h,source=source)
    assert c.current_state()['green_streak']==1
    assert c.current_state()['target_per_day']==4

def test_elapsed_slot_recomposes_only_once(tmp_path):
    c=controller(tmp_path);z=ZoneInfo('Asia/Tokyo')
    start=datetime(2026,12,7,0,0,tzinfo=z)
    assert c.admit_scheduled(start)['allowed']
    now=start.replace(hour=6,minute=10)
    c.admit_scheduled(now)
    plan=json.loads(c.recovery_schedule_path.read_text())
    assert '06:00' in plan['reconciled_missed_slots']
    assert plan['next_slot']>='06:10'
    c.admit_scheduled(now)
    assert json.loads(c.recovery_schedule_path.read_text())==plan

def job(monkeypatch,tmp_path):
    monkeypatch.setattr(gr,'JOBS_ROOT',tmp_path/'jobs')
    monkeypatch.setattr(gr,'STATE_ROOT',tmp_path)
    monkeypatch.setattr(gr,'EVENTS_PATH',tmp_path/'events.jsonl')
    monkeypatch.setenv('SELLEMY_REQUIRE_PRODUCT_IMAGE_AUDIT','1')
    p,e,a=accepted_fixture();slug=p['slug']
    for name,item in {'state':{'schema_version':1,'slug':slug,'source':'runtime','status':'ACTIVE','current_stage':'WRITER_PENDING','created_at':gr.utcnow().isoformat(),'updated_at':gr.utcnow().isoformat(),'next_retry_at':None},
                     'topic':{'slug':slug,'candidate_first':True},'evidence':e,'payload':p,'editorial-plan':{'test':True}}.items():
        gr.write_artifact(slug,name+'.json',item)
    return slug,p,e

def pass_images(products):
    rows=[{'ref':p['ref'],'asin':p['asin'],'url':ia.canonical_image_url(p['image_url']),
           'sha256':str(i)*64,'dhash':(0xffff << (i*8)) & ((1<<64)-1)} for i,p in enumerate(products)]
    return {'status':'PASS','manifest_sha256':ia.image_manifest(products),'images':rows,
            'issues':[],'hard_fail_pairs':[],'suspect_pairs':[],'visual_checks':[],
            'identity_checks':[{'ref':r['ref'],'sha256':r['sha256'],'verdict':'PASS','reason':'verified fixture'} for r in rows]}

def test_image_preflight_and_receipt_reuse(monkeypatch,tmp_path):
    slug,p,e=job(monkeypatch,tmp_path)
    assert rs._inspect(slug,cache_only=True)['action']=='product'
    with patch.object(b,'product_issues',return_value=[]),patch.object(ia,'audit_remote_product_images',return_value=pass_images(e['products'])) as audit:
        b.ensure_product_images(slug);b.ensure_product_images(slug)
    assert audit.call_count==1
    assert rs._inspect(slug,cache_only=True)['action']=='writer'
    gr.write_artifact(slug,'qa.json',{'product_image_audit_pass':False,'semantic_acceptance_pass':True})
    assert rs._inspect(slug,cache_only=True)['action']=='reviewer'
    changed=deepcopy(e);changed['products'][0]['image_url']+='?new=1'
    assert not ia.valid_image_receipt(gr.read_artifact(slug,'product-image-audit.json'),changed['products'])

def test_image_network_failure_returns_product_not_writer(monkeypatch,tmp_path):
    slug,p,e=job(monkeypatch,tmp_path)
    failed={'status':'FAIL','issues':['p2: missing image URL or image bytes','p2: invalid image HTTP response (503)']}
    with patch.object(b,'product_issues',return_value=[]),patch.object(ia,'audit_remote_product_images',return_value=failed),patch.object(b,'fetch_amazon_item_source',return_value=None):
        with pytest.raises(b.GrowthRuntimeError,match='retry Product'):
            b.ensure_product_images(slug)
    state=gr.load_job(slug)
    assert state['provider_retry']['role']=='product'
    assert state.get('consecutive_quality_failures',0)==0
    assert gr.read_artifact(slug,'product-image-audit.json')==failed
    assert rs._inspect(slug,cache_only=True)['action']=='product'

def test_writer_product_blocked_does_not_increment_writer_quality(monkeypatch,tmp_path):
    slug,p,e=job(monkeypatch,tmp_path)
    gr.write_artifact(slug,'product-image-audit.json',pass_images(e['products']))
    with patch('comparison_acceptance.product_issues',return_value=[]),patch('editorial_plan.build_editorial_plan',return_value={}),patch('writer_runtime.invoke_writer',return_value=({'status':'BLOCKED','needs_product_reselection':True,'reasons':['p2 is wrong type']},{})),patch.object(rw,'record_execution'):
        with pytest.raises(b.GrowthRuntimeError,match='Product/Evidence verification'):
            rw.writer(slug)
    assert gr.read_artifact(slug,'product-qa-remediation.json')['writer_refs']==['p2']
    assert gr.load_job(slug).get('consecutive_quality_failures',0)==0
    assert rs._inspect(slug,cache_only=True)['action']=='product'
    assert gr.read_artifact(slug,'payload.json')==p

def test_diagnostic_failures_not_writer_instructions():
    feedback=b._gate_feedback([],{'lead_in_range':False,'summary_in_range':False,'how_to_choose_in_range':False,'distinct_openings_endings_pass':False})
    assert feedback['qa_failures']=={'lead_in_range':False}

def test_zero_api_never_falls_back_even_when_enabled(tmp_path):
    c={'mode':'weighted_random','codex_share':100,'api_share':0,'codex_reserve_percent':20,
       'api_fallback_on_codex_failure':True,'codex_fallback_on_api_failure':True}
    with patch.object(er,'_existing_valid',return_value=None),patch.object(er,'_load_config',return_value=c),patch.object(er,'_latest_codex_rate_limit',return_value={'remaining_percent':0}),patch.object(er,'ensure_codex_eyecatch',side_effect=RuntimeError('usage limit reached')),patch.object(er,'_generate_api') as api:
        with pytest.raises(er.EyecatchRoutingError):
            er.ensure_routed_eyecatch(slug='test',title='test',category='dailygoods',evidence={},payload={})
    api.assert_not_called()

def test_shared_cooldown_does_not_block_other_roles(monkeypatch,tmp_path):
    slug,p,e=job(monkeypatch,tmp_path)
    stamp=gr.utcnow().isoformat()
    base={'schema_version':1,'created_at':stamp,'updated_at':stamp,'next_retry_at':None}
    gr.write_artifact(slug,'state.json',{**gr.load_job(slug),**base})
    for name,stage in [('designer-a','EYECATCH_PENDING'),('designer-b','EYECATCH_PENDING')]:
        gr.write_artifact(name,'state.json',{**base,'slug':name,'status':'ACTIVE','current_stage':stage,'source':'runtime'})
    gr.mark_failure('designer-a',stage='eyecatch',failure_class='runtime_infrastructure',failure_code='EYECATCH_GENERATION_FAILED',reason='OpenAI API key unavailable',role='designer')
    row=gr.load_job('designer-a')
    assert row['provider_retry']['role']=='designer'
    assert (datetime.fromisoformat(row['next_retry_at'])-datetime.fromisoformat(row['provider_retry']['failed_at'])).total_seconds()==300
    assert gr.eligible_job(lane='production')['slug']==slug
    assert gr.load_job('designer-b').get('consecutive_quality_failures',0)==0

def test_new_slot_admitted_over_recovery_and_recovery_runs_outside_slot():
    import growth_runtime as rt
    queued={'slug':'existing','status':'ACTIVE','current_stage':'WRITER_PENDING'}
    for allowed in (True,False):
        calls=[]
        def role(name,slug='',**kwargs):
            calls.append((name,slug))
            if name=='ceo_reconcile': return {}
            if name=='recovery': return {}
            if name=='state_queue': return {'eligible':queued,'unfinished':[queued]}
            if name=='scheduler':
                op=kwargs['request']['operation']
                if op=='admit_scheduled':return {'allowed':allowed,'slot':'10:00'}
                return {'publish_paused':False,'target_per_day':4}
            if name=='planning':return {'candidates':[{'slug':'new'}],'provider':None}
            if name=='fresh_create':return {'slug':'new'}
            if name=='planning_commit':return {}
            raise AssertionError(name)
        def finish(slug,result,**kwargs):
            result['status']='awaiting_coo_final_review'
            return None
        with patch.object(rt,'require_publishing_enabled'),patch.object(rt,'execute_role',side_effect=role),patch.object(rt,'_execute_job',side_effect=finish) as execute:
            rt.run(publish=True,scheduled=True,lane='production',report_path=None)
        assert execute.call_args.args[0]==('new' if allowed else 'existing')
        assert ('planning','') in calls if allowed else ('planning','') not in calls

def test_fresh_failure_preserves_exact_error(monkeypatch,tmp_path):
    monkeypatch.setattr(gr,'STATE_ROOT',tmp_path)
    err=b.ProductSelectionError('no valid same-topic six')
    err.viability_probes=[{'slug':'test','error':str(err),'candidate_asins':['A']}]
    with patch.object(b,'_git',return_value='sha'),patch('analytics_feedback.load_feedback',return_value={}),patch.object(b,'select_viable_topic',side_effect=err):
        with pytest.raises(b.ProductSelectionError):
            rs._create_job(cache_only=True,candidates=[{'slug':'test','query':'test query','product_theme':'test'}],provider=None,admission=None)
    receipt=json.loads((tmp_path/'fresh-topic-attempts.jsonl').read_text().splitlines()[-1])
    assert receipt['error']==str(err) and receipt['query']=='test query'
    assert receipt['viability_probes'][0]['candidate_asins']==['A']

def test_rework_rejects_contradictory_or_unbound_receipts():
    _,e,_=accepted_fixture()
    r=pass_images(e['products'])
    assert ia.valid_image_receipt(r,e['products'])
    for mutation in (
        lambda v:v.update(issues=['p1 wrong product']),
        lambda v:v.update(hard_fail_pairs=[{'left':'p1','right':'p2'}]),
        lambda v:v['images'][1].update(sha256=v['images'][0]['sha256']),
        lambda v:v['identity_checks'][1].update(verdict='UNKNOWN'),
        lambda v:v['identity_checks'][1].update(sha256='a'*64),
        lambda v:v['identity_checks'].pop(),
        lambda v:v['images'][1].update(dhash=v['images'][0]['dhash']),
    ):
        changed=deepcopy(r);mutation(changed)
        assert not ia.valid_image_receipt(changed,e['products'])
    changed=deepcopy(e['products']);changed[0]['amazon_title']+=' other variant'
    assert not ia.valid_image_receipt(r,changed)

@pytest.mark.parametrize('verdict',['PASS','FAIL','UNKNOWN'])
def test_rework_all_six_images_go_to_actual_visual_boundary(verdict):
    import random,io
    from PIL import Image
    _,e,_=accepted_fixture()
    products=[{**p,'image_url':f'https://m.media-amazon.com/images/{i}.png'} for i,p in enumerate(e['products'])]
    responses=[]
    for i in range(6):
        rng=random.Random(i);im=Image.new('RGB',(64,64))
        im.putdata([(rng.randrange(256),rng.randrange(256),rng.randrange(256)) for _ in range(4096)])
        buf=io.BytesIO();im.save(buf,format='PNG')
        responses.append(Mock(status_code=200,headers={'content-type':'image/png'},content=buf.getvalue()))
    def boundary(cmd,**kwargs):
        assert cmd.count('--image')==6
        assert all(Path(cmd[i+1]).is_file() for i,x in enumerate(cmd) if x=='--image')
        assert 'EACH actual image' in kwargs['input']
        assert all(p['asin'] in kwargs['input'] for p in products)
        out=Path(cmd[cmd.index('--output-last-message')+1])
        out.write_text(json.dumps({'identities':[{'ref':p['ref'],'verdict':verdict,'reason':'mock independent visual finding'} for p in products],'pairs':[]}))
        return Mock(returncode=0,stderr='')
    with patch('requests.get',side_effect=responses),patch('api_role_binding.require_codex_settings',return_value=('mock','low')),patch('core_codex_environment.prepare',return_value=(None,{},[])),patch('core_codex_environment.command_with_policy',side_effect=lambda cmd,policy:cmd),patch('subprocess.run',side_effect=boundary) as call:
        r=ia.audit_remote_product_images(products,resolve_similar=True)
    assert call.call_count==1 and r['suspect_pairs']==[]
    assert r['status']=={'PASS':'PASS','FAIL':'FAIL','UNKNOWN':'REVIEW_REQUIRED'}[verdict]
    assert ia.valid_image_receipt(r,products)==(verdict=='PASS')

def test_rework_invalid_product_old_pass_and_hold_never_reopens(monkeypatch,tmp_path):
    from comparison_acceptance import product_issues
    slug,p,e=job(monkeypatch,tmp_path)
    gr.write_artifact(slug,'qa-certification.json',{'passed':True})
    gr.request_product_verification(slug,e,['p2'],'disputed p2')
    assert gr.read_artifact(slug,'qa-certification.json')=={}
    assert 'product_acceptance' not in gr.read_artifact(slug,'evidence.json')
    assert rs._inspect(slug,cache_only=True)['action']=='product'
    # No exact product proven invalid: hold for Owner, never recycle the old acceptance.
    with patch.object(b,'independent_review',return_value={'review':{'products':[{'ref':'p2','topic_fit':True}]}}),patch('comparison_acceptance.machine_pair_screen',return_value=[]):
        with pytest.raises(b.GrowthRuntimeError,match='unresolved Product QA conflict'):
            b._verify_writer_product_return(slug,gr.read_artifact(slug,'product-qa-remediation.json'))
    assert gr.load_job(slug)['current_stage']=='PRODUCT_HOLD'
    with patch('semantic_review.independent_review') as call:
        assert rs._recheck_one_product_hold()['status']=='NO_HOLD_TO_RECHECK'
        call.assert_not_called()
    assert gr.load_job(slug)['current_stage']=='PRODUCT_HOLD'

def test_rework_safety_blocker_never_erased(monkeypatch,tmp_path):
    from comparison_acceptance import blocked
    slug,p,e=job(monkeypatch,tmp_path)
    gr.write_artifact(slug,'product-blocker.json',blocked(['safety: recalled item']))
    assert rs._inspect(slug,cache_only=True)['action']=='product'
    assert gr.read_artifact(slug,'product-blocker.json')['needs_product_reselection'] is True

def test_rework_qa_evaluator_exception_is_reviewer_cooldown(monkeypatch,tmp_path):
    slug,p,e=job(monkeypatch,tmp_path)
    gr.write_artifact(slug,'product-image-audit.json',pass_images(e['products']))
    before=gr.load_job(slug).get('consecutive_quality_failures',0)
    with patch('semantic_review.independent_review',return_value=accepted_fixture()[2]),patch('recovery_provider_policy.active_policy',return_value={}),patch.object(rw,'evaluate_candidate',side_effect=OSError('disk unavailable')):
        with pytest.raises(b.GrowthRuntimeError,match='QA evaluator unavailable'):
            rw.reviewer(slug,{})
    row=gr.load_job(slug)
    assert row['provider_retry']['role']=='reviewer'
    assert row.get('consecutive_quality_failures',0)==before
    assert row.get('last_failure_class')=='runtime_infrastructure'
    assert gr._retry_role(row)=='reviewer'
    assert rs._inspect(slug,cache_only=True)['action']=='reviewer'
    assert gr.read_artifact(slug,'payload.json')==p

def test_rework_saved_writer_draft_restarts_reviewer_not_writer(monkeypatch,tmp_path):
    from comparison_acceptance import digest,evidence_content
    slug,p,e=job(monkeypatch,tmp_path)
    gr.write_artifact(slug,'product-image-audit.json',pass_images(e['products']))
    marker={'payload_sha256':digest(p),'evidence_sha256':digest(evidence_content(e)),'metadata':{'session_id':'test'}}
    gr.write_artifact(slug,'gate-feedback.json',{'review_resume':marker})
    assert gr._retry_role(gr.load_job(slug))=='reviewer'
    assert rs._inspect(slug,cache_only=True)['review_metadata']==marker['metadata']
    changed=deepcopy(p);changed['lead']+=' changed'
    gr.write_artifact(slug,'payload.json',changed)
    assert rs._inspect(slug,cache_only=True)['action']=='writer'

def test_rework_missing_image_is_not_shared_provider_cooldown(monkeypatch,tmp_path):
    slug,p,e=job(monkeypatch,tmp_path)
    e['products'][1]['image_url']='';gr.write_artifact(slug,'evidence.json',e)
    failure={'status':'FAIL','issues':['p2: missing image URL','p2: missing image URL or image bytes']}
    with patch.object(ia,'audit_remote_product_images',return_value=failure),patch.object(b,'fetch_amazon_item_source',return_value=None) as fetch:
        b.ensure_product_images(slug)
    fetch.assert_called_once()
    assert not gr.load_job(slug).get('provider_retry')
    assert gr.read_artifact(slug,'product-qa-remediation.json')['needs_remediation_asins']==[e['products'][1]['asin']]
    assert rs._inspect(slug,cache_only=True)['action']=='product'

def test_rework_price_refresh_same_day_not_rewrite_other_slots():
    from datetime import timezone
    rows=[product(i,'small',100*i) for i in range(1,11)]
    plan=grouped(rows,mode='price',ids=('price_lower','price_higher'),labels=('low','high'),indexes=((2,3),(8,9)))
    t,six,sel=planned_materialize(rows,plan);old=evidence(t,six,sel)
    plan2=grouped(rows,mode='price',ids=('price_lower','price_higher'),labels=('low','high'),indexes=((2,4),(8,9)))
    stamp=datetime.now(timezone.utc).isoformat()
    def refresh(p): return {'candidate_price_observed_at':stamp,'candidate_price_source':'amazon_jp_listing','observed_price':p['observed_price']}
    with patch('planning_runtime.plan_candidate_groups',return_value=(plan2,{})):
        final,new,s=cf.materialize_replacement(t,rows,old,{six[3]['asin']},refresh_price=refresh)
    assert final['comparison_axes']==t['comparison_axes']
    assert [p['asin'] for p in new]==[p['asin'] for p in six[:3]]+[rows[4]['asin']]+[p['asin'] for p in six[4:]]
    assert len({p['candidate_price_observed_at'] for p in new[2:]})==1
    cf.validate_group_evidence(final['comparison_axes'],s,new)
    with patch('planning_runtime.plan_candidate_groups',return_value=(plan2,{})):
        with pytest.raises(RuntimeError,match='price source unavailable'):
            cf.materialize_replacement(t,rows,old,{six[3]['asin']},refresh_price=lambda p:None)

def test_rework_abandoned_claim_compensation_and_live_job_not_duplicated(monkeypatch,tmp_path):
    monkeypatch.setattr(gr,'JOBS_ROOT',tmp_path/'jobs')
    c=controller(tmp_path);z=ZoneInfo('Asia/Tokyo')
    d=datetime(2026,12,7,0,0,tzinfo=z)
    a=c.admit_scheduled(d)
    gr.write_artifact('in-progress','scheduled-admission.json',a['receipt'])
    gr.write_artifact('in-progress','state.json',{'slug':'in-progress','status':'ACTIVE','current_stage':'WRITER_PENDING'})
    assert not c._abandoned_claims(d.date().isoformat(),d.replace(hour=1),[a['receipt']],set())
    gr.write_artifact('in-progress','state.json',{'slug':'in-progress','status':'FAILED','current_stage':'WRITER_FAILED'})
    c.admit_scheduled(d.replace(hour=1))
    plan=json.loads(c.recovery_schedule_path.read_text())
    assert '00:00' in plan['reconciled_missed_slots']
    assert plan['remaining_needed']==4
    c.admit_scheduled(d.replace(hour=1))
    assert json.loads(c.recovery_schedule_path.read_text())==plan
    # Last slot was claimed, but the process crashed before writing any job.
    assert c._abandoned_claims(d.date().isoformat(),d.replace(hour=23),[a['receipt']],set())==['00:00']

def test_rework_green_and_daily_count_use_same_source(monkeypatch,tmp_path):
    monkeypatch.setattr(gr,'JOBS_ROOT',tmp_path/'jobs')
    c=controller(tmp_path);z=ZoneInfo('Asia/Tokyo')
    for slug,source in [('old','legacy_repair'),('rebuilt','ceo_review_full_rebuild'),('fresh','runtime')]:
        gr.write_artifact(slug,'state.json',{'source':source})
        c.record_ceo_review_arrival(slug,'a')
        c.record_ceo_review_arrival(slug,'b')
    c.record_ceo_review_arrival('orphan','v1')
    assert c.current_state()['green_streak']==1
    assert c._produced_articles_for_local_date(datetime.now(z).date(),z)=={'fresh'}

def test_rework_fresh_technical_failure_retains_same_job_and_candidates(monkeypatch,tmp_path):
    from fresh_review_count import POLICY
    from discovery_adapters import AmazonSearchUnavailable
    monkeypatch.setattr(gr,'STATE_ROOT',tmp_path)
    monkeypatch.setattr(gr,'JOBS_ROOT',tmp_path/'jobs')
    monkeypatch.setattr(gr,'EVENTS_PATH',tmp_path/'events.jsonl')
    topic={**TOPIC,'candidate_first':True}
    candidate=product(1,'soft',100)
    # First search completed, next query raises. The real FreshReviewPool saves the first result.
    with patch.object(b,'_git',return_value='sha'),patch('analytics_feedback.load_feedback',return_value={}),patch('growth_role_business.rank_candidates',side_effect=lambda x,y:x),patch.object(b,'discover_products',side_effect=[[candidate],AmazonSearchUnavailable('search unavailable')]):
        receipt=rs._create_job(cache_only=False,candidates=[topic],provider=None,admission=None)
    slug=topic['slug'];assert receipt['slug']==slug and receipt['deferred']
    row=gr.load_job(slug);assert row['provider_retry']['role']=='product'
    progress=gr.read_artifact(slug,'product-search-progress.json')
    assert progress['done_queries']==[topic['product_theme']]
    assert progress['raw_candidates'][0]['asin']==candidate['asin']
    assert gr.read_artifact(slug,'topic.json')['review_count_policy']==POLICY
    assert rs._inspect(slug,cache_only=False)['action']=='product'
    # Resumed pool should not fetch the first query again.
    from fresh_review_count import FreshReviewPool
    search=Mock(return_value=[])
    f=FreshReviewPool(topic,search=search,verify=lambda p,**k:p,verify_unrated=lambda p:p,dedupe=lambda x:(x,[]),
                      prior=progress['candidates'],saved=progress)
    f.fill()
    assert topic['product_theme'] not in [call.args[0]['query'] for call in search.call_args_list]
    assert candidate['asin'] in f.raw


def test_rework_green_missing_source_uses_binding_at_arrival(monkeypatch,tmp_path):
    monkeypatch.setattr(gr,'JOBS_ROOT',tmp_path/'jobs')
    slug='converted';gr.write_artifact(slug,'state.json',{'source':'legacy_repair'})
    history=[{'at':'2026-12-01T00:00:00+00:00','event':'JOB_CREATED','detail':{'source':'runtime'}},{'at':'2026-12-03T00:00:00+00:00','event':'LEGACY_THEME_ONLY_SOURCE_BOUND'}]
    gr.write_artifact(slug,'history.jsonl','\n'.join(json.dumps(e) for e in history)+'\n')
    row={'slug':slug,'evaluation_basis':'ceo_review_arrival','evaluated_at':'2026-12-02T00:00:00+00:00'}
    assert ap.AdaptivePublishController._review_is_new(row)
    assert not ap.AdaptivePublishController._review_is_new({**row,'evaluated_at':'2026-12-04T00:00:00+00:00'})


def test_rework_malformed_editorial_response_is_technical():
    from independent_quality_gate import issue_receipts,QualityGateError
    p,e,a=accepted_fixture()
    with pytest.raises(QualityGateError) as exc:
        issue_receipts(p,e,a,judge=lambda prompt:{'verdict':'invalid'})
    assert exc.value.gate=='reviewer_runtime'

def test_rerework_real_image_repair_then_review_without_writer(monkeypatch,tmp_path):
    from quality_fixtures import independent
    from comparison_acceptance import digest,evidence_content
    slug,p,e=job(monkeypatch,tmp_path)
    gr.write_artifact(slug,'gate-feedback.json',{'review_resume':{
        'payload_sha256':digest(p),'evidence_sha256':digest(evidence_content(e)),
        'metadata':{'session_id':'preserved'}}})
    newurl='https://m.media-amazon.com/images/I/repaired.jpg'
    failure={'status':'FAIL','issues':['p2: invalid image HTTP response (404)']}
    def audit(products,**kw):
        return pass_images(products) if products[1]['image_url']==newurl else failure
    with patch.object(ia,'audit_remote_product_images',side_effect=audit),patch.object(b,'fetch_amazon_item_source',return_value={'verified':True,'image_url':newurl}),patch.object(b,'independent_review',side_effect=independent),patch('editorial_plan.build_editorial_plan',return_value={'test':True}):
        b.ensure_product_images(slug)
    assert gr.read_artifact(slug,'payload.json')==p
    after=gr.read_artifact(slug,'evidence.json')
    assert after['products'][1]['image_url']==newurl
    assert rs._inspect(slug,cache_only=True)['action']=='reviewer'
    assert gr._retry_role(gr.load_job(slug))=='reviewer'
    assert gr.reviewer_resume(slug)['metadata']=={'session_id':'preserved'}
    # Genuine prose changes invalidate the resume receipt.
    gr.write_artifact(slug,'payload.json',{**p,'lead':p['lead']+' changed'})
    assert rs._inspect(slug,cache_only=True)['action']=='writer'


def test_rerework_product_model_output_failure_has_five_minute_shared_cooldown(monkeypatch,tmp_path):
    from responses_provider import ResponsesError
    slug,p,e=job(monkeypatch,tmp_path)
    gr.request_product_verification(slug,e,['p2'],'p2 wrong type')
    with patch.object(b,'independent_review',side_effect=ResponsesError('invalid final response',kind='output')),patch('comparison_acceptance.machine_pair_screen',return_value=[]):
        with pytest.raises(ResponsesError):
            b._verify_writer_product_return(slug,gr.read_artifact(slug,'product-qa-remediation.json'))
    state=gr.load_job(slug)
    assert state['provider_retry']['role']=='product'
    assert (datetime.fromisoformat(state['next_retry_at'])-datetime.fromisoformat(state['provider_retry']['failed_at'])).total_seconds()==300
    assert state.get('consecutive_quality_failures',0)==0
    other='other-product'
    gr.create_job(topic={'slug':other,'category':'dailygoods'},evidence={},selection={},planning_provider={},viability_probes=[])
    gr.write_artifact(other,'product-blocker.json',{'needs_product_reselection':True})
    assert gr.defer_if_provider_waiting(other,'product')
    assert not gr.defer_if_provider_waiting(other,'writer')


def test_rerework_interrupted_top_tier_finishes_remaining_six(monkeypatch,tmp_path):
    from fresh_review_count import FreshReviewPool
    from test_candidate_first_20261201 import dedupe
    rows=[product(i,'feature',100*i) for i in range(1,13)]
    slug='pool-checkpoint'
    snapshot={}
    def save(pool,raw,done,excluded,trace):
        gr.write_artifact(slug,'product-search-progress.json',{'candidates':pool,'raw_candidates':list(raw.values()),
                          'done_queries':sorted(done),'excluded_asins':sorted(excluded),'discovery_trace':trace})
    attempted=[]
    def verify(p,**kw):
        attempted.append(p['asin'])
        if len(attempted)==7:raise OSError('network interrupted')
        return p
    f=FreshReviewPool(TOPIC,search=Mock(return_value=rows),verify=verify,verify_unrated=lambda x:x,dedupe=dedupe,checkpoint=save)
    with pytest.raises(OSError):f.fill()
    snapshot=gr.read_artifact(slug,'product-search-progress.json')
    assert len(snapshot['candidates'])==6
    assert snapshot['discovery_trace']['verification_complete'] is False
    assert attempted[-1] not in snapshot['discovery_trace']['examined_asins']
    search=Mock(side_effect=AssertionError('must reuse saved search'))
    verify=Mock(side_effect=lambda p,**_:p)
    resumed=FreshReviewPool(TOPIC,search=search,verify=verify,verify_unrated=lambda x:x,dedupe=dedupe,
                            prior=snapshot['candidates'],saved=snapshot,checkpoint=save)
    assert {p['asin'] for p in resumed.fill()}=={p['asin'] for p in rows}
    assert verify.call_count==6
    assert {c.args[0]['asin'] for c in verify.call_args_list}==set(attempted[-1:])|{p['asin'] for p in rows if p['asin'] not in attempted}
    search.assert_not_called()
    resumed.fill();assert verify.call_count==6


def test_rerework_old_completed_progress_without_evidence_not_erased(monkeypatch,tmp_path):
    slug='fresh-crash-test'
    gr.create_job(topic={**TOPIC,'slug':slug,'candidate_first':True},evidence={'slug':slug,'products':[]},
                  selection={},planning_provider={},viability_probes=[])
    rows=[product(i,'feature',100*i) for i in range(1,13)]
    gr.write_artifact(slug,'product-search-progress.json',{'candidates':rows,'complete':True})
    assert rs._inspect(slug,cache_only=False)['action']=='product'
    progress=gr.read_artifact(slug,'product-search-progress.json')
    assert progress['fresh_in_progress'] and not progress['complete']
    assert progress['candidates']==rows


@pytest.mark.parametrize('interrupted_at',['topic.json','evidence.json','product-blocker.json','viability-probes.json','finish'])
def test_rerework_fresh_commit_restart_at_each_boundary(monkeypatch,tmp_path,interrupted_at):
    from comparison_acceptance import product_issues
    p,e,a=accepted_fixture();slug=p['slug']
    topic={'slug':slug,'category':p['category'],'candidate_first':True,'comparison_axes':e['comparison_axes']}
    gr.create_job(topic=topic,evidence={'slug':slug,'products':[]},selection={},planning_provider={},viability_probes=[])
    pool=e['products']
    gr.write_artifact(slug,'product-search-progress.json',{'fresh_in_progress':True,'candidates':pool})
    actual=gr.write_artifact
    failed=False
    def save(s,name,v):
        nonlocal failed
        if (not failed and (name==interrupted_at or (interrupted_at=='finish' and name=='product-search-progress.json' and v.get('complete') is True))):
            failed=True;raise OSError('simulated crash at '+name)
        return actual(s,name,v)
    with patch.object(b,'write_artifact',side_effect=save),patch.object(gr,'write_artifact',side_effect=save):
        with pytest.raises(OSError):
            b.commit_fresh_product_selection(slug,topic=topic,evidence=e,selection=e.get('selection',{}),pool=pool,probes=[{'slug':slug}])
    assert gr.read_artifact(slug,'product-search-progress.json')['commit_pending']['pool']==pool
    assert rs._inspect(slug,cache_only=False)['action']=='product'
    # No Planner, image provider or Writer call is needed to complete an interrupted commit.
    with patch.object(b,'independent_review') as review,patch.object(b,'discover_products') as search:
        assert b.commit_fresh_product_selection(slug)
        review.assert_not_called();search.assert_not_called()
    assert not product_issues(gr.read_artifact(slug,'evidence.json'))
    assert gr.read_artifact(slug,'product-search-progress.json')['candidates']==pool
    assert gr.read_artifact(slug,'product-search-progress.json')['complete'] is True
    assert not gr.read_artifact(slug,'product-blocker.json',{})


def test_rerework_live_job_reservation_and_later_terminal_failure(monkeypatch,tmp_path):
    monkeypatch.setattr(gr,'JOBS_ROOT',tmp_path/'jobs')
    c=controller(tmp_path);z=ZoneInfo('Asia/Tokyo')
    d=datetime(2026,12,7,0,0,tzinfo=z)
    a=c.admit_scheduled(d)
    slug='active-slot'
    gr.write_artifact(slug,'scheduled-admission.json',a['receipt'])
    gr.write_artifact(slug,'state.json',{'slug':slug,'source':'runtime','status':'ACTIVE','current_stage':'WRITER_PENDING'})
    r=c.reschedule_after_failure(failed_slot='00:00',now=d.replace(minute=2))
    assert r['mode']=='in_progress' and not c.recovery_schedule_path.exists()
    c.admit_scheduled(d.replace(hour=7))
    plan=json.loads(c.recovery_schedule_path.read_text())
    assert plan['pending_count']==1 and plan['remaining_needed']==3
    assert len([x for x in plan['slots'] if x>='07:00'])==3
    assert '00:00' not in plan['reconciled_missed_slots']
    gr.write_artifact(slug,'state.json',{'slug':slug,'source':'runtime','status':'FAILED','current_stage':'WRITER_FAILED'})
    c.admit_scheduled(d.replace(hour=7,minute=1))
    plan=json.loads(c.recovery_schedule_path.read_text())
    assert plan['pending_count']==0 and plan['remaining_needed']==4
    assert '00:00' in plan['reconciled_missed_slots']

def test_rerework_image_repair_to_ceo_review_via_actual_role_dispatch(monkeypatch,tmp_path):
    """Use actual role entrypoint, QA validators and job persistence; mock external models/HTTP/CEO registry only."""
    import io,sys,contextlib,random
    from PIL import Image
    from quality_fixtures import independent
    from comparison_acceptance import digest,evidence_content
    from editorial_plan import build_editorial_plan
    from independent_quality_gate import require_receipts
    from qa_certification import require_certification
    import growth_runtime as runtime
    slug,p,e=job(monkeypatch,tmp_path)
    # Bind the fixture to trusted-host image endpoints; keep exact source identities.
    e={**e,'products':[{**x,'image_url':f'https://m.media-amazon.com/images/I/fixture{i}.png'} for i,x in enumerate(e['products'])]}
    e['product_acceptance']=independent(e)
    gr.write_artifact(slug,'evidence.json',e)
    gr.write_artifact(slug,'editorial-plan.json',build_editorial_plan(gr.read_artifact(slug,'topic.json'),e))
    gr.write_artifact(slug,'gate-feedback.json',{'review_resume':{
        'payload_sha256':digest(p),'evidence_sha256':digest(evidence_content(e)),'metadata':{'session_id':'fixture-only'}}})
    old=e['products'][1]['image_url']; new='https://m.media-amazon.com/images/I/repaired.png'
    responses={}
    for i,product in enumerate(e['products']):
        rng=random.Random(700+i)
        image=Image.new('RGB',(64,64))
        image.putdata([(rng.randrange(256),rng.randrange(256),rng.randrange(256)) for _ in range(4096)])
        buf=io.BytesIO();image.save(buf,format='PNG')
        responses[new if i==1 else product['image_url']]=Mock(status_code=200,headers={'content-type':'image/png'},content=buf.getvalue())
    responses[old]=Mock(status_code=404,headers={},content=b'')
    def visual_boundary(cmd,**kwargs):
        assert cmd.count('--image')==6
        path=Path(cmd[cmd.index('--output-last-message')+1])
        path.write_text(json.dumps({'identities':[{'ref':f'p{i}','verdict':'PASS','reason':'fixture visual observation'} for i in range(1,7)],'pairs':[]}))
        return Mock(returncode=0,stderr='')
    def judge(prompt):
        if 'Verify only this one article' in prompt:
            return {'verdict':'PASS','reason':'fixture model response','findings':[
                {'product_ref':x['ref'],'article_quote':x['description'],'verdict':'NO_CLAIM','evidence_quote':'','reason':'fixture output'} for x in p['products']]}
        if 'Evaluate this one article only' in prompt:
            return {'verdict':'PASS','reason':'fixture safety response','findings':[]}
        if 'Evaluate ONLY this one article' in prompt:
            return {'verdict':'PASS','reason':'fixture editorial response','quotes':[]}
        raise AssertionError('unexpected reviewer prompt')
    calls=[]
    def execute(role,slug='',cache_only=False,request=None):
        calls.append(role); assert len(calls)<12
        argv=['role_stage_exec.py','--role',role,'--slug',slug]
        if cache_only:argv.append('--cache-only')
        out=io.StringIO()
        with patch.object(sys,'argv',argv),patch.object(sys,'stdin',io.StringIO(json.dumps(request or {}))),contextlib.redirect_stdout(out):
            rs.main()
        reply=json.loads(out.getvalue().splitlines()[-1]);assert reply['ok']
        return reply.get('result') or {}
    with patch.object(runtime,'execute_role',side_effect=execute),patch('requests.get',side_effect=lambda url,**kw:responses[url]),patch.object(b,'fetch_amazon_item_source',return_value={'verified':True,'image_url':new}),patch.object(b,'independent_review',side_effect=independent),patch('semantic_review.independent_review',side_effect=lambda ev,payload=None,**kw:independent(ev,payload)),patch('independent_quality_gate._judge',side_effect=judge),patch('safety_recall.unsafe_products',return_value=([],[])),patch('api_role_binding.require_codex_settings',return_value=('mock','low')),patch('core_codex_environment.prepare',return_value=(None,{},[])),patch('core_codex_environment.command_with_policy',side_effect=lambda cmd,policy:cmd),patch('subprocess.run',side_effect=visual_boundary),patch('unified_article_review.reconcile_pending',return_value={'errors':[]}),patch.object(rw,'record_context_quality'),patch('writer_runtime.invoke_writer',side_effect=AssertionError('must not rewrite')) as writer:
        result={}
        runtime._execute_job(slug,result,cache_only=True,lane='production')
        writer.assert_not_called()
        assert result['status']=='awaiting_coo_final_review'
        assert calls==['inspect','product','inspect','reviewer','inspect']
        after=gr.read_artifact(slug,'evidence.json')
        assert after['products'][1]['image_url']==new
        assert gr.read_artifact(slug,'payload.json')==p
        qa=gr.read_artifact(slug,'qa.json');acceptance=gr.read_artifact(slug,'acceptance.json')
        assert qa['overall_pass'] is True
        require_certification(gr.read_artifact(slug,'qa-certification.json'),p,after,qa,acceptance)
        assert require_receipts(p,after,acceptance,gr.read_artifact(slug,'independent-quality-receipts.json'))
        assert gr.load_job(slug)['current_stage']=='COO_REVIEW_PENDING'


@pytest.mark.parametrize('kind',['output','transport','config'])
def test_whole_writer_provider_error_never_consumes_quality(monkeypatch,tmp_path,kind):
    from responses_provider import ResponsesError
    slug,p,e=job(monkeypatch,tmp_path)
    gr.write_artifact(slug,'product-image-audit.json',pass_images(e['products']))
    # Exercise the real Writer provider routing with an external response fixture.
    # This tests a latent authorized-API configuration without making an API request.
    monkeypatch.setenv('SELLEMY_WRITER_API_WEIGHT','100')
    monkeypatch.setenv('SELLEMY_WRITER_CODEX_WEIGHT','0')
    with patch('writer_runtime.active_policy',return_value={}),patch('responses_provider.require_responses_allowed',return_value={}),patch('responses_provider.generate',side_effect=ResponsesError('provider test '+kind,kind=kind)) as invoke,patch('writer_runtime._invoke_local_writer',side_effect=__import__('writer_runtime').WriterInvocationError('fixture local unavailable',availability=True)) as local:
        with pytest.raises(b.GrowthRuntimeError):
            rw.writer(slug)
    assert invoke.call_count>=1
    if kind=='output':
        local.assert_not_called()
    else:
        local.assert_called_once()
    # In transport/config cases the existing router can fall back to local;
    # simulate that provider being unavailable too, rather than accepting a mock payload.
    state=gr.load_job(slug)
    assert state.get('consecutive_quality_failures',0)==0
    assert state['provider_retry']['role']=='writer'
    assert (datetime.fromisoformat(state['next_retry_at'])-datetime.fromisoformat(state['provider_retry']['failed_at'])).total_seconds()==300
    assert gr.read_artifact(slug,'payload.json')==p


def test_whole_designer_actual_codex_timeout_chain_shared_cooldown(monkeypatch,tmp_path):
    import role_execution_publish as pub
    from codex_provider import CodexProviderError
    slug,p,e=job(monkeypatch,tmp_path)
    gr.write_artifact(slug,'state.json',{**gr.load_job(slug),'category':p['category']})
    gr.set_stage(slug,'EYECATCH_PENDING')
    with patch('unified_article_review.publication_review'),patch('codex_eyecatch._command',return_value=['fixture']),patch('codex_eyecatch._model',return_value='fixture'),patch('codex_eyecatch.generate_persistent',side_effect=CodexProviderError('queued Codex turn timed out after 900s')),patch('eyecatch_router._latest_codex_rate_limit',return_value={'remaining_percent':0}),patch('eyecatch_router._generate_api') as api:
        with pytest.raises(b.GrowthRuntimeError,match='timed out'):
            pub.designer(slug)
        api.assert_not_called()
    state=gr.load_job(slug)
    assert state['current_stage']=='EYECATCH_PENDING'
    assert state['provider_retry']['role']=='designer'
    assert state.get('consecutive_quality_failures',0)==0
    assert (datetime.fromisoformat(state['next_retry_at'])-datetime.fromisoformat(state['provider_retry']['failed_at'])).total_seconds()==300
    gr.create_job(topic={'slug':'other-designer','category':'dailygoods'},evidence={},selection={},planning_provider={},viability_probes=[])
    gr.set_stage('other-designer','EYECATCH_PENDING')
    assert gr.defer_if_provider_waiting('other-designer','designer')
    assert not gr.defer_if_provider_waiting('other-designer','writer')
    assert gr.provider_wait_roles(gr.all_jobs(),now=datetime.fromisoformat(state['next_retry_at']))==set()


@pytest.mark.parametrize('now_minute',[360,361,720,1438,1439])
def test_whole_recompose_excludes_claimed_minutes_and_reports_capacity(monkeypatch,tmp_path,now_minute):
    from datetime import timedelta
    monkeypatch.setattr(gr,'JOBS_ROOT',tmp_path/'jobs')
    c=controller(tmp_path);d=datetime(2026,12,7,0,0,tzinfo=ZoneInfo('Asia/Tokyo'))
    for t,slug in [(d,'first'),(d.replace(hour=6),'second')]:
        admission=c.admit_scheduled(t)
        assert admission['allowed']
        gr.create_job(topic={'slug':slug,'category':'dailygoods'},evidence={},selection={},planning_provider={},viability_probes=[],admission=admission)
    gr.discard('first','fixture failure')
    now=d+timedelta(minutes=now_minute)
    result=c.reschedule_after_failure(failed_slot='00:00',now=now,missed_slots=['00:00'])
    claimed={json.loads(line)['slot'] for line in c.admissions_path.read_text().splitlines()}
    usable=[s for s in result['slots'] if c._minutes(s)>=now_minute and s not in claimed]
    assert result['remaining_needed']==3 and result['pending_count']==1
    assert len(usable)==min(3,sum(c._clock(m) not in claimed for m in range(now_minute,1440)))
    assert len(usable)==len(set(usable))
    assert result['next_slot']==(usable[0] if usable else None)


@pytest.mark.parametrize('plan',[{'mode':'features','groups':[]},{'mode':'price','groups':[]}])
def test_whole_invalid_planner_output_preserves_pool_and_resumes(monkeypatch,tmp_path,plan):
    from responses_provider import validate_output
    from quality_fixtures import independent
    monkeypatch.setattr(gr,'STATE_ROOT',tmp_path)
    monkeypatch.setattr(gr,'JOBS_ROOT',tmp_path/'jobs')
    monkeypatch.setattr(gr,'EVENTS_PATH',tmp_path/'events.jsonl')
    topic={**TOPIC,'slug':'planner-resume','candidate_first':True}
    rows=[product(i,'feature '+str(i),100*i) for i in range(1,13)]
    def model(stage,schema,prompt,local):
        value={'candidates':[plan]}
        validate_output(value,schema)
        return value,{}
    with patch.object(b,'_git',return_value='sha'),patch('analytics_feedback.load_feedback',return_value={}),patch.object(b,'rank_candidates',side_effect=lambda x,y:x),patch.object(b,'discover_products',return_value=rows),patch.object(b,'_verified_product',side_effect=lambda row,**kwargs:row),patch('planning_runtime.route',side_effect=model),patch('product_candidate_registry.is_ng',return_value=False):
        response=rs._create_job(cache_only=False,candidates=[topic],provider=None,admission=None)
    slug=topic['slug']
    assert response['deferred']
    state=gr.load_job(slug)
    assert state['status']=='ACTIVE' and state['provider_retry']['role']=='planning'
    assert state.get('consecutive_quality_failures',0)==0
    progress=gr.read_artifact(slug,'product-search-progress.json')
    assert len(progress['candidates'])==12 and progress['resume_stage']=='planner'
    assert gr.recover_legacy_failed_jobs()==[]
    # Expired cooldown: the real Product resume uses the original twelve verified products.
    now=gr.utcnow()
    gr.write_artifact(slug,'state.json',{**state,'next_retry_at':now.isoformat()})
    with patch('product_candidate_registry.is_ng',return_value=False),patch.object(b,'discover_products',side_effect=AssertionError('must not search again')),patch('planning_runtime.plan_candidate_groups',return_value=({'mode':'standard','groups':[]},{})),patch('safety_recall.unsafe_products',return_value=([],[])),patch.object(b,'independent_review',side_effect=independent):
        b._reselect_products(slug,cache_only=False)
    assert gr.load_job(slug)['status']=='ACTIVE'
    assert gr.read_artifact(slug,'product-search-progress.json')['complete']
    assert len(gr.read_artifact(slug,'product-search-progress.json')['candidates'])==12
    assert not b.product_issues(gr.read_artifact(slug,'evidence.json'))


def test_whole_real_candidate_shortage_is_not_planner_error(monkeypatch,tmp_path):
    monkeypatch.setattr(gr,'STATE_ROOT',tmp_path)
    monkeypatch.setattr(gr,'JOBS_ROOT',tmp_path/'jobs')
    monkeypatch.setattr(gr,'EVENTS_PATH',tmp_path/'events.jsonl')
    topic={**TOPIC,'slug':'short-pool','candidate_first':True}
    rows=[product(i,'feature '+str(i),100*i) for i in range(1,5)]
    with patch.object(b,'_git',return_value='sha'),patch('analytics_feedback.load_feedback',return_value={}),patch.object(b,'rank_candidates',side_effect=lambda x,y:x),patch.object(b,'discover_products',return_value=rows),patch.object(b,'_verified_product',side_effect=lambda row,**kwargs:row),patch('planning_runtime.route') as model:
        with pytest.raises(b.ProductSelectionError,match='fewer than six'):
            rs._create_job(cache_only=False,candidates=[topic],provider=None,admission=None)
    model.assert_not_called()
    assert gr.load_job(topic['slug'])['status']=='DISCARDED'


def test_whole_crash_before_first_grouping_survives_startup_recovery(monkeypatch,tmp_path):
    monkeypatch.setattr(gr,'JOBS_ROOT',tmp_path/'jobs')
    monkeypatch.setattr(gr,'STATE_ROOT',tmp_path)
    monkeypatch.setattr(gr,'EVENTS_PATH',tmp_path/'events.jsonl')
    slug='initial-checkpoint'
    gr.create_job(topic={**TOPIC,'slug':slug,'candidate_first':True},evidence={'slug':slug,'products':[]},selection={},planning_provider={},viability_probes=[])
    assert gr.recover_legacy_failed_jobs()==[]
    assert gr.load_job(slug)['status']=='ACTIVE'
    assert rs._inspect(slug,cache_only=False)['action']=='product'


def test_whole_claim_failure_feedback_never_demands_padding():
    from independent_quality_gate import issue_receipts,QualityGateError
    from qa_return import writer_feedback
    p,e,a=accepted_fixture()
    def judge(prompt):
        if 'Verify only this one article' in prompt:
            return {'verdict':'FAIL','reason':'unsupported assertion','findings':[{'product_ref':'p1','article_quote':p['products'][0]['description'],'evidence_quote':'','reason':'no exact source','verdict':'UNSUPPORTED'}]}
        return {'verdict':'PASS','reason':'test','quotes':[]}
    with pytest.raises(QualityGateError) as error:
        issue_receipts(p,e,a,judge=judge)
    assert error.value.gate=='claim'
    feedback=writer_feedback({'independent_quality_gate':{'gate':error.value.gate,'issues':error.value.issues}})
    assert '所定文字数' not in str(feedback)
    assert '文字数合わせで補わない' in str(feedback)
    assert p['products'][0]['description'] in str(feedback)


def test_whole_planner_checkpoint_honors_cooldown_on_actual_product_dispatch(monkeypatch,tmp_path,capsys):
    import sys,io
    slug,p,e=job(monkeypatch,tmp_path)
    topic={**TOPIC,'slug':slug,'candidate_first':True}
    gr.write_artifact(slug,'topic.json',topic)
    gr.write_artifact(slug,'product-search-progress.json',{'fresh_in_progress':True,'resume_stage':'planner','candidates':e['products']})
    gr.write_artifact(slug,'product-blocker.json',{'needs_product_reselection':True})
    assert gr._retry_role(gr.load_job(slug))=='planning'
    gr.create_job(topic={'slug':'another-planner','category':'dailygoods'},evidence={},selection={},planning_provider={},viability_probes=[])
    failed=gr.defer_provider('another-planner',role='planning',reason='output format error')
    with patch.object(sys,'argv',['role_stage_exec.py','--role','product','--slug',slug]),patch.object(sys,'stdin',io.StringIO('{}')),patch.object(b,'_reselect_products') as reselect:
        with pytest.raises(SystemExit):
            rs.main()
    reselect.assert_not_called()
    assert gr.load_job(slug)['next_retry_at']==failed['next_retry_at']
    assert gr.load_job(slug)['provider_retry']['role']=='planning'
    assert gr.load_job(slug).get('consecutive_quality_failures',0)==0


def test_whole_recompose_every_target_and_boundary_has_unique_usable_slots(tmp_path):
    c=controller(tmp_path)
    # Cover every possible approved target and all end-of-day capacity boundaries.
    for start in (0,1,359,360,719,720,1380,1430,1438,1439,1440):
        claimed={c._clock(m) for m in range(start,1440,3)}
        capacity=sum(c._clock(m) not in claimed for m in range(start,1440))
        for count in range(1,97):
            slots=c._recompose_from(start_minute=start,remaining_needed=count,claimed=claimed)
            assert len(slots)==min(count,capacity)
            assert slots==sorted(set(slots))
            assert all(c._minutes(s)>=start and s not in claimed for s in slots)


@pytest.mark.parametrize('fault',['reviewer_timeout','visual_reject','output_failure','save_failure'])
def test_whole_designer_review_and_generation_checkpoints(monkeypatch,tmp_path,fault):
    import hashlib,io
    from PIL import Image
    import role_execution_publish as pub
    from eyecatch_visual_qa import EyecatchVisualError,EyecatchVisualRejection
    slug,p,e=job(monkeypatch,tmp_path)
    gr.write_artifact(slug,'state.json',{**gr.load_job(slug),'category':p['category']})
    gr.set_stage(slug,'EYECATCH_PENDING')
    buf=io.BytesIO();Image.new('RGB',(1536,1024),'white').save(buf,format='PNG')
    raw=buf.getvalue();h=hashlib.sha256(raw).hexdigest()
    gen={'image_sha256':h,'width':1536,'height':1024,'generation_method':'fixture'}
    def generate(**kwargs):
        kwargs['output'].write_bytes(raw)
        return gen
    visual={'verdict':'PASS','reason':'fixture reviewed','image_sha256':h}
    real_save=gr.save_eyecatch
    with patch('unified_article_review.publication_review'),patch('eyecatch_router.ensure_routed_eyecatch',side_effect=generate) as generation,patch('eyecatch_visual_qa.review_image',return_value=visual) as review,patch.object(pub,'record_execution'),patch.object(pub,'record_context_quality'),patch.object(pub,'context_session_id',return_value='fixture'):
        if fault=='reviewer_timeout':
            review.side_effect=EyecatchVisualError('image reviewer runtime unavailable: timeout')
        elif fault=='visual_reject':
            review.side_effect=EyecatchVisualRejection('visual QA failed: obvious anatomical distortion')
        elif fault=='output_failure':
            generation.side_effect=RuntimeError('designer produced no image file')
        with patch.object(pub,'save_eyecatch',side_effect=OSError('disk write interrupted') if fault=='save_failure' else real_save):
            with pytest.raises(b.GrowthRuntimeError):
                pub.designer(slug)
        state=gr.load_job(slug)
        assert state['current_stage']=='EYECATCH_PENDING'
        if fault=='visual_reject':
            assert state['consecutive_quality_failures']==1
            assert gr.pending_eyecatch_visual(slug) is None
        else:
            expected='designer' if fault=='output_failure' else 'reviewer'
            assert state.get('consecutive_quality_failures',0)==0
            assert state['provider_retry']['role']==expected
            assert (datetime.fromisoformat(state['next_retry_at'])-datetime.fromisoformat(state['provider_retry']['failed_at'])).total_seconds()==300
            if fault!='output_failure':
                assert gr.pending_eyecatch_visual(slug)['image_sha256']==h
            gr.write_artifact(slug,'state.json',{**state,'next_retry_at':gr.utcnow().isoformat()})
        review.side_effect=None
        generation.side_effect=generate
        pub.designer(slug)
        assert gr.load_job(slug)['current_stage']=='PUBLISH_PENDING'
        assert gr.load_job(slug)['consecutive_quality_failures']==0
        assert gr.load_job(slug)['last_failure_class'] is None
        assert generation.call_count==(2 if fault in ('visual_reject','output_failure') else 1)
        assert review.call_count==(1 if fault in ('save_failure','output_failure') else 2)
        saved=gr.read_artifact(slug,'eyecatch-receipt.json')
        assert saved['visual_qa']==visual and not saved.get('pending_visual_qa')
        assert hashlib.sha256(gr.read_artifact(slug,'eyecatch.png')).hexdigest()==h


# All failures pass through the actual owning role dispatcher, not a helper
# called with a pre-classified failure. Model/network boundaries are fixtures.
def _common_dispatch(role,slug='',request=None):
    import sys,io,contextlib
    out=io.StringIO()
    argv=['role_stage_exec.py','--role',role]
    if slug:argv+=['--slug',slug]
    with patch.object(sys,'argv',argv),patch.object(sys,'stdin',io.StringIO(json.dumps(request or {}))),contextlib.redirect_stdout(out):
        try:rs.main()
        except SystemExit as exc:assert exc.code==2
    return json.loads(out.getvalue().splitlines()[-1])


def _common_job(monkeypatch,tmp_path,role):
    from comparison_acceptance import digest,evidence_content
    slug,p,e=job(monkeypatch,tmp_path)
    monkeypatch.setattr(gr,'EXECUTION_EVENTS_PATH',tmp_path/'execution-events.jsonl')
    monkeypatch.setenv('SELLEMY_GROWTH_RECOVERY_ROOT',str(tmp_path))
    gr.write_artifact(slug,'state.json',{**gr.load_job(slug),'category':p['category'],'consecutive_quality_failures':9})
    gr.write_artifact(slug,'topic.json',{'slug':slug,'category':p['category'],'candidate_first':True})
    if role!='product':
        gr.write_artifact(slug,'product-image-audit.json',pass_images(e['products']))
    if role=='reviewer':
        gr.write_artifact(slug,'gate-feedback.json',{'review_resume':{'payload_sha256':digest(p),'evidence_sha256':digest(evidence_content(e))}})
    if role=='designer':
        gr.set_stage(slug,'EYECATCH_PENDING')
    return slug,p,e


@pytest.mark.parametrize('role',['planning','product','writer','reviewer','designer'])
@pytest.mark.parametrize('fault',['connection','save','timeout','output','unexpected'])
def test_common_dispatch_all_roles_preserve_state_and_quality(monkeypatch,tmp_path,role,fault):
    from responses_provider import ResponsesError
    slug,p,e=_common_job(monkeypatch,tmp_path,role)
    err={'connection':ConnectionError('fixture socket disconnected'),
         'save':OSError('fixture disk write interrupted'),
         'timeout':TimeoutError('fixture provider timed out'),
         'output':ResponsesError('fixture malformed output',kind='output'),
         'unexpected':ValueError('fixture unexpected execution error')}[fault]
    boundary={'planning':'planning_runtime.discover_candidates',
              'product':'product_image_audit.audit_remote_product_images',
              'writer':'writer_runtime.invoke_writer',
              'reviewer':'semantic_review.independent_review',
              'designer':'eyecatch_router.ensure_routed_eyecatch'}[role]
    before=gr.load_job(slug)
    now=gr.utcnow()
    with patch('unified_article_review.publication_review'),patch(boundary,side_effect=err) as actual:
        response=_common_dispatch(role,'' if role=='planning' else slug)
        assert not response['ok']
        assert actual.call_count==1
        # Another attempted execution during the same cooldown must not call
        # the failed external boundary or increment the failure counter.
        second=_common_dispatch(role,'' if role=='planning' else slug)
        assert not second['ok']
        assert actual.call_count==1
    assert gr.read_artifact(slug,'payload.json')==p
    assert gr.read_artifact(slug,'evidence.json')==e
    state=gr.load_job(slug)
    assert state['consecutive_quality_failures']==9 and state['status']=='ACTIVE'
    assert state['current_stage']==before['current_stage']
    assert state.get('quality_ng_by_gate',{})==before.get('quality_ng_by_gate',{})
    if role=='planning':
        assert state==before
        assert gr.provider_wait_roles(gr.all_jobs())=={'planning'}
        entries=[json.loads(x) for x in gr.EXECUTION_EVENTS_PATH.read_text().splitlines()]
        waits=[x for x in entries if x.get('unbound_role_retry')]
        assert len(waits)==1
        deadline=datetime.fromisoformat(waits[0]['next_retry_at'])
        failed_at=datetime.fromisoformat(waits[0]['at'])
    else:
        assert state['runtime_retries'][role]==1
        assert state['provider_retry']['role']==role
        deadline=datetime.fromisoformat(state['next_retry_at'])
        failed_at=datetime.fromisoformat(state['provider_retry']['failed_at'])
    assert (deadline-failed_at).total_seconds()==300
    assert gr.provider_wait_roles(gr.all_jobs(),now=deadline)==set()


@pytest.mark.parametrize('fault',['exit','invalid_receipt','signal'])
@pytest.mark.parametrize('role',['planning','product','writer','reviewer','designer'])
def test_common_real_child_process_loss_uses_existing_recovery(monkeypatch,tmp_path,role,fault):
    import sys,subprocess
    import role_stage_client as client
    slug,p,e=_common_job(monkeypatch,tmp_path,role)
    actual_start=client._start
    calls=[]
    def start(operation,identity,cache_only):
        calls.append(operation)
        if operation=='recovery':
            return actual_start(operation,identity,cache_only)
        code={'exit':'import os; os._exit(137)','signal':'import os,signal; os.kill(os.getpid(),signal.SIGKILL)','invalid_receipt':'print("not a role receipt")'}[fault]
        return subprocess.Popen([sys.executable,'-c',code],stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,text=True,start_new_session=True)
    with patch.object(client,'_start',side_effect=start):
        with pytest.raises(client.RoleStageFailure) as exc:
            client.execute_role(role,'' if role=='planning' else slug)
    assert calls==[role,'recovery']
    assert exc.value.details.get('failure_disposition',{}).get('role')==role
    assert not exc.value.details.get('failure_persistence_error')
    state=gr.load_job(slug)
    assert state['status']=='ACTIVE' and state['consecutive_quality_failures']==9
    assert gr.read_artifact(slug,'payload.json')==p
    assert gr.read_artifact(slug,'evidence.json')==e
    assert role in gr.provider_wait_roles(gr.all_jobs())


def test_common_actual_writer_save_failure_replays_exact_output(monkeypatch,tmp_path):
    slug,p,e=_common_job(monkeypatch,tmp_path,'writer')
    p2={**p,'lead':p['lead']+'。保存試験用の追加文です。'}
    store=gr.write_artifact
    def save(s,name,value):
        if name=='payload.json':raise OSError('disk write interrupted')
        return store(s,name,value)
    with patch('writer_runtime.invoke_writer',return_value=(p2,{'session_id':'fixture'})) as model,patch.object(rw,'record_execution'),patch.object(rw,'write_artifact',side_effect=save):
        response=_common_dispatch('writer',slug)
    assert not response['ok']
    assert model.call_count==1
    assert gr.read_artifact(slug,'payload.json')==p
    checkpoint=gr.read_artifact(slug,'gate-feedback.json')['writer_pending_commit']
    assert checkpoint['payload']==p2
    state=gr.load_job(slug)
    assert state['consecutive_quality_failures']==9 and state['provider_retry']['role']=='writer'
    gr.write_artifact(slug,'state.json',{**state,'next_retry_at':gr.utcnow().isoformat()})
    rw.reset_review_artifacts(slug)
    with patch('writer_runtime.invoke_writer',side_effect=AssertionError('must reuse completed draft')) as model:
        assert _common_dispatch('writer',slug)['ok']
        model.assert_not_called()
    assert gr.read_artifact(slug,'payload.json')==p2
    assert not gr.read_artifact(slug,'gate-feedback.json').get('writer_pending_commit')
    assert rs._inspect(slug,cache_only=True)['action']=='reviewer'


def test_common_actual_reviewer_save_failure_cooldown_not_writer(monkeypatch,tmp_path):
    from quality_fixtures import independent
    slug,p,e=_common_job(monkeypatch,tmp_path,'reviewer')
    actual=gr.write_artifact
    def save(s,n,v):
        if n=='acceptance.json':raise OSError('disk write interrupted')
        return actual(s,n,v)
    with patch('semantic_review.independent_review',side_effect=lambda ev,payload=None,**kw:independent(ev,payload)),patch.object(rw,'write_artifact',side_effect=save):
        assert not _common_dispatch('reviewer',slug)['ok']
    state=gr.load_job(slug)
    assert state['runtime_retries']['reviewer']==1 and state['provider_retry']['role']=='reviewer'
    assert state['consecutive_quality_failures']==9
    assert rs._inspect(slug,cache_only=True)['action']=='reviewer'
    assert gr.read_artifact(slug,'payload.json')==p


def test_common_explicit_quality_result_still_ends_at_tenth_ng(monkeypatch,tmp_path):
    slug,p,e=_common_job(monkeypatch,tmp_path,'reviewer')
    from quality_fixtures import independent
    with patch('semantic_review.independent_review',side_effect=lambda ev,payload=None,**kw:independent(ev,payload)),patch.object(rw,'evaluate_candidate',return_value=('', ['explicit criterion failure'],{'overall_pass':False,'lead_in_range':False})),patch.object(rw,'record_context_quality'),patch.object(rw,'record_execution'):
        assert not _common_dispatch('reviewer',slug)['ok']
    state=gr.load_job(slug)
    assert state['status']=='FAILED' and state['current_stage']=='WRITER_FAILED'
    assert state['consecutive_quality_failures']==10
    assert not state.get('provider_retry')
    assert gr.read_artifact(slug,'payload.json')==p


@pytest.mark.parametrize('verdict,quote,quality',[('FAIL','',True),('FAIL','invented quote',False),('UNKNOWN','',False),('PASS','invented quote',False)])
def test_common_plan_review_receipt_distinguishes_output_from_quality(verdict,quote,quality):
    from editorial_plan_review import independent_plan_review,EditorialPlanError
    from comparison_acceptance import digest
    plan={'requirements':[{'id':'C01','source':'CEO','instruction':'specific instruction'}]}
    p={'lead':'actual article text'}
    receipt={'schema':'sellemy-editorial-plan-review/v1','plan_hash':digest(plan),'payload_hash':digest(p),
             'items':[{'id':'C01','verdict':verdict,'article_quote':quote,'reason':'fixture reason'}]}
    with pytest.raises(EditorialPlanError) as error:
        independent_plan_review(plan,p,judge=lambda _:receipt)
    assert error.value.quality_failure is quality


# New counterexamples from the inspection of ad3ce175. These tests do not
# repeat the existing single-process fault matrix.
@pytest.mark.parametrize('source',['runtime','legacy_repair'])
@pytest.mark.parametrize('fault',['signal','startup','invalid_receipt'])
def test_parallel_product_real_loss_uses_same_failure_boundary(monkeypatch,tmp_path,source,fault):
    import sys,subprocess
    import role_stage_client as client
    slug,p,e=_common_job(monkeypatch,tmp_path,'product')
    gr.write_artifact(slug,'state.json',{**gr.load_job(slug),'source':source})
    gr.create_job(topic={'slug':'legacy-peer','category':p['category']},
        evidence={},selection={},planning_provider={},viability_probes=[],source='legacy_repair')
    peer=gr.load_job('legacy-peer')
    actual_start=client._start
    def start(operation,identity,cache_only):
        if operation=='recovery':
            return actual_start(operation,identity,cache_only)
        if identity==slug and fault=='startup':
            raise OSError('fixture cannot spawn')
        code=('import os,signal; os.kill(os.getpid(),signal.SIGKILL)' if fault=='signal' else 'print("invalid receipt")') if identity==slug else 'print(\'{"ok":true,"result":{"action":"skipped"}}\')'
        return subprocess.Popen([sys.executable,'-c',code],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,start_new_session=True)
    with patch.object(client,'_start',side_effect=start):
        results=client.execute_product_batch(slug,[('legacy-peer',peer['updated_at'])])
    assert isinstance(results[slug],client.RoleStageFailure)
    assert not results[slug].details.get('failure_persistence_error')
    assert results[slug].details['failure_disposition']['role']=='product'
    assert results['legacy-peer']=={'action':'skipped'}
    assert gr.load_job('legacy-peer')==peer
    state=gr.load_job(slug)
    assert state['runtime_retries']['product']==1
    assert state['consecutive_quality_failures']==9 and state['status']=='ACTIVE'
    assert state['provider_retry']['role']=='product'
    assert (datetime.fromisoformat(state['next_retry_at'])-datetime.fromisoformat(state['provider_retry']['failed_at'])).total_seconds()==300
    assert gr.read_artifact(slug,'payload.json')==p and gr.read_artifact(slug,'evidence.json')==e


def test_parallel_stale_pinned_peer_crash_does_not_touch_newer_job(monkeypatch,tmp_path):
    import sys,subprocess
    import role_stage_client as client
    slug,p,e=_common_job(monkeypatch,tmp_path,'product')
    gr.create_job(topic={'slug':'legacy-peer','category':p['category']},evidence={},selection={},planning_provider={},viability_probes=[],source='legacy_repair')
    peer=gr.load_job('legacy-peer')
    actual_start=client._start
    def start(operation,identity,cache_only):
        if operation=='recovery':
            return actual_start(operation,identity,cache_only)
        code='import os; os._exit(137)' if identity=='legacy-peer' else 'print(\'{"ok":true,"result":{}}\')'
        return subprocess.Popen([sys.executable,'-c',code],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,start_new_session=True)
    with patch.object(client,'_start',side_effect=start):
        results=client.execute_product_batch(slug,[('legacy-peer','stale-revision')])
    assert isinstance(results['legacy-peer'],client.RoleStageFailure)
    assert results['legacy-peer'].details['failure_disposition']['stage']=='stale_parallel_request'
    assert gr.load_job('legacy-peer')==peer


@pytest.mark.parametrize('boundary',['journal_before','journal_after','job_before','job_after','inspection_before','inspection_after','history_before','history_after','events_before','events_after','finish_before','finish_after'])
def test_quality_commit_each_write_boundary_counts_one_verdict(monkeypatch,tmp_path,boundary):
    slug,p,e=_common_job(monkeypatch,tmp_path,'reviewer')
    path=gr.STATE_ROOT/'quality-failure-streak.json'
    gr._atomic_json(path,{'count':9,'recent_slugs':[slug]})
    before=gr.role_failure_snapshot(slug)
    atomic=gr._atomic_json;append=gr._append_jsonl
    fired=False
    def write(target,body):
        kind=None
        if target==path:
            kind='journal' if body.get('pending_quality_transition') else 'finish'
        elif target==gr.state_path(slug) and body.get('quality_transition_id'):
            kind='job'
        elif target==gr.job_dir(slug)/'ceo-inspection-required.json':
            kind='inspection'
        return inject(kind,lambda:atomic(target,body))
    def add(target,body):
        kind=None
        if body.get('quality_transition_id'):
            kind='history' if target==gr.job_dir(slug)/'history.jsonl' else 'events'
        return inject(kind,lambda:append(target,body))
    def inject(kind,operation):
        nonlocal fired
        if not fired and boundary==str(kind)+'_before':
            fired=True;raise OSError('fixture write interrupted before '+str(kind))
        result=operation()
        if not fired and boundary==str(kind)+'_after':
            fired=True;raise OSError('fixture write interrupted after '+str(kind))
        return result
    kwargs={'stage':'writer','failure_class':'role_quality','failure_code':'REVIEW_QA_FAILED','reason':'actual independent QA rejection','role_return':True,'role':'writer'}
    with patch.object(gr,'_atomic_json',side_effect=write),patch.object(gr,'_append_jsonl',side_effect=add):
        with pytest.raises(OSError) as exc:
            gr.mark_failure(slug,**kwargs)
    assert fired
    # Same handler used by actual child recovery. Only a failure before the
    # first durable transaction write needs to re-evaluate the quality result.
    disposition=gr.handle_role_failure('reviewer',slug,exc.value,before=before)
    if boundary=='journal_before':
        assert gr.load_job(slug)['consecutive_quality_failures']==9
        assert json.loads(path.read_text())['count']==9
        assert disposition['role']=='reviewer'
        gr.mark_failure(slug,**kwargs)
    else:
        assert disposition['recorded']
    state=gr.load_job(slug)
    assert state['status']=='FAILED' and state['consecutive_quality_failures']==10
    assert state['quality_ng_by_gate']['writer']==1
    assert json.loads(path.read_text())['count']==10
    assert not json.loads(path.read_text()).get('pending_quality_transition')
    assert gr.read_artifact(slug,'ceo-inspection-required.json')['failure_count']==10
    for stream in (gr.job_dir(slug)/'history.jsonl',gr.EVENTS_PATH):
        events=[json.loads(row) for row in stream.read_text().splitlines()]
        assert sum(row.get('quality_transition_id')==state['quality_transition_id'] for row in events)==1
    # A stale attempt against the terminal job cannot count again.
    gr.mark_failure(slug,**kwargs)
    assert json.loads(path.read_text())['count']==10
    assert gr.recover_quality_transition() is None
    assert gr.read_artifact(slug,'payload.json')==p and gr.read_artifact(slug,'evidence.json')==e


def test_quality_global_concurrent_processes_do_not_lose_increment(monkeypatch,tmp_path):
    import subprocess,sys
    slug,p,e=_common_job(monkeypatch,tmp_path,'reviewer')
    other='another-quality'
    gr.create_job(topic={'slug':other,'category':p['category']},evidence={},selection={},planning_provider={},viability_probes=[])
    gr._atomic_json(gr.STATE_ROOT/'quality-failure-streak.json',{'count':8,'recent_slugs':[]})
    code="import sys,growth_recovery as g; g.mark_failure(sys.argv[1],stage='writer',failure_class='role_quality',failure_code='REVIEW_QA_FAILED',reason='fixture actual reject',role_return=True,role='writer')"
    workers=[subprocess.Popen([sys.executable,'-c',code,s],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True) for s in (slug,other)]
    for proc in workers:
        out,err=proc.communicate(timeout=20)
        assert proc.returncode==0,err
    assert json.loads((gr.STATE_ROOT/'quality-failure-streak.json').read_text())['count']==10
    assert gr.load_job(slug)['consecutive_quality_failures']==10
    assert gr.load_job(other)['consecutive_quality_failures']==1
    assert sum(bool(gr.read_artifact(s,'ceo-inspection-required.json',{})) for s in (slug,other))==1


@pytest.mark.parametrize('failure',['none','handoff_state_write'])
def test_completed_writer_not_blocked_by_unrelated_writer_cooldown(monkeypatch,tmp_path,failure):
    slug,p,e=_common_job(monkeypatch,tmp_path,'writer')
    gr.defer_provider(slug,role='writer',reason='previous writer error')
    gr.write_artifact(slug,'state.json',{**gr.load_job(slug),'next_retry_at':gr.utcnow().isoformat()})
    actual=gr._atomic_json
    def save(path,value):
        if failure=='handoff_state_write' and path==gr.state_path(slug) and not value.get('provider_retry'):
            raise OSError('fixture handoff state write interrupted')
        return actual(path,value)
    with patch('writer_runtime.invoke_writer',return_value=(p,{})),patch('editorial_plan.build_editorial_plan',return_value={'test':True}),patch.object(rw,'record_execution'),patch.object(gr,'_atomic_json',side_effect=save):
        reply=_common_dispatch('writer',slug)
    assert reply['ok'] is (failure=='none')
    assert gr.reviewer_resume(slug)
    if failure=='none':
        assert not gr.load_job(slug).get('provider_retry')
    other='other-writer'
    gr.create_job(topic={'slug':other,'category':p['category']},evidence={},selection={},planning_provider={},viability_probes=[])
    gr.write_artifact(other,'evidence.json',{**e,'slug':other})
    gr.write_artifact(other,'product-image-audit.json',pass_images(e['products']))
    gr.defer_provider(other,role='writer',reason='unrelated writer outage')
    assert gr._retry_role(gr.load_job(slug))=='reviewer'
    assert rs._inspect(slug,cache_only=True)['action']=='reviewer'
    assert gr.eligible_job(lane='production')['slug']==slug
    assert gr.load_job(slug)['consecutive_quality_failures']==9


@pytest.mark.parametrize('stop_after',['journal','job','history','events'])
def test_quality_process_killed_after_durable_ng_recovers_once(monkeypatch,tmp_path,stop_after):
    import sys,subprocess
    import role_stage_client as client
    slug,p,e=_common_job(monkeypatch,tmp_path,'reviewer')
    gr._atomic_json(gr.STATE_ROOT/'quality-failure-streak.json',{'count':9,'recent_slugs':[slug]})
    script="""
import sys,os,signal,growth_recovery as g
slug,phase=sys.argv[1:]
atomic=g._atomic_json
append=g._append_jsonl
def write(path,value):
    atomic(path,value)
    match=(phase=='journal' and path==g.STATE_ROOT/'quality-failure-streak.json' and value.get('pending_quality_transition')) or (phase=='job' and path==g.state_path(slug) and value.get('quality_transition_id'))
    if match:os.kill(os.getpid(),signal.SIGKILL)
def add(path,value):
    append(path,value)
    if value.get('quality_transition_id') and ((phase=='history' and path==g.job_dir(slug)/'history.jsonl') or (phase=='events' and path==g.EVENTS_PATH)):
        os.kill(os.getpid(),signal.SIGKILL)
g._atomic_json=write
g._append_jsonl=add
g.mark_failure(slug,stage='writer',failure_class='role_quality',failure_code='REVIEW_QA_FAILED',reason='fixture actual reject',role_return=True,role='writer')
"""
    start=client._start
    def worker(role,identity,cache_only):
        if role=='recovery':return start(role,identity,cache_only)
        return subprocess.Popen([sys.executable,'-c',script,slug,stop_after],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,start_new_session=True)
    with patch.object(client,'_start',side_effect=worker):
        with pytest.raises(client.RoleStageFailure) as error:
            client.execute_role('reviewer',slug)
    assert error.value.details['failure_disposition']['recorded']
    assert not error.value.details.get('failure_persistence_error')
    state=gr.load_job(slug)
    assert state['status']=='FAILED' and state['consecutive_quality_failures']==10
    streak=json.loads((gr.STATE_ROOT/'quality-failure-streak.json').read_text())
    assert streak['count']==10 and not streak.get('pending_quality_transition')
    for stream in (gr.job_dir(slug)/'history.jsonl',gr.EVENTS_PATH):
        assert sum(json.loads(row).get('quality_transition_id')==state['quality_transition_id'] for row in stream.read_text().splitlines())==1
    assert gr.recover_quality_transition() is None


def test_nonterminal_ng_commit_interrupt_resumes_writer_not_reviewer(monkeypatch,tmp_path):
    from quality_fixtures import independent
    slug,p,e=_common_job(monkeypatch,tmp_path,'reviewer')
    gr.write_artifact(slug,'state.json',{**gr.load_job(slug),'consecutive_quality_failures':1})
    gr._atomic_json(gr.STATE_ROOT/'quality-failure-streak.json',{'count':8,'recent_slugs':[slug]})
    atomic=gr._atomic_json
    fired=False
    def write(path,value):
        nonlocal fired
        if not fired and path==gr.state_path(slug) and value.get('quality_transition_id'):
            fired=True
            raise OSError('fixture quality state write interrupted')
        return atomic(path,value)
    with patch('semantic_review.independent_review',side_effect=lambda ev,payload=None,**kw:independent(ev,payload)),patch.object(rw,'evaluate_candidate',return_value=('', ['explicit criterion failure'],{'overall_pass':False,'lead_in_range':False})),patch.object(rw,'record_context_quality'),patch.object(rw,'record_execution'),patch.object(gr,'_atomic_json',side_effect=write):
        reply=_common_dispatch('reviewer',slug)
    assert fired and not reply['ok']
    state=gr.load_job(slug)
    assert state['status']=='ACTIVE' and state['consecutive_quality_failures']==2
    assert state['current_stage']=='QA_FAILED' and not state.get('provider_retry')
    assert json.loads((gr.STATE_ROOT/'quality-failure-streak.json').read_text())['count']==9
    assert rs._inspect(slug,cache_only=True)['action']=='writer'
    assert gr._retry_role(state)=='writer'


def test_quality_interrupted_partial_history_line_recovered_without_losing_records(monkeypatch,tmp_path):
    slug,p,e=_common_job(monkeypatch,tmp_path,'reviewer')
    gr._atomic_json(gr.STATE_ROOT/'quality-failure-streak.json',{'count':9,'recent_slugs':[slug]})
    before=gr.role_failure_snapshot(slug)
    history=gr.job_dir(slug)/'history.jsonl'
    gr._append_jsonl(history,{'event':'EXISTING_HISTORY'})
    prefix=history.read_bytes()
    append=gr._append_jsonl
    def broken(path,event):
        if path==history and event.get('quality_transition_id'):
            with path.open('ab') as handle:
                handle.write(b'{"quality_transition_id":"'+event['quality_transition_id'].encode()+b'","reason":"'+bytes([0xe3,0x81]))
            raise OSError('partial utf8 event write')
        return append(path,event)
    with patch.object(gr,'_append_jsonl',side_effect=broken):
        with pytest.raises(OSError) as err:
            gr.mark_failure(slug,stage='writer',failure_class='role_quality',failure_code='REVIEW_QA_FAILED',reason='actual rejection',role_return=True,role='writer')
    assert gr.handle_role_failure('reviewer',slug,err.value,before=before)['recorded']
    assert history.read_bytes().startswith(prefix)
    rows=[json.loads(line) for line in history.read_bytes().splitlines()]
    assert rows[-1]['event']=='STAGE_FAILED'
    assert gr.load_job(slug)['consecutive_quality_failures']==10
    assert json.loads((gr.STATE_ROOT/'quality-failure-streak.json').read_text())['count']==10


def test_parallel_peer_advanced_after_snapshot_not_mutated(monkeypatch,tmp_path):
    import sys,subprocess
    import role_stage_client as client
    slug,p,e=_common_job(monkeypatch,tmp_path,'product')
    peer='advanced-peer'
    gr.create_job(topic={'slug':peer,'category':p['category']},evidence={},selection={},planning_provider={},viability_probes=[],source='legacy_repair')
    revision=gr.load_job(peer)['updated_at']
    actual=client._start
    advanced=[]
    def start(role,identity,cache_only):
        if role=='recovery':return actual(role,identity,cache_only)
        if identity==peer:
            advanced.append(gr.set_stage(peer,'PUBLISH_PENDING',event='OTHER_OWNER_ADVANCED'))
        code='import os; os._exit(137)' if identity==peer else 'print(\'{"ok":true,"result":{}}\')'
        return subprocess.Popen([sys.executable,'-c',code],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,start_new_session=True)
    with patch.object(client,'_start',side_effect=start):
        results=client.execute_product_batch(slug,[(peer,revision)])
    assert results[peer].details['failure_disposition']['stage']=='stale_parallel_request'
    assert gr.load_job(peer)==advanced[0]


# New evidence for the defects reproduced at 2d2c461a. No external requests.
def test_safety_catalog_io_cannot_terminate_ninth_failure_job(monkeypatch,tmp_path):
    import safety_article_qa as sa
    from independent_quality_gate import _issue_safety
    from quality_fixtures import independent
    slug,p,e=_common_job(monkeypatch,tmp_path,'reviewer')
    with patch('semantic_review.independent_review',side_effect=lambda ev,payload=None,**kw:independent(ev,payload)),patch.object(rw,'evaluate_candidate',return_value=('',[],{'overall_pass':True})),patch('editorial_plan_review.independent_plan_review',return_value={}),patch('independent_quality_gate.issue_receipts',side_effect=lambda payload,evidence,acceptance,**kw:_issue_safety(payload,evidence,lambda _:{})),patch.object(sa,'require_product_safety'),patch.object(sa,'CATALOG',tmp_path/'absent-catalog.json'),patch.object(rw,'record_execution'),patch.object(rw,'record_context_quality'):
        result=_common_dispatch('reviewer',slug)
    assert not result['ok']
    state=gr.load_job(slug)
    assert state['status']=='ACTIVE' and state['consecutive_quality_failures']==9
    assert state['provider_retry']['role']=='reviewer'
    assert gr.read_artifact(slug,'payload.json')==p
    assert rs._inspect(slug,cache_only=True)['action']=='reviewer'


@pytest.mark.parametrize('fault',['duplicate_ref','missing_ref','unknown_ref','duplicate_pair','unknown_axis','empty_rationale'])
def test_schema_valid_but_incoherent_product_review_cannot_remove_product(monkeypatch,tmp_path,fault):
    import semantic_review as sr
    from responses_provider import validate_output,ResponsesError
    slug,p,e=_common_job(monkeypatch,tmp_path,'product')
    gr.request_product_verification(slug,e,['p2'],'verify identity')
    current=gr.read_artifact(slug,'evidence.json')
    answer={'status':'ACCEPTED','needs_product_reselection':False,'reason':'fixture review','duplicate_pair_checks':[],'products':[{'ref':x['ref'],'adequate_facts':True,'topic_fit':True,'reason':'fixture item fits','axis_support':[]} for x in current['products']]}
    for key,schema in sr.REVIEW_SCHEMA['properties'].items():
        if schema.get('type')=='boolean' and key not in answer:answer[key]=True
    if fault=='duplicate_ref':answer['products'][2]={**answer['products'][1],'topic_fit':False,'reason':'fixture rejected'}
    if fault=='missing_ref':answer['products'].pop()
    if fault=='unknown_ref':answer['products'][1]['ref']='unknown'
    if fault=='duplicate_pair':
        pair={'left_ref':'p1','right_ref':'p2','items':[],'is_duplicate':False,'reason':'fixture'}
        answer['duplicate_pair_checks']=[pair,pair]
    if fault=='unknown_axis':answer['products'][1]['axis_support']=[{'axis_id':'unknown','quote':''}]
    if fault=='empty_rationale':answer['products'][1]['reason']=' '
    validate_output(answer,sr.REVIEW_SCHEMA)
    with patch.object(sr,'generate',return_value=(answer,{})),patch.object(b,'independent_review',side_effect=sr.independent_review),patch('comparison_acceptance.machine_pair_screen',return_value=[]),patch.object(sr,'machine_pair_screen',return_value=[]):
        with pytest.raises(ResponsesError,match='Product QA output'):
            b._verify_writer_product_return(slug,gr.read_artifact(slug,'product-qa-remediation.json'))
    state=gr.load_job(slug)
    assert state['status']=='ACTIVE' and state['consecutive_quality_failures']==9
    assert state['provider_retry']['role']=='product'
    assert not gr.read_artifact(slug,'product-qa-remediation.json').get('needs_remediation_asins')
    assert gr.read_artifact(slug,'evidence.json')==current


@pytest.mark.parametrize('boundary',['journal_before','qa_before','feedback_after','state_before'])
def test_real_reviewer_ng_artifacts_and_counter_commit_together(monkeypatch,tmp_path,boundary):
    from quality_fixtures import independent
    slug,p,e=_common_job(monkeypatch,tmp_path,'reviewer')
    gr._atomic_json(gr.STATE_ROOT/'quality-failure-streak.json',{'count':9,'recent_slugs':[slug]})
    atomic=gr._atomic_json
    fired=False
    def save(path,value):
        nonlocal fired
        target=(boundary=='journal_before' and path==gr.STATE_ROOT/'quality-failure-streak.json' and value.get('pending_quality_transition')
                or boundary=='qa_before' and path==gr.job_dir(slug)/'qa.json'
                or boundary=='feedback_after' and path==gr.job_dir(slug)/'gate-feedback.json'
                or boundary=='state_before' and path==gr.state_path(slug) and value.get('quality_transition_id'))
        if not fired and target:
            fired=True
            if boundary=='feedback_after':atomic(path,value)
            raise OSError('interrupted '+boundary)
        return atomic(path,value)
    with patch('semantic_review.independent_review',side_effect=lambda ev,payload=None,**kw:independent(ev,payload)),patch.object(rw,'evaluate_candidate',return_value=('', ['explicit criterion failure'],{'overall_pass':False,'lead_in_range':False})),patch.object(rw,'record_context_quality'),patch.object(rw,'record_execution'),patch.object(gr,'_atomic_json',side_effect=save):
        result=_common_dispatch('reviewer',slug)
    assert fired and not result['ok']
    state=gr.load_job(slug)
    if boundary=='journal_before':
        assert state['consecutive_quality_failures']==9 and state['provider_retry']['role']=='reviewer'
        assert rs._inspect(slug,cache_only=True)['action']=='reviewer'
        assert json.loads((gr.STATE_ROOT/'quality-failure-streak.json').read_text())['count']==9
        assert gr.read_artifact(slug,'qa.json') is None
    else:
        assert state['status']=='FAILED' and state['consecutive_quality_failures']==10
        assert json.loads((gr.STATE_ROOT/'quality-failure-streak.json').read_text())['count']==10
        assert gr.read_artifact(slug,'qa.json')['overall_pass'] is False
        assert not gr.read_artifact(slug,'gate-feedback.json').get('review_resume')
    assert gr.read_artifact(slug,'payload.json')==p


def test_real_certificate_refusal_does_not_reset_global_streak(monkeypatch,tmp_path):
    from qa_certification import QAApprovalError
    slug,p,e=_common_job(monkeypatch,tmp_path,'reviewer')
    gr.write_artifact(slug,'acceptance.json',{})
    path=gr.STATE_ROOT/'quality-failure-streak.json'
    gr._atomic_json(path,{'count':9,'recent_slugs':[slug]})
    before=gr.load_job(slug)
    with pytest.raises(QAApprovalError):
        gr.save_writer_result(slug,payload=p,qa={'overall_pass':True},findings=[],feedback={},metadata={},passed=True,persist_payload=False)
    assert json.loads(path.read_text())['count']==9
    assert gr.load_job(slug)==before
    assert gr.reviewer_resume(slug)
    assert gr.read_artifact(slug,'qa-certification.json',{})=={}


@pytest.mark.parametrize('boundary',['journal_before','cert_before','state_before','state_after'])
def test_real_qa_success_commits_certificate_and_global_reset_together(monkeypatch,tmp_path,boundary):
    from quality_fixtures import independent
    slug,p,e=_common_job(monkeypatch,tmp_path,'reviewer')
    gr.write_artifact(slug,'acceptance.json',independent(e,p))
    path=gr.STATE_ROOT/'quality-failure-streak.json'
    gr._atomic_json(path,{'count':9,'recent_slugs':[slug]})
    before=gr.role_failure_snapshot(slug)
    atomic=gr._atomic_json;fired=False
    def save(target,value):
        nonlocal fired
        hit=(boundary=='journal_before' and target==path and value.get('pending_quality_transition')
             or boundary=='cert_before' and target==gr.job_dir(slug)/'qa-certification.json'
             or boundary.startswith('state_') and target==gr.state_path(slug) and value.get('current_stage')=='COO_REVIEW_PENDING')
        if hit and not fired:
            fired=True
            if boundary=='state_after':atomic(target,value)
            raise OSError('fixture interrupted '+boundary)
        return atomic(target,value)
    with patch.object(gr,'_atomic_json',side_effect=save),patch('unified_article_review.reconcile_pending') as reconcile:
        with pytest.raises(OSError) as exc:
            gr.save_writer_result(slug,payload=p,qa={'overall_pass':True},findings=[],feedback={},metadata={},passed=True,persist_payload=False)
        reconcile.assert_not_called()
    assert fired
    disposition=gr.handle_role_failure('reviewer',slug,exc.value,before=before)
    state=gr.load_job(slug)
    if boundary=='journal_before':
        assert json.loads(path.read_text())['count']==9
        assert state['provider_retry']['role']=='reviewer' and state['consecutive_quality_failures']==9
    else:
        assert disposition['recorded']
        assert json.loads(path.read_text())['count']==0
        assert state['current_stage']=='COO_REVIEW_PENDING' and state['consecutive_quality_failures']==0
        from qa_certification import require_certification
        require_certification(gr.read_artifact(slug,'qa-certification.json'),p,e,gr.read_artifact(slug,'qa.json'),gr.read_artifact(slug,'acceptance.json'))
    assert gr.read_artifact(slug,'payload.json')==p


@pytest.mark.parametrize('fault',['http','browser','manufacturer_vm','manufacturer_row','manufacturer_fetch'])
def test_mandatory_unrated_source_outage_preserves_five_candidates(monkeypatch,tmp_path,fault):
    import requests
    import manufacturer_research as mr
    import product_sources as ps
    from unittest.mock import Mock
    from contextlib import ExitStack
    monkeypatch.setattr(gr,'JOBS_ROOT',tmp_path/'jobs')
    monkeypatch.setattr(gr,'STATE_ROOT',tmp_path)
    monkeypatch.setattr(gr,'EVENTS_PATH',tmp_path/'events.jsonl')
    monkeypatch.setattr(gr,'EXECUTION_EVENTS_PATH',tmp_path/'execution-events.jsonl')
    topic={**TOPIC,'slug':'mandatory-source-retry','candidate_first':True}
    rows=[product(i,'feature '+str(i),100*i) for i in range(1,7)]
    rows[-1]={**rows[-1],'review_count':0,'rating':None,'sources':[]}
    zero=rows[-1]
    with ExitStack() as stack:
        def mock(target,**kwargs):return stack.enter_context(patch(target,**kwargs))
        mock('growth_role_business._git',return_value='fixture')
        mock('analytics_feedback.load_feedback',return_value={})
        mock('growth_role_business.rank_candidates',side_effect=lambda x,y:x)
        discovery=mock('growth_role_business.discover_products',return_value=rows)
        mock('growth_role_business._verified_product',side_effect=lambda row,**kw:row)
        mock('product_candidate_registry.is_ng',return_value=False)
        if fault=='http':
            mock('product_sources.requests.get',side_effect=requests.Timeout('fixture http timeout'))
            mock('product_sources._fetch_item_via_browser',return_value=None)
        elif fault=='browser':
            mock('product_sources.requests.get',return_value=Mock(status_code=503,url='https://www.amazon.co.jp/dp/'+zero['asin'],text='unavailable'))
            mock('product_sources._fetch_item_via_browser',side_effect=OSError('fixture browser unavailable'))
        else:
            mock('growth_role_business.fetch_amazon_item_source',return_value={'verified':True,'observed_review_count':0,'title':zero['amazon_title'],'brand':zero.get('brand','Example')})
            if fault=='manufacturer_vm':
                mock('manufacturer_research.subprocess.run',return_value=Mock(returncode=1,stdout=''))
            elif fault=='manufacturer_row':
                mock('manufacturer_research.subprocess.run',return_value=Mock(returncode=0,stdout=json.dumps({'items':[{'asin':zero['asin'],'urls':[],'search_completed':False}]})))
            else:
                mock('manufacturer_research.subprocess.run',return_value=Mock(returncode=0,stdout=json.dumps({'items':[{'asin':zero['asin'],'urls':['https://example.com/product'],'search_completed':True}]})))
                mock('product_sources.requests.get',side_effect=requests.Timeout('fixture official source timeout'))
        result=rs._create_job(cache_only=False,candidates=[topic],provider=None,admission=None)
        assert result['deferred']
    state=gr.load_job(topic['slug'])
    progress=gr.read_artifact(topic['slug'],'product-search-progress.json')
    assert state['status']=='ACTIVE' and state['provider_retry']['role']=='product'
    assert state.get('consecutive_quality_failures',0)==0
    assert len(progress['candidates'])==5
    assert zero['asin'] not in progress['discovery_trace']['examined_asins']
    assert zero['asin'] in {p['asin'] for p in progress['raw_candidates']}


@pytest.mark.parametrize('boundary',['journal','remediation','state'])
def test_real_product_rejection_commit_never_excludes_without_ng(monkeypatch,tmp_path,boundary):
    from quality_fixtures import independent
    slug,p,e=_common_job(monkeypatch,tmp_path,'product')
    gr.request_product_verification(slug,e,['p2'],'fixture exact concern')
    current=gr.read_artifact(slug,'evidence.json')
    receipt=independent(current)
    receipt['review']['products'][1]['topic_fit']=False
    receipt['review']['products'][1]['reason']='fixture confirmed wrong identity'
    gr._atomic_json(gr.STATE_ROOT/'quality-failure-streak.json',{'count':9,'recent_slugs':[slug]})
    atomic=gr._atomic_json;fired=False
    def save(path,value):
        nonlocal fired
        hit=(boundary=='journal' and path==gr.STATE_ROOT/'quality-failure-streak.json' and value.get('pending_quality_transition')
             or boundary=='remediation' and path==gr.job_dir(slug)/'product-qa-remediation.json' and value.get('needs_remediation_asins')
             or boundary=='state' and path==gr.state_path(slug) and value.get('quality_transition_id'))
        if hit and not fired:
            fired=True;raise OSError('fixture interruption '+boundary)
        return atomic(path,value)
    with patch.object(b,'independent_review',return_value=receipt),patch('comparison_acceptance.machine_pair_screen',return_value=[]),patch.object(gr,'_atomic_json',side_effect=save):
        with pytest.raises(OSError):
            b._verify_writer_product_return(slug,gr.read_artifact(slug,'product-qa-remediation.json'))
    assert fired
    state=gr.load_job(slug)
    if boundary=='journal':
        assert state['consecutive_quality_failures']==9 and state['provider_retry']['role']=='product'
        assert not gr.read_artifact(slug,'product-qa-remediation.json').get('needs_remediation_asins')
        assert gr.read_artifact(slug,'evidence.json')==current
    else:
        assert state['status']=='FAILED' and state['consecutive_quality_failures']==10
        assert gr.read_artifact(slug,'product-qa-remediation.json')['needs_remediation_asins']==[e['products'][1]['asin']]
    assert gr.read_artifact(slug,'payload.json')==p


@pytest.mark.parametrize('boundary',['journal','receipt','state'])
def test_real_designer_ng_commit_keeps_image_until_rejection_is_durable(monkeypatch,tmp_path,boundary):
    import hashlib
    from PIL import Image
    from eyecatch_visual_qa import EyecatchVisualRejection
    slug,p,e=_common_job(monkeypatch,tmp_path,'designer')
    gr._atomic_json(gr.STATE_ROOT/'quality-failure-streak.json',{'count':9,'recent_slugs':[slug]})
    def generate(**kw):
        Image.new('RGB',(1536,1024),'white').save(kw['output'])
        return {'width':1536,'height':1024,'image_sha256':hashlib.sha256(kw['output'].read_bytes()).hexdigest()}
    atomic=gr._atomic_json;fired=False
    def save(path,value):
        nonlocal fired
        hit=(boundary=='journal' and path==gr.STATE_ROOT/'quality-failure-streak.json' and value.get('pending_quality_transition')
             or boundary=='receipt' and path==gr.job_dir(slug)/'eyecatch-receipt.json' and (value.get('visual_qa') or {}).get('verdict')=='FAIL'
             or boundary=='state' and path==gr.state_path(slug) and value.get('quality_transition_id'))
        if hit and not fired:
            fired=True;raise OSError('fixture interrupted '+boundary)
        return atomic(path,value)
    with patch('unified_article_review.publication_review'),patch('eyecatch_router.ensure_routed_eyecatch',side_effect=generate),patch('eyecatch_visual_qa.review_image',side_effect=EyecatchVisualRejection('visual QA failed: wrong subject')),patch.object(pub,'record_execution'),patch.object(pub,'record_context_quality'),patch.object(gr,'_atomic_json',side_effect=save):
        result=_common_dispatch('designer',slug)
    assert fired and not result['ok']
    state=gr.load_job(slug)
    if boundary=='journal':
        assert state['consecutive_quality_failures']==9 and state['provider_retry']['role']=='reviewer'
        assert gr.pending_eyecatch_visual(slug)
    else:
        assert state['status']=='FAILED' and state['consecutive_quality_failures']==10
        assert gr.read_artifact(slug,'eyecatch-receipt.json')['visual_qa']['verdict']=='FAIL'
    assert gr.read_artifact(slug,'payload.json')==p
