"""Additional boundary tests from the independent changed-line inventory."""
import copy, io, json, subprocess, sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch
import pytest
import growth_recovery as gr
import growth_role_business as b
import role_execution_writer as rw
import role_stage_exec as rs
from quality_fixtures import independent
from test_production_independent_acceptance_20261207 import isolated,new_job,image_proof
from test_candidate_first_20261201 import TOPIC,product,grouped,planned_materialize,evidence
from candidate_first import materialize,materialize_replacement,InvalidGroupingOutput


@pytest.mark.parametrize('fault',['nonobject','group_nonobject','group_duplicate','entry_nonobject'])
def test_grouping_shape_errors_never_count_candidate_shortage(fault):
    rows=[product(i,'source facts '+str(i),100*i) for i in range(1,9)]
    plan=grouped(rows)
    if fault=='nonobject':plan=[]
    elif fault=='group_nonobject':plan['groups'][0]=[]
    elif fault=='group_duplicate':plan['groups'][1]['id']=plan['groups'][0]['id']
    else:plan['groups'][0]['products'][0]=[]
    with patch('planning_runtime.plan_candidate_groups',return_value=(plan,{})):
        with pytest.raises(InvalidGroupingOutput):
            materialize(TOPIC,rows)


@pytest.mark.parametrize('fault',['missing_group','no_rejected','not_enough','popular','bad_shape','bad_mode','bad_group','bad_entries','reused','fake_quote','price_old'])
def test_replacement_replans_without_fixed_previous_group(fault):
    rows=[product(i,'source facts '+str(i),100*i) for i in range(1,10)]
    topic,six,selection=planned_materialize(rows,grouped(rows))
    previous=evidence(topic,six,selection)
    excluded={six[2]['asin']}
    proposal=grouped(rows,indexes=((6,3),(4,5)))
    if fault=='missing_group':previous['selection']={}
    elif fault=='no_rejected':excluded=set()
    elif fault=='not_enough':rows=rows[:6]
    elif fault=='popular':
        excluded={six[0]['asin']};proposal={'mode':'standard','groups':[]}
    elif fault=='bad_shape':proposal=[]
    elif fault=='bad_mode':proposal={'mode':'invalid','groups':[]}
    elif fault=='bad_group':proposal['groups'][0]=[]
    elif fault=='bad_entries':proposal['groups'][0]['products']=[[],{}]
    elif fault=='reused':proposal=grouped(rows,indexes=((0,3),(4,5)))
    elif fault=='fake_quote':proposal['groups'][0]['products'][0]['quote']='invented'
    elif fault=='price_old':
        proposal=grouped(rows,mode='price',ids=('price_lower','price_higher'),labels=('low','high'),indexes=((3,4),(7,8)))
    old=copy.deepcopy(previous)
    with patch('planning_runtime.plan_candidate_groups',return_value=(proposal,{})):
        if fault in {'missing_group','popular'}:
            final,repaired,selected=materialize_replacement(topic,rows,previous,excluded)
            assert not excluded & {p['asin'] for p in repaired}
            assert len({p['asin'] for p in repaired})==6
            assert selected['grouping_mode']==('standard' if fault=='popular' else 'features')
        elif fault in {'no_rejected','not_enough','price_old'}:
            with pytest.raises(ValueError):materialize_replacement(topic,rows,previous,excluded)
        else:
            with pytest.raises(InvalidGroupingOutput):materialize_replacement(topic,rows,previous,excluded)
    assert previous==old


@pytest.mark.parametrize('kind',['valid','ambiguous','old_price','wrong_image','signin','robot','wrong_item'])
def test_exact_amazon_item_source_actual_html_parser(isolated,kind):
    import product_sources as ps
    from requests import Response
    asin='B012345678'
    title='Example ABC123 exact product'
    url='https://www.amazon.co.jp/dp/'+asin
    image='https://m.media-amazon.com/images/I/exact.jpg'
    html=f'<div id="productTitle">{title}</div><div id="feature-bullets">{asin} exact fact</div><img id="landingImage" src="{image}"><div id="corePrice_feature_div"><span class="a-price"><span class="a-offscreen">&#165;1,200</span></span></div>'
    if kind=='ambiguous':html=html.replace('</div>', '</div>',1)+ '<div id="corePriceDisplay_desktop_feature_div"><span class="a-price"><span class="a-offscreen">&#165;2,000</span></span></div>'
    if kind=='old_price':html=html.replace('class="a-price"','class="a-price a-text-price"')
    if kind=='wrong_image':html=html.replace(image,'https://example.test/bad.jpg')
    if kind=='signin':url='https://www.amazon.co.jp/ap/signin'
    if kind=='robot':html='<html>robot challenge</html>'
    if kind=='wrong_item':url='https://www.amazon.co.jp/dp/B000000000'
    reply=Mock(status_code=200,url=url,text=html)
    with patch.object(ps.requests,'get',return_value=reply),patch.object(ps,'_fetch_item_via_browser',return_value={'status_code':200,'url':url,'text':html}):
        if kind in ('signin','robot'):
            with pytest.raises(ps.SourceTemporarilyUnavailable):ps.fetch_amazon_item_source(asin,title,review_status=True)
            return
        row=ps.fetch_amazon_item_source(asin,title,include_image=True,include_price=True)
    if kind=='wrong_item':assert row is None;return
    assert row['verified'] and row['title']==title
    if kind in ('ambiguous','old_price'):assert 'observed_price' not in row
    else:assert row['observed_price']==1200 and row['candidate_price_source']=='amazon_jp_listing'
    if kind=='wrong_image':assert 'image_url' not in row
    else:assert row['image_url']==image


@pytest.mark.parametrize('fault',['timeout','missing_row'])
def test_mandatory_manufacturer_search_incomplete_is_not_absence(isolated,fault):
    import manufacturer_research as mr
    from product_sources import SourceTemporarilyUnavailable
    rows=[{'asin':'B012345678','brand':'Example','amazon_title':'Example ABC123 exact product','sources':[]}]
    err=subprocess.TimeoutExpired('fixture',1)
    cm=patch.object(mr.subprocess,'run',side_effect=err) if fault=='timeout' else patch.object(mr.subprocess,'run',return_value=Mock(returncode=0,stdout='{"items":[]}'))
    with cm,pytest.raises(SourceTemporarilyUnavailable):
        mr.research_selected(rows,exact_identity=True)


@pytest.mark.parametrize('fault',['process','bad_pair','pair_missing','identity_missing','identity_duplicate','valid_pair','unknown_pair'])
def test_visual_review_pair_contract_is_closed(isolated,fault):
    from PIL import Image
    import product_image_audit as ia
    slug,p,e=new_job()
    products=e['products']
    buf=io.BytesIO();Image.new('RGB',(64,64),'white').save(buf,format='PNG')
    images={x['ref']:buf.getvalue() for x in products}
    pairs=[{'left':'p1','right':'p2','reasons':['visual_similarity_dhash_0']}]
    response={'identities':[{'ref':x['ref'],'verdict':'PASS','reason':'fixture exact'} for x in products],
        'pairs':[{'left':'p1','right':'p2','verdict':'PASS','reason':'fixture distinct','invalid_refs':[]}]}
    if fault=='bad_pair':response['pairs'][0]['invalid_refs']=['p3']
    if fault=='pair_missing':response['pairs']=[]
    if fault=='identity_missing':response['identities'].pop()
    if fault=='identity_duplicate':response['identities'][1]=copy.deepcopy(response['identities'][0])
    if fault=='unknown_pair':response['pairs'][0]['verdict']='UNKNOWN'
    def model(cmd,**kw):
        if fault=='process':return Mock(returncode=1,stderr='fixture unavailable')
        Path(cmd[cmd.index('--output-last-message')+1]).write_text(json.dumps(response))
        return Mock(returncode=0,stderr='')
    with patch('api_role_binding.require_codex_settings',return_value=('fixture','low')),patch('core_codex_environment.prepare',return_value=(None,{},[])),patch('core_codex_environment.command_with_policy',side_effect=lambda cmd,policy:cmd),patch('subprocess.run',side_effect=model):
        if fault in {'valid_pair','unknown_pair'}:
            result=ia.review_similar_products(products,images,pairs)
            assert result['pairs']==response['pairs'] and len(result['identities'])==6
        else:
            with pytest.raises(RuntimeError,match='product image reviewer runtime'):
                ia.review_similar_products(products,images,pairs)


@pytest.mark.parametrize('role',['writer','reviewer'])
@pytest.mark.parametrize('fault',['missing_image','stale_evidence','missing_audit'])
def test_actual_role_preflight_routes_exact_product_fault_without_model(isolated,role,fault):
    slug,p,e=new_job()
    if fault=='missing_image':
        e['products'][1]['image_url']=''
        gr.write_artifact(slug,'evidence.json',e)
    elif fault=='stale_evidence':
        e['product_acceptance']['evidence_sha256']='stale'
        gr.write_artifact(slug,'evidence.json',e)
    else:gr.write_artifact(slug,'product-image-audit.json',{})
    with patch('writer_runtime.invoke_writer') as writer,patch('semantic_review.independent_review') as review:
        with pytest.raises(b.GrowthRuntimeError):
            rw.writer(slug) if role=='writer' else rw.reviewer(slug,{})
        writer.assert_not_called();review.assert_not_called()
    assert rs._inspect(slug,cache_only=True)['action']=='product'
    assert gr.load_job(slug).get('consecutive_quality_failures',0)==0
    assert gr.read_artifact(slug,'payload.json')==p


@pytest.mark.parametrize('fault',['explicit','malformed','io','evaluator','independent_claim','product_safety','product_evidence'])
def test_actual_reviewer_distinguishes_quality_and_operational_failure(isolated,fault):
    from editorial_plan_review import EditorialPlanError
    from independent_quality_gate import QualityGateError
    slug,p,e=new_job()
    gr.write_artifact(slug,'gate-feedback.json',{'review_resume':{'payload_sha256':__import__('comparison_acceptance').digest(p),'evidence_sha256':__import__('comparison_acceptance').digest(__import__('comparison_acceptance').evidence_content(e))}})
    gr.write_artifact(slug,'state.json',{**gr.load_job(slug),'consecutive_quality_failures':2})
    qa={'overall_pass':True}
    if fault=='evaluator':qa={'overall_pass':False,'evaluation_exception':'fixture failure'}
    from contextlib import ExitStack
    with ExitStack() as stack:
        def mock(target,**kw):return stack.enter_context(patch(target,**kw))
        mock('semantic_review.independent_review',return_value=independent(e,p))
        mock('role_execution_writer.evaluate_candidate',return_value=('',[],qa))
        mock('role_execution_writer.record_execution')
        mock('role_execution_writer.record_context_quality')
        if fault in ('explicit','malformed'):
            mock('editorial_plan_review.independent_plan_review',side_effect=EditorialPlanError('fixture plan verdict',receipt={},quality_failure=fault=='explicit'))
        elif fault=='io':
            mock('editorial_plan_review.independent_plan_review',side_effect=OSError('fixture plan write'))
        elif fault in ('independent_claim','product_safety','product_evidence'):
            mock('editorial_plan_review.independent_plan_review',return_value={})
            gate={'independent_claim':'claim','product_safety':'product_safety','product_evidence':'evidence'}[fault]
            mock('independent_quality_gate.issue_receipts',side_effect=QualityGateError(gate,['fixture confirmed issue']))
            mock('safety_recall.unsafe_products',return_value=([{'asin':e['products'][1]['asin'],'status':'RECALL'}],[]))
        with pytest.raises(b.GrowthRuntimeError):rw.reviewer(slug,{})
    s=gr.load_job(slug)
    if fault in ('explicit','independent_claim'):
        assert s['consecutive_quality_failures']==3 and s['current_stage']=='QA_FAILED'
        assert rs._inspect(slug,cache_only=True)['action']=='writer'
    elif fault in ('product_safety','product_evidence'):
        assert s['consecutive_quality_failures']==2 and rs._inspect(slug,cache_only=True)['action']=='product'
    else:
        assert s['consecutive_quality_failures']==2 and s['provider_retry']['role']=='reviewer'
    assert gr.read_artifact(slug,'payload.json')==p


@pytest.mark.parametrize('fault',['torn_tail','complete_no_newline','complete_corrupt'])
def test_review_arrival_actual_log_interruption_preserves_committed_events(isolated,fault):
    from adaptive_publish import AdaptivePublishController,AdaptivePublishError
    tmp,repo=isolated
    c=AdaptivePublishController(repo)
    c.record_ceo_review_arrival('first','hash-first',source='runtime')
    old=c.feedback()[0]
    path=c.feedback_path
    prefix=path.read_bytes()
    if fault=='torn_tail':
        path.write_bytes(prefix+b'{"slug":"'+bytes([0xe3,0x81]))
    elif fault=='complete_no_newline':
        path.write_bytes(prefix.rstrip(b'\n'))
    else:
        path.write_bytes(prefix+b'{"invalid":\n')
        with pytest.raises(AdaptivePublishError):c.record_ceo_review_arrival('next','hash-next',source='runtime')
        assert path.read_bytes()==prefix+b'{"invalid":\n'
        return
    assert c.feedback()==[old]
    c.record_ceo_review_arrival('next','hash-next',source='runtime')
    rows=c.feedback()
    assert len(rows)==2 and rows[0]==old and rows[1]['slug']=='next'
    assert all(json.loads(line) for line in path.read_bytes().splitlines())


def test_returned_review_projection_recovered_after_later_review_registered(isolated):
    import unified_article_review as ur
    from adaptive_publish import AdaptivePublishController
    from ai_management_os.local import ceo_review_decision as dispatch
    tmp,repo=isolated
    slug,p,e=new_job()
    with patch.object(AdaptivePublishController,'record_ceo_review_arrival',side_effect=OSError('feedback interrupted')):
        old=gr.save_writer_result(slug,payload=p,qa={'overall_pass':True},findings=[],feedback={},metadata={},passed=True)['review_id']
        dispatch.complete(tmp/'registry',old,'差戻し','fixture',{},reviewer_role='coo',reviewer_identity='audit-fixture')
        gr.write_artifact(slug,'acceptance.json',independent(e,p))
        new=gr.save_writer_result(slug,payload=p,qa={'overall_pass':True},findings=[],feedback={},metadata={},passed=True)['review_id']
    assert old!=new
    assert not AdaptivePublishController(repo).feedback()
    result=ur.reconcile_pending([gr.load_job(slug)],register_missing=False)
    assert not result['errors']
    actual=AdaptivePublishController(repo).feedback()
    assert {x['review_id'] for x in actual}=={old,new}
    assert len(actual)==2


def test_recovered_arrival_original_runtime_source_not_later_legacy_binding(isolated):
    import unified_article_review as ur
    from adaptive_publish import AdaptivePublishController
    tmp,repo=isolated
    slug,p,e=new_job()
    with patch.object(AdaptivePublishController,'record_ceo_review_arrival',side_effect=OSError('feedback interrupted')):
        rid=gr.save_writer_result(slug,payload=p,qa={'overall_pass':True},findings=[],feedback={},metadata={},passed=True)['review_id']
    state=gr.load_job(slug)
    gr._save_state({**state,'source':'legacy_repair','current_stage':'PUBLISHED','status':'PUBLISHED'},event='LEGACY_THEME_ONLY_SOURCE_BOUND')
    result=ur.reconcile_pending([gr.load_job(slug)],register_missing=False)
    assert not result['errors']
    row=AdaptivePublishController(repo).feedback()[0]
    assert row['review_id']==rid and row['source']=='runtime'


@pytest.mark.parametrize('fault',['type','empty','wrong_slug','stale','draft','terminal'])
def test_invalid_product_commit_cannot_overwrite_existing_evidence(isolated,fault):
    slug,p,e=new_job()
    pending={'topic':gr.read_artifact(slug,'topic.json'),'evidence':e,'selection':gr.read_artifact(slug,'selection.json'),'probes':[],'pool':e['products']}
    progress={'complete':False,'commit_pending':pending}
    if fault=='type':progress=['bad']
    elif fault=='empty':progress['commit_pending']={}
    elif fault=='wrong_slug':pending['topic']['slug']='other'
    elif fault=='stale':pending['evidence']={**e,'product_acceptance':{}}
    elif fault=='terminal':gr.discard(slug,'fixture')
    gr.write_artifact(slug,'product-search-progress.json',progress)
    original=gr.read_artifact(slug,'evidence.json')
    with pytest.raises(b.GrowthRuntimeError):b.commit_fresh_product_selection(slug)
    assert gr.read_artifact(slug,'evidence.json')==original
    assert gr.read_artifact(slug,'payload.json')==p
    assert gr.read_artifact(slug,'product-search-progress.json')==progress


@pytest.mark.parametrize('kind',['stale_acceptance','source_missing','source_unavailable'])
def test_exact_product_integrity_repair_preserves_unaffected_facts(isolated,kind):
    slug,p,e=new_job()
    old=copy.deepcopy(e)
    if kind!='stale_acceptance':
        # Use a malformed verified source, not merely an absent optional source.
        e['products'][1]['sources']=[{'verified':True,'url':'not-a-valid-url','excerpt':'source text'}]
    else:e['product_acceptance']['evidence_sha256']='stale'
    gr.write_artifact(slug,'evidence.json',e)
    gr.request_product_verification(slug,e,[],'exact integrity check',integrity=True)
    request=gr.read_artifact(slug,'product-qa-remediation.json')
    source=old['products'][1]['sources'][0]
    with patch.object(b,'fetch_amazon_item_source',return_value=None if kind=='source_unavailable' else source) as fetch,patch.object(b,'independent_review',side_effect=lambda evidence,**kw:independent(evidence)):
        if kind=='source_unavailable':
            with pytest.raises(b.GrowthRuntimeError):b._verify_writer_product_return(slug,request)
            assert gr.load_job(slug)['provider_retry']['role']=='product'
            assert gr.read_artifact(slug,'evidence.json')['products']==e['products']
            return
        assert b._verify_writer_product_return(slug,request) is False
        if kind=='stale_acceptance':fetch.assert_not_called()
        else:fetch.assert_called_once_with(e['products'][1]['asin'],e['products'][1]['amazon_title'])
    current=gr.read_artifact(slug,'evidence.json')
    assert not b.product_issues(current)
    for i in (0,2,3,4,5):assert current['products'][i]==old['products'][i]
    assert gr.read_artifact(slug,'payload.json')==p
    assert not gr.read_artifact(slug,'product-blocker.json').get('needs_product_reselection')


@pytest.mark.parametrize('fault',['identity','pair','ambiguous','stale_evidence'])
def test_product_image_return_exact_identity_and_no_false_quality(isolated,fault):
    slug,p,e=new_job()
    gr.write_artifact(slug,'product-image-audit.json',{})
    if fault=='stale_evidence':
        e['product_acceptance']['evidence_sha256']='stale'
        gr.write_artifact(slug,'evidence.json',e)
    proof={'status':'REVIEW_REQUIRED','issues':[],'identity_checks':[],'visual_checks':[],'hard_fail_pairs':[],'suspect_pairs':[]}
    if fault=='identity':
        proof['identity_checks']=[{'ref':'p2','verdict':'FAIL','reason':'different exact identity'}]
    if fault=='pair':
        proof['hard_fail_pairs']=[{'left':'p1','right':'p2','reasons':['same_image_bytes']}]
    if fault=='ambiguous':
        proof['suspect_pairs']=[{'left':'p1','right':'p2','reasons':['visual_similarity_dhash_0']}]
        proof['visual_checks']=[{'left':'p1','right':'p2','verdict':'UNKNOWN','reason':'ambiguous image identity','invalid_refs':[]}]
    with patch('product_image_audit.audit_remote_product_images',return_value=proof) as audit,patch.object(b,'fetch_amazon_item_source',return_value=None):
        if fault=='stale_evidence':
            with pytest.raises(b.GrowthRuntimeError):b.ensure_product_images(slug)
        else:b.ensure_product_images(slug)
    state=gr.load_job(slug)
    if fault in ('identity','pair'):
        assert state['consecutive_quality_failures']==1
        assert gr.read_artifact(slug,'product-qa-remediation.json')['needs_remediation_asins']==[e['products'][1]['asin']]
    else:assert state.get('consecutive_quality_failures',0)==0
    if fault=='stale_evidence':audit.assert_not_called()
    if fault=='ambiguous':
        assert state['current_stage']=='WRITER_PENDING'
        assert gr.read_artifact(slug,'product-qa-remediation.json')['needs_remediation_asins']==[e['products'][1]['asin']]
        assert gr.read_artifact(slug,'product-blocker.json')['needs_product_reselection']
    assert gr.read_artifact(slug,'payload.json')==p


@pytest.mark.parametrize('kind',['hash','size','receipt_dimensions','valid'])
def test_generated_image_checkpoint_validates_bytes_and_dimensions(isolated,kind):
    from PIL import Image
    import hashlib
    tmp,_=isolated
    slug,p,e=new_job()
    image=tmp/'image.png';Image.new('RGB',(16,16) if kind=='size' else (1536,1024),'white').save(image)
    receipt={'image_sha256':hashlib.sha256(image.read_bytes()).hexdigest(),'width':1536,'height':1024}
    if kind=='hash':receipt['image_sha256']='not-the-image'
    elif kind=='receipt_dimensions':receipt['width']=100
    if kind=='valid':
        actual=gr.checkpoint_eyecatch_visual(slug,receipt,image,p,e)
        assert actual==gr.pending_eyecatch_visual(slug)
        assert (gr.job_dir(slug)/'eyecatch.png').read_bytes()==image.read_bytes()
    else:
        with pytest.raises(RuntimeError):gr.checkpoint_eyecatch_visual(slug,receipt,image,p,e)
        assert not gr.pending_eyecatch_visual(slug)
        assert not (gr.job_dir(slug)/'eyecatch.png').exists()


def test_no_fresh_theme_is_not_a_planner_outage(isolated):
    slug,p,e=new_job()
    from growth_recovery import NoFreshTheme
    with patch('analytics_feedback.load_feedback',return_value={}),patch('planning_runtime.rank_candidates',side_effect=lambda rows,feedback,**kwargs:rows):
        with pytest.raises(NoFreshTheme) as error:
            rs._plan(provided=[{'slug':slug}],exclude=[])
    assert gr.handle_role_failure('planning','',error.value) is None
    assert not gr.provider_wait_roles(gr.all_jobs())
    with pytest.raises(ValueError,match='already has a durable job'),patch.object(b,'_git',return_value='fixture'),patch('analytics_feedback.load_feedback',return_value={}):
        rs._create_job(cache_only=False,candidates=[{'slug':slug,'candidate_first':True}],provider=None,admission=None)
    assert gr.read_artifact(slug,'payload.json')==p


@pytest.mark.parametrize('fault',['invalid_json','wrong_type','revision_conflict'])
def test_publication_dispatch_is_independent_of_upstream_quality_journal(isolated,fault,capsys):
    slug,p,e=new_job('journal-bad')
    healthy,_,_=new_job('publication-ready')
    gr.set_stage(healthy,'PUBLISH_PENDING')
    journal=gr.STATE_ROOT/'quality-failure-streak.json'
    if fault=='invalid_json':raw=b'{"pending_quality_transition":'
    elif fault=='wrong_type':raw=b'[]'
    else:
        raw=json.dumps({'count':1,'pending_quality_transition':{
            'state':{**gr.load_job(slug),'quality_transition_id':'obsolete'},
            'prior_revision':'wrong-revision','event':{},'artifacts':{}}}).encode()
    journal.write_bytes(raw)
    old=gr.load_job(slug)
    # The actual production selector still refuses inconsistent shared quality state.
    with pytest.raises((ValueError,RuntimeError)):
        gr.eligible_job(lane='production')
    # No upstream cooldown inspection is needed in the publication subprocess.
    with patch.object(sys,'argv',['role_stage_exec.py','--role','state_queue']),patch.object(sys,'stdin',io.StringIO('{"lane":"publication"}')),patch.object(gr,'provider_wait_roles',side_effect=AssertionError('upstream cooldown scan')):
        rs.main()
    reply=json.loads(capsys.readouterr().out)
    assert reply['ok'] and reply['result']['eligible']['slug']==healthy
    assert journal.read_bytes()==raw and gr.load_job(slug)==old


def test_writer_product_replacement_preserves_unaffected_text(isolated):
    slug,p,e=new_job()
    gr.write_artifact(slug,'gate-feedback.json',{'product_replacement_refs':['p2']})
    replacement=copy.deepcopy(p)
    replacement['products'][0]['description']+=' Unrelated rewrite.'
    replacement['products'][1]['description']+=' Replacement-specific correction.'
    # Product role already owns the evidence and image receipt. Writer may
    # only merge the identified replacement card into the accepted prior draft.
    with patch('writer_runtime.invoke_writer',return_value=(replacement,{})):
        rw.writer(slug)
    final=gr.read_artifact(slug,'payload.json')
    assert final['products'][1]==replacement['products'][1]
    for i in (0,2,3,4,5):
        assert final['products'][i]==p['products'][i]
    assert gr.reviewer_resume(slug)


@pytest.mark.parametrize('fault',['grouped_resume','planner_wait','product_wait','planner_error','recall','safety_unavailable'])
def test_candidate_first_group_checkpoint_and_causal_retries(isolated,fault):
    from planning_runtime import PlanningError
    from safety_government_feed import GovernmentFeedUnavailable
    from comparison_acceptance import digest
    slug,_,_=new_job(TOPIC['slug'])
    topic={**TOPIC,'slug':slug}
    rows=[product(i,'source facts '+str(i),100*i) for i in range(1,10)]
    gr.write_artifact(slug,'product-search-progress.json',{'fresh_in_progress':True,'candidates':rows})
    plan={'mode':'standard','groups':[]}
    calls=[]
    def recall(six):
        calls.append([r['asin'] for r in six])
        if fault=='safety_unavailable':return ([{'status':'NOT_CHECKED','asin':six[0]['asin']}],{})
        if fault=='recall' and len(calls)==1:return ([{'status':'RECALL','asin':six[0]['asin']}],{})
        return [],{}
    def group(t,pool,**kw):
        if fault=='planner_error':raise PlanningError('fixture planner unavailable')
        return plan,{}
    def wait(slug,role):return fault==role.replace('planning','planner')+'_wait'
    if fault=='grouped_resume':
        final,six,selection=planned_materialize(rows,plan)
        gr.write_artifact(slug,'product-search-progress.json',{'fresh_in_progress':True,'candidates':rows,
            'grouped_pool_revision':digest(rows),'grouped':{'topic':final,'products':six,'selection':selection}})
    with patch('candidate_first.collect',return_value=(rows,{})),patch('planning_runtime.plan_candidate_groups',side_effect=group) as planner,patch('growth_recovery.defer_if_provider_waiting',side_effect=wait),patch('safety_recall.unsafe_products',side_effect=recall),patch.object(b,'independent_review',side_effect=lambda e:independent(e)):
        if fault in ('planner_wait','product_wait','planner_error','safety_unavailable'):
            error={'planner_wait':b.GrowthRuntimeError,'product_wait':b.GrowthRuntimeError,'planner_error':PlanningError,'safety_unavailable':GovernmentFeedUnavailable}[fault]
            with pytest.raises(error):b._select_candidate_first_topic(topic,{},cache_only=True)
            progress=gr.read_artifact(slug,'product-search-progress.json')
            assert progress['resume_stage']==('planner' if fault.startswith('planner') else 'product')
            if fault=='planner_wait':planner.assert_not_called()
            if fault=='planner_error':assert planner.call_count==1
            if fault in ('product_wait','safety_unavailable'):assert progress['grouped']['products']
            return
        final,six,probes=b._select_candidate_first_topic(topic,{},cache_only=True)
    assert len(six)==6
    assert final['_product_acceptance']
    if fault=='grouped_resume':planner.assert_not_called()
    if fault=='recall':assert len(calls)==2 and calls[0][0] not in calls[1]


@pytest.mark.parametrize('fault',['not_checked','no_identity','confirmed'])
def test_existing_safety_blocker_cannot_be_cleared_by_old_product_pass(isolated,fault):
    slug,p,e=new_job()
    gr.write_artifact(slug,'product-blocker.json',{'needs_product_reselection':True,'reasons':['safety: fixture recall verification']})
    flags=[] if fault=='no_identity' else [{'asin':e['products'][1]['asin'],'status':'NOT_CHECKED' if fault=='not_checked' else 'RECALL'}]
    with patch('safety_recall.unsafe_products',return_value=(flags,{})),patch.object(b,'_reselect_candidate_first') as reselection:
        if fault=='confirmed':
            b._reselect_products(slug,cache_only=True)
            assert gr.read_artifact(slug,'product-qa-remediation.json')['needs_remediation_asins']==[e['products'][1]['asin']]
            reselection.assert_called_once()
        else:
            with pytest.raises(b.GrowthRuntimeError):b._reselect_products(slug,cache_only=True)
            reselection.assert_not_called()
    assert gr.read_artifact(slug,'payload.json')==p
    if fault=='not_checked':assert gr.load_job(slug)['provider_retry']['role']=='product'
    assert gr.load_job(slug).get('consecutive_quality_failures',0)==0


def test_exact_product_replacement_receipt_preserves_prior_draft(isolated):
    slug,p,e=new_job()
    gr.write_artifact(slug,'gate-feedback.json',{'ceo_rework':'preserve review instruction','old':'discard stale QA'})
    changed=copy.deepcopy(e)
    changed['products'][1]['asin']='B000000099'
    changed['products'][1]['product_id']='AMZ-B000000099'
    changed['product_acceptance']=independent(changed)
    gr.replace_product_evidence(slug,changed,{},preserve_draft=True)
    assert gr.read_artifact(slug,'payload.json')==p
    feedback=gr.read_artifact(slug,'gate-feedback.json')
    assert feedback['product_replacement_refs']==['p2']
    assert feedback['ceo_rework']=='preserve review instruction'
    assert 'old' not in feedback


def test_reviewer_product_identity_return_is_not_writer_quality_failure(isolated):
    slug,p,e=new_job()
    receipt=independent(e,p)
    receipt['review']['needs_product_reselection']=True
    receipt['review']['products'][1]['topic_fit']=False
    receipt['review']['reason']='fixture exact wrong use case'
    with patch('semantic_review.independent_review',return_value=receipt):
        with pytest.raises(b.GrowthRuntimeError,match='Product/Evidence'):
            rw.reviewer(slug,{})
    assert gr.read_artifact(slug,'payload.json')==p
    assert gr.load_job(slug).get('consecutive_quality_failures',0)==0
    assert rs._inspect(slug,cache_only=True)['action']=='product'


@pytest.mark.parametrize('source',['valid','missing','unverified'])
def test_exact_price_refresh_requires_verified_observation(isolated,source):
    p=product(1)
    row={'verified':source!='unverified','observed_price':1234,'candidate_price_observed_at':'2026-12-07T03:00:00+00:00','candidate_price_source':'amazon_jp_listing'}
    with patch.object(b,'fetch_amazon_item_source',return_value=None if source=='missing' else row) as fetch:
        actual=b._refresh_replacement_price(p)
    fetch.assert_called_once_with(p['asin'],p['amazon_title'],include_price=True)
    assert actual==({k:row[k] for k in ('observed_price','candidate_price_observed_at','candidate_price_source')} if source=='valid' else None)


def test_arrival_legacy_same_day_projection_is_not_a_second_green(isolated):
    _,repo=isolated
    from adaptive_publish import AdaptivePublishController,AdaptivePublishError
    c=AdaptivePublishController(repo)
    row,_=c.record_ceo_review_arrival('legacy-shape','fixture-hash',source='runtime')
    again,_=c.record_ceo_review_arrival('legacy-shape','fixture-hash',source='runtime',
        review_id='unified:BU002-writer-legacy',submitted_at=row['evaluated_at'])
    assert again==row and len(c.feedback())==1
    with pytest.raises(AdaptivePublishError,match='timezone'):
        c.record_ceo_review_arrival('bad-date','fixture',review_id='new',submitted_at='2026-12-07T00:00:00')
    assert len(c.feedback())==1


@pytest.mark.parametrize('fault',['shape','reason'])
def test_editorial_plan_receipt_missing_structure_is_not_a_quality_verdict(fault):
    from editorial_plan_review import independent_plan_review, EditorialPlanError
    from comparison_acceptance import digest
    plan={'requirements':[{'source':'CEO','id':'C01','instruction':'retain exact comparison'}]}
    payload={'lead':'Specific comparison retained'}
    receipt={'schema':'sellemy-editorial-plan-review/v1','plan_hash':digest(plan),'payload_hash':digest(payload),
             'items':[{'id':'C01','verdict':'FAIL','article_quote':'Specific comparison','reason':''}]}
    if fault=='shape':receipt['items']=['not-a-receipt']
    with pytest.raises(EditorialPlanError) as err:
        independent_plan_review(plan,payload,judge=lambda _:receipt)
    assert not err.value.quality_failure


def test_initial_planner_failure_reuses_single_cooldown_without_new_job(isolated):
    assert gr.role_job_identity('fresh_create',request={'candidates':[{'slug':'actual-theme'}]})=='actual-theme'
    with pytest.raises(ValueError):gr.role_job_identity('fresh_create',request={'candidates':[{'slug':'../invalid'}]})
    first=gr.handle_role_failure('planning','',OSError('fixture outage'))
    second=gr.handle_role_failure('planning','',OSError('repeat'))
    assert first==second and first['unbound']
    assert gr.all_jobs()==[]
    assert len(gr.EXECUTION_EVENTS_PATH.read_text().splitlines())==1


def test_committed_domain_handoff_does_not_count_again_on_child_failure(isolated):
    slug,p,e=new_job()
    before=gr.role_failure_snapshot(slug)
    gr.request_product_verification(slug,e,['p2'],'fixture independent product defect',integrity=True)
    result=gr.handle_role_failure('reviewer',slug,OSError('process interrupted after handoff'),before=before,process_interrupted=True)
    assert result['recorded']
    assert not gr.load_job(slug).get('provider_retry')
    assert gr.load_job(slug).get('consecutive_quality_failures',0)==0
    assert rs._inspect(slug,cache_only=True)['action']=='product'


def test_scheduled_reservation_prevents_admission_over_daily_target(isolated):
    from adaptive_publish import AdaptivePublishController
    from zoneinfo import ZoneInfo
    _,repo=isolated
    c=AdaptivePublishController(repo)
    now=gr.utcnow().astimezone(ZoneInfo('Asia/Tokyo'))
    slots=c.current_state()['target_per_day']
    # Existing reservations already account for the whole daily quota.
    for i in range(slots):
        slug,_,_=new_job('reservation-'+str(i))
        slot=f'{i:02}:00'
        claim={'admission_id':now.date().isoformat()+'::'+slot,'slot':slot,'admitted_at':now.isoformat()}
        gr.write_artifact(slug,'scheduled-admission.json',claim)
        import adaptive_publish as ap
        ap._append_jsonl(c.admissions_path,claim)
    res=c.admit_scheduled(now)
    assert res['allowed'] is False and res['reason']=='daily_target_reserved'
    assert res['pending_count']==slots


@pytest.mark.parametrize('artifact,value',[('evidence.json',['invalid']),('qa.json',['invalid']),('gate-feedback.json',['invalid'])])
def test_invalid_artifact_must_not_block_healthy_production_selector(isolated,artifact,value):
    slug,p,e=new_job('a-malformed')
    gr.write_artifact(slug,artifact,value)
    other,_,_=new_job('z-healthy')
    assert gr.eligible_job(lane='production',excluded_slugs=(slug,))['slug']==other
    # Actual scheduler must inspect all candidates without raising.
    assert gr.eligible_job(lane='production') is not None
    assert gr.read_artifact(slug,artifact)==value


@pytest.mark.parametrize('boundary',['qa-certification.json','evidence.json','editorial-plan.json','gate-feedback.json'])
def test_image_repair_interrupted_after_evidence_commit_preserves_writer_handoff(isolated,boundary):
    from comparison_acceptance import digest,evidence_content
    import product_image_audit as ia
    slug,p,e=new_job()
    gr.write_artifact(slug,'gate-feedback.json',{'review_resume':{'payload_sha256':digest(p),'evidence_sha256':digest(evidence_content(e))}})
    gr.write_artifact(slug,'product-image-audit.json',{})
    replacement='https://m.media-amazon.com/images/I/repaired-fixture.jpg'
    candidate=copy.deepcopy(e);candidate['products'][1]['image_url']=replacement
    candidate['product_acceptance']=independent(candidate)
    bad={'status':'FAIL','issues':['p2: invalid image HTTP response (404)'],'identity_checks':[],'visual_checks':[],'hard_fail_pairs':[],'suspect_pairs':[]}
    real=gr.write_artifact
    def interrupt(s,n,v):
        if n==boundary:raise OSError('fixture interrupted after accepted image result')
        return real(s,n,v)
    with patch.object(ia,'audit_remote_product_images',side_effect=[bad,image_proof(candidate)]),patch.object(b,'fetch_amazon_item_source',return_value={'verified':True,'image_url':replacement}),patch.object(b,'independent_review',side_effect=lambda ev:independent(ev)),patch.object(b,'write_artifact',side_effect=interrupt),patch.object(gr,'write_artifact',side_effect=interrupt):
        with pytest.raises((OSError,b.GrowthRuntimeError)):b.ensure_product_images(slug)
    gr.recover_quality_transition()
    assert gr.read_artifact(slug,'payload.json')==p
    assert gr.read_artifact(slug,'evidence.json')['products'][1]['image_url']==replacement
    assert gr.reviewer_resume(slug), 'verified Writer draft lost at image-only repair boundary'
    assert rs._inspect(slug,cache_only=True)['action']=='reviewer'


@pytest.mark.parametrize('field,value',[('asin',[]),('asin',{}),('asin',None)])
def test_malformed_planner_assignment_type_is_output_error(isolated,field,value):
    rows=[product(i,'facts '+str(i)) for i in range(1,10)]
    plan=grouped(rows)
    plan['groups'][0]['products'][0][field]=value
    with patch('planning_runtime.plan_candidate_groups',return_value=(plan,{})):
        with pytest.raises(InvalidGroupingOutput):
            materialize(TOPIC,rows)


@pytest.mark.parametrize('fault',['shape','pair_ref','identity_ref','missing_url','bad_url','inconsistent'])
def test_image_receipt_invalid_inputs_rejected_without_stalling_scheduler(isolated,fault):
    import product_image_audit as ia
    slug,p,e=new_job()
    receipt=image_proof(e);products=copy.deepcopy(e['products'])
    if fault=='shape':products=[[]]
    elif fault=='pair_ref':receipt['suspect_pairs']=[{'left':[],'right':'p2'}]
    elif fault=='identity_ref':receipt['images'][0]['ref']=[]
    elif fault=='missing_url':products[0]['image_url']=''
    elif fault=='bad_url':products[0]['image_url']='https://[broken'
    else:
        # Real bytes and exact manifest; malformed model identity proof cannot pass.
        from PIL import Image
        import random
        data={}
        for i,prod in enumerate(products):
            prod['image_url']=f'https://m.media-amazon.com/images/I/fixture-{i}.png'
            rng=random.Random(100+i);buf=io.BytesIO();im=Image.new('RGB',(64,64))
            im.putdata([(rng.randrange(256),rng.randrange(256),rng.randrange(256)) for _ in range(4096)])
            im.save(buf,format='PNG');data[prod['image_url']]=buf.getvalue()
        with patch('requests.get',side_effect=lambda url,**kw:Mock(status_code=200,headers={'content-type':'image/png'},content=data[url])),patch.object(ia,'review_similar_products',return_value={'identities':[],'pairs':[]}):
            with pytest.raises(RuntimeError,match='inconsistent receipt'):
                ia.audit_remote_product_images(products,resolve_similar=True)
        return
    assert not ia.valid_image_receipt(receipt,products)
    if fault in ('missing_url','bad_url'):
        with patch('requests.get',return_value=Mock(status_code=404,headers={},content=b'')):
            result=ia.audit_remote_product_images(products,resolve_similar=True)
        assert result['status']=='FAIL'
    if fault=='bad_url':assert ia.canonical_image_url(products[0]['image_url'])==''


@pytest.mark.parametrize('fault',['blocked','repeat_product','stale_pending'])
def test_writer_output_checkpoint_only_valid_causal_stage(isolated,fault):
    from comparison_acceptance import digest,evidence_content
    slug,p,e=new_job()
    if fault=='repeat_product':
        gr.write_artifact(slug,'product-qa-remediation.json',{'writer_evidence_sha256':digest(evidence_content(e)),'writer_review_pending':False})
    if fault=='stale_pending':
        gr.write_artifact(slug,'gate-feedback.json',{'writer_pending_commit':{'payload_sha256':'wrong'}})
    output={'status':'BLOCKED','reasons':['p2 fixture unsupported'], 'needs_product_reselection':fault=='repeat_product'} if fault!='stale_pending' else p
    with patch('writer_runtime.invoke_writer',return_value=(output,{})) as invoke:
        if fault=='stale_pending':
            assert rw.writer(slug)['writer_ready']
            assert 'writer_pending_commit' not in invoke.call_args.kwargs['gate_feedback']
            assert gr.reviewer_resume(slug)
            rw.reset_review_artifacts(slug)
            assert not gr.reviewer_resume(slug)
        else:
            with pytest.raises(b.GrowthRuntimeError):rw.writer(slug)
            assert gr.load_job(slug).get('consecutive_quality_failures',0)==0
            if fault=='blocked':assert gr.load_job(slug)['provider_retry']['role']=='writer'
            else:assert gr.load_job(slug)['current_stage']=='PRODUCT_HOLD'
    assert gr.read_artifact(slug,'payload.json')==p


@pytest.mark.parametrize('fault',['missing','bad_status','wrong_hash','wrong_type'])
def test_eyecatch_pending_receipt_never_reuses_invalid_checkpoint(isolated,fault):
    from PIL import Image
    import hashlib
    tmp,_=isolated
    slug,p,e=new_job()
    path=tmp/'image.png';Image.new('RGB',(1536,1024),'white').save(path)
    receipt={'image_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'width':1536,'height':1024}
    pending=gr.checkpoint_eyecatch_visual(slug,receipt,path,p,e)
    if fault=='missing':(gr.job_dir(slug)/'eyecatch.png').unlink()
    elif fault=='bad_status':gr.write_artifact(slug,'eyecatch-receipt.json',{**pending,'pending_visual_qa':False,'visual_qa':{'verdict':'FAIL'}})
    elif fault=='wrong_hash':gr.write_artifact(slug,'eyecatch-receipt.json',{**pending,'image_sha256':'bad'})
    else:gr.write_artifact(slug,'eyecatch-receipt.json',['bad'])
    assert gr.pending_eyecatch_visual(slug) is None


@pytest.mark.parametrize('fault',['timeout','bad_receipt','persistence','interrupt'])
def test_role_process_boundary_reports_failure_not_success(isolated,fault):
    import role_stage_client as client
    context=('fixture',{'source':'runtime'})
    proc=Mock(returncode=0,pid=123)
    if fault=='timeout':
        proc.communicate.side_effect=[subprocess.TimeoutExpired('fixture',1),('','')]
        with patch.object(client,'_stop') as stop,pytest.raises(client.RoleStageFailure) as ex:
            client._collect(proc,'writer',{})
        stop.assert_called_once_with(proc,force=True)
        assert ex.value.details['interrupted']
    elif fault=='bad_receipt':
        proc.communicate.return_value=('{"ok":"true"}','')
        with pytest.raises(client.RoleStageFailure) as ex:client._collect(proc,'writer',{})
        assert ex.value.details['interrupted']
    elif fault=='persistence':
        with patch.object(client,'_start',side_effect=OSError('fixture storage unavailable')):
            with pytest.raises(client.RoleStageFailure) as ex:
                client._execute_with_failure('writer',context,{},lambda:(_ for _ in ()).throw(OSError('child unavailable')))
        assert 'fixture storage unavailable' in ex.value.details['failure_persistence_error']
    else:
        with patch.object(client,'_record_interruption') as persist,pytest.raises(KeyboardInterrupt):
            client._execute_with_failure('writer',context,{},lambda:(_ for _ in ()).throw(KeyboardInterrupt()))
        persist.assert_called_once()


@pytest.mark.parametrize('result',['complete','robot','timeout','error','found'])
def test_vm_manufacturer_search_distinguishes_completed_empty_and_unavailable(isolated,capsys,result):
    import types
    # Import the actual VM entrypoint; only the remote browser interface is a fixture.
    browser=Mock();page=browser.new_page.return_value
    page.locator.return_value.count.return_value=1 if result=='complete' else 0
    page.locator.return_value.all.return_value=[]
    if result=='found':
        anchor=Mock();anchor.get_attribute.return_value='https://maker.example.test/item'
        page.locator.return_value.all.return_value=[anchor]
    if result=='timeout':page.goto.side_effect=TimeoutError('fixture timeout')
    else:page.goto.return_value=Mock(status=503 if result=='error' else 200)
    ctx=Mock();ctx.__enter__=Mock(return_value=Mock(chromium=Mock(launch=Mock(return_value=browser))))
    ctx.__exit__=Mock(return_value=False)
    # Playwright is installed in VM, not a host dependency.
    mod=types.ModuleType('playwright.sync_api');mod.sync_playwright=lambda:ctx
    with patch.dict(sys.modules,{'playwright.sync_api':mod}):
        import importlib
        vm=importlib.import_module('vm_official_search')
        with patch.object(vm,'sync_playwright',return_value=ctx),patch.object(sys,'stdin',io.StringIO(json.dumps([{'asin':'B012345678','brand':'Test','title':'ABC123 exact product'}]))):
            vm.main()
    row=json.loads(capsys.readouterr().out)['items'][0]
    assert row['search_completed']==(result in ('complete','found'))
    assert bool(row['urls'])==(result=='found')
    browser.close.assert_called_once()


@pytest.mark.parametrize('raw',[b'{invalid',b'[]',b'null',b'{"commit_pending":null}'])
def test_present_corrupt_product_checkpoint_cannot_fall_through_to_writer(isolated,raw):
    slug,p,e=new_job()
    path=gr.job_dir(slug)/'product-search-progress.json';path.write_bytes(raw)
    assert gr._retry_role(gr.load_job(slug))=='product'
    assert rs._inspect(slug,cache_only=True)['action']=='product'
    with pytest.raises(b.GrowthRuntimeError):b.commit_fresh_product_selection(slug)
    assert path.read_bytes()==raw
    assert gr.read_artifact(slug,'payload.json')==p
    assert gr.read_artifact(slug,'evidence.json')==e


def test_fresh_create_success_actual_grouping_and_commit(isolated):
    topic={**TOPIC,'slug':'fresh-actual','candidate_first':True}
    rows=[product(i,'features '+str(i),100*i) for i in range(1,13)]
    with patch.object(b,'_git',return_value='fixture'),patch('analytics_feedback.load_feedback',return_value={}),patch.object(b,'rank_candidates',side_effect=lambda x,y:x),patch.object(b,'discover_products',return_value=rows),patch.object(b,'_verified_product',side_effect=lambda row,**kwargs:row),patch('planning_runtime.plan_candidate_groups',return_value=({'mode':'standard','groups':[]},{})),patch('product_candidate_registry.is_ng',return_value=False),patch('safety_recall.unsafe_products',return_value=([],[])),patch.object(b,'independent_review',side_effect=independent):
        result=rs._create_job(cache_only=False,candidates=[topic],provider=None,admission=None)
    slug=result['slug']
    assert slug==topic['slug'] and not result.get('deferred')
    assert gr.read_artifact(slug,'product-search-progress.json')['complete']
    assert not b.product_issues(gr.read_artifact(slug,'evidence.json'))
    assert gr.load_job(slug)['current_stage']=='WRITER_PENDING'
    assert rs._inspect(slug,cache_only=True)['action']=='product'


@pytest.mark.parametrize('outcome',['exact_repair','no_exact_rejection','three_rejected','legacy_outage'])
def test_actual_candidate_first_product_reselection(isolated,outcome):
    rows=[product(i,'source facts '+str(i),100*i) for i in range(1,11)]
    topic={**TOPIC,'candidate_first':True}
    plan=grouped(rows)
    with patch('planning_runtime.plan_candidate_groups',return_value=(plan,{})):
        final,six,selection=materialize(topic,rows)
    old=evidence(final,six,selection);old['product_acceptance']=independent(old)
    slug=topic['slug']
    gr.create_job(topic=final,evidence=old,selection=selection,planning_provider={},viability_probes=[],source='legacy_repair' if outcome=='legacy_outage' else 'runtime')
    gr.write_artifact(slug,'product-search-progress.json',{'candidates':rows,'complete':True})
    gr.record_review_product_rejection(slug,old,['p3'],'fixture wrong product')
    if outcome=='no_exact_rejection':
        gr.write_artifact(slug,'product-qa-remediation.json',{})
        gr.write_artifact(slug,'product-search-progress.json',{'candidates':rows,'complete':True})
    proposal=grouped(rows,indexes=((6,3),(4,5)))
    def group(t,pool,**kw):
        if outcome=='legacy_outage':raise b.PlanningError('fixture provider unavailable')
        return proposal,{}
    def review(ev):
        result=independent(ev)
        if outcome=='three_rejected':
            result['review']['products'][2]['topic_fit']=False
        return result
    with patch('product_candidate_registry.is_ng',return_value=False),patch('candidate_first.collect',side_effect=lambda topic,**kw:([x for x in rows if x['asin'] not in kw['exclude']],{})),patch('planning_runtime.plan_candidate_groups',side_effect=group),patch('safety_recall.unsafe_products',return_value=([],[])),patch.object(b,'independent_review',side_effect=review):
        if outcome=='exact_repair':
            b._reselect_products(slug,cache_only=True)
            actual=gr.read_artifact(slug,'evidence.json')
            assert actual['products'][2]['asin']==rows[6]['asin']
            for i in (0,1,3,4,5):
                for key in ('asin','amazon_title','sources','image_url'):assert actual['products'][i][key]==old['products'][i][key]
            assert not b.product_issues(actual)
        else:
            with pytest.raises((b.GrowthRuntimeError,b.PlanningError)):b._reselect_products(slug,cache_only=True)
            assert gr.load_job(slug).get('consecutive_quality_failures',0)==0


def test_fresh_selection_deferred_coordinator_preserves_existing_reservation():
    import growth_runtime as rt
    calls=[]
    def role(name,slug='',**kwargs):
        calls.append(name)
        if name=='recovery':return {}
        if name=='state_queue':return {'eligible':None,'unfinished':[]}
        if name=='scheduler':return {'allowed':True,'slot':'10:00'}
        if name=='planning':return {'candidates':[{'slug':'fixture'}],'provider':None}
        if name=='fresh_create':return {'slug':'fixture','deferred':True,'viability_probes':[{'fixture':'interruption'}]}
        raise AssertionError(name)
    with patch.object(rt,'execute_role',side_effect=role),patch.object(rt,'_execute_job') as execute:
        result=rt.run(publish=True,scheduled=True,lane='production',report_path=None)
    assert result['status']=='provider_deferred'
    assert calls==['recovery','state_queue','scheduler','planning','fresh_create']
    execute.assert_not_called()


@pytest.mark.parametrize('fault',['legacy_writer','legacy_reviewer','legacy_designer'])
def test_legacy_transport_contract_preserved(isolated,fault):
    from responses_provider import ResponsesError
    import role_execution_publish as pub
    slug,p,e=new_job(source='legacy_repair')
    if fault=='legacy_writer':
        with patch('writer_runtime.invoke_writer',side_effect=ResponsesError('authentication required',kind='transport')):
            with pytest.raises(b.GrowthRuntimeError):rw.writer(slug)
    elif fault=='legacy_reviewer':
        with patch('semantic_review.independent_review',side_effect=ResponsesError('authentication required',kind='transport')):
            with pytest.raises(b.GrowthRuntimeError):rw.reviewer(slug,{})
    else:
        gr.set_stage(slug,'EYECATCH_PENDING')
        with patch('unified_article_review.publication_review'),patch('eyecatch_router.ensure_routed_eyecatch',side_effect=OSError('disk error')):
            with pytest.raises(b.GrowthRuntimeError):pub.designer(slug)
    state=gr.load_job(slug)
    assert state.get('consecutive_quality_failures',0)==0
    assert state['provider_retry']['role']==fault.split('_')[1]
    assert gr.read_artifact(slug,'payload.json')==p


@pytest.mark.parametrize('fault',['malformed_claim','safety_io','safety_reject','safety_explicit'])
def test_independent_quality_receipt_negative_boundaries(isolated,fault):
    from independent_quality_gate import issue_receipts,QualityGateError
    from safety_article_qa import UnsafeArticleRecommendation,SafetyReviewOutputError
    slug,p,e=new_job()
    a=independent(e,p)
    def judge(prompt):
        if 'Verify only this one article' in prompt:
            if fault=='malformed_claim':return {'verdict':'PASS','reason':'bad','findings':[]}
            return {'verdict':'PASS','reason':'fixture','findings':[{'product_ref':x['ref'],'article_quote':x['description'],'evidence_quote':'','reason':'fixture','verdict':'NO_CLAIM'} for x in p['products']]}
        return {'verdict':'PASS','reason':'fixture','quotes':[]}
    if fault=='safety_io':side=SafetyReviewOutputError('invalid output')
    elif fault=='safety_reject':side=UnsafeArticleRecommendation('fixture hazard')
    elif fault=='safety_explicit':side=None
    else:side=AssertionError('claim should fail first')
    with patch('independent_quality_gate.safety_review',side_effect=side,return_value={'verdict':'FAIL','reason':'fixture hazard','findings':[]}),pytest.raises(QualityGateError) as ex:
        issue_receipts(p,e,a,judge=judge)
    assert ex.value.gate==('reviewer_runtime' if fault in ('malformed_claim','safety_io') else 'safety')


@pytest.mark.parametrize('fault',['naive_due','bad_retry','wrong_role','bad_due'])
def test_corrupt_job_retry_checkpoint_cannot_stop_unrelated_jobs(isolated,fault):
    slug,p,e=new_job('a-damaged')
    healthy,_,_=new_job('z-healthy')
    state=gr.load_job(slug)
    if fault=='naive_due':state['next_retry_at']='2026-12-07T00:00:00'
    elif fault=='bad_retry':state['provider_retry']=['malformed']
    elif fault=='wrong_role':state['provider_retry']={'role':['malformed'],'failed_at':gr.utcnow().isoformat()}
    else:state['next_retry_at']='not-a-date'
    gr.write_artifact(slug,'state.json',state)
    raw=gr.state_path(slug).read_bytes()
    actual=gr.eligible_job(lane='production')
    assert actual['slug']==healthy
    bad=gr.load_job(slug)
    assert bad['current_stage']=='STATE_HOLD'
    assert Path(bad['invalid_state_backup']).read_bytes()==raw
