"""Fresh admission: real rank/24h/job guards and normal creation, no live providers."""
import json
from datetime import timedelta
from unittest.mock import patch
from pathlib import Path
import pytest
import growth_recovery as gr
import planning_runtime as pr
import role_stage_exec as rs
import growth_role_business as b
from quality_fixtures import independent
from test_candidate_first_20261201 import product
from test_production_independent_acceptance_20261207 import isolated

def topic(slug, theme):
    return {'slug':slug,'category':'dailygoods','query':theme,'product_theme':theme,
            'intent_key':slug,'reader_persona':{'reader':'一般の購入者','knowledge_level':'初めて購入','purchase_goal':'日常利用の商品を選ぶ','editorial_depth':'一般向けに解説'},
            'signals':{k:.8 for k in ('search_demand','purchase_intent','product_viability','seasonality','profitability','evidence_availability')},
            'discovery_queries':[theme],'candidate_first':True,'comparison_axes':[dict(pr.POPULAR_AXIS)]}

@pytest.fixture
def setup(isolated,monkeypatch):
    tmp,repo=isolated
    articles=tmp/'articles.json'
    articles.write_text(json.dumps([{'slug':'published-article','category':'dailygoods','product_theme':'公開済商品'}],ensure_ascii=False))
    monkeypatch.setattr(pr,'ARTICLES',articles)
    monkeypatch.setattr('analytics_feedback.load_feedback',lambda:{'topic_metrics':[],'product_metrics':[]})
    monkeypatch.setattr(pr,'load_feedback',lambda:{'topic_metrics':[],'product_metrics':[]})
    monkeypatch.setattr('amazon_search_retry.QUEUE',tmp/'existing-retry-queue.json')
    old=topic('existing-job','既存案件の商品')
    gr.create_job(topic=old,evidence={'slug':old['slug'],'products':[]},selection={},planning_provider={},viability_probes=[])
    gr._append_jsonl(gr.STATE_ROOT/'fresh-topic-attempts.jsonl',{'at':gr.utcnow().isoformat(),'slug':'recent-attempt','status':'STARTED'})
    return tmp

def test_all_rejection_reasons_and_distinct_two_admissions(setup):
    bad=[topic('published-article','別商品'),topic('published-theme','公開済商品'),
         topic('other-job','既存案件の商品'),topic('existing-job','別商品2'),topic('recent-attempt','直近の商品')]
    first=topic('new-first','新規商品一')
    second=topic('new-second','新規商品二')
    calls=[]
    batches=iter([[bad[0]],bad[1:4],[bad[4],first],[first],[second]])
    def route(role,schema,prompt,local):
        calls.append((schema['properties']['candidates']['maxItems'],prompt))
        batch=next(batches)
        return {'candidates':[{k:v for k,v in t.items() if k not in ('candidate_first','comparison_axes')} for t in batch]},{}
    rows=[product(i,'features '+str(i),100*i) for i in range(1,13)]
    with patch.object(pr,'route',side_effect=route),patch.object(b,'_git',return_value='fixture'),patch.object(b,'discover_products',return_value=rows),patch.object(b,'_verified_product',side_effect=lambda row,**kw:row),patch.object(pr,'plan_candidate_groups',return_value=({'mode':'standard','groups':[]},{})),patch('product_candidate_registry.is_ng',return_value=False),patch('safety_recall.unsafe_products',return_value=([],[])),patch.object(b,'independent_review',side_effect=independent):
        for slot,expected in [('10:17',first),('10:26',second)]:
            planned=rs._plan(provided=None,exclude=[])
            assert planned['candidate_slugs']==[expected['slug']]
            admission={'allowed':True,'slot':slot,'receipt':{'admission_id':'2026-12-08::'+slot,'admitted_at':gr.utcnow().isoformat()}}
            result=rs._create_job(cache_only=False,candidates=planned['candidates'],provider=planned['provider'],admission=admission)
            assert result['slug']==expected['slug'] and not result.get('deferred')
            rs._commit_planning(result['slug'],provider=None,admission=admission)
            assert gr.read_artifact(result['slug'],'scheduled-admission.json')['slot']==slot
            assert not b.product_issues(gr.read_artifact(result['slug'],'evidence.json'))
    assert [x[0] for x in calls]==[1,3,3,1,3]
    assert 'published-article' in calls[1][1]
    assert '公開済商品' in calls[2][1]
    assert 'new-first' in calls[4][1]
    events=[json.loads(l) for l in (gr.STATE_ROOT/'fresh-topic-attempts.jsonl').read_text().splitlines()]
    reasons={e['slug']:e['reasons'] for e in events if e.get('status')=='PLANNING_REJECTED'}
    assert reasons['published-article']==['published_slug']
    assert reasons['published-theme']==['published_product_theme']
    assert reasons['other-job']==['existing_job_purchase_intent']
    assert reasons['existing-job']==['existing_job_slug']
    assert reasons['recent-attempt']==['attempted_within_24h']
    assert set(x['slug'] for x in gr.all_jobs())=={'existing-job','new-first','new-second'}

def test_repeated_rejection_is_not_provider_failure(setup):
    t=topic('published-theme','公開済商品')
    with patch.object(pr,'discover_candidates',return_value=pr.CandidateBatch([t],{})) as provider:
        with pytest.raises(gr.NoFreshTheme) as error:
            rs._plan(provided=None,exclude=[])
    assert provider.call_count==2
    assert gr.handle_role_failure('planning','',error.value) is None
    assert not gr.provider_wait_roles(gr.all_jobs())

def test_rejection_diagnostics_do_not_extend_actual_24h_exclusion(setup):
    t=topic('expired-attempt','以前の商品')
    path=gr.STATE_ROOT/'fresh-topic-attempts.jsonl'
    gr._append_jsonl(path,{'at':(gr.utcnow()-timedelta(hours=25)).isoformat(),'slug':t['slug'],'status':'STARTED'})
    gr._append_jsonl(path,{'at':gr.utcnow().isoformat(),'slug':t['slug'],'product_theme':t['product_theme'],'status':'PLANNING_REJECTED','reasons':['attempted_within_24h']})
    with patch.object(pr,'discover_candidates',return_value=pr.CandidateBatch([t],{})):
        assert rs._plan(provided=None,exclude=[])['candidate_slugs']==[t['slug']]

def test_provider_error_does_not_become_rejection(setup):
    with patch.object(pr,'discover_candidates',side_effect=pr.PlanningError('provider transport failed')) as provider:
        with pytest.raises(pr.PlanningError,match='transport'):
            rs._plan(provided=None,exclude=[])
    assert provider.call_count==1
    assert all(json.loads(l)['status']!='PLANNING_REJECTED' for l in (gr.STATE_ROOT/'fresh-topic-attempts.jsonl').read_text().splitlines())


def test_bad_url_rows_do_not_discard_valid_refill_sibling(setup):
    bad=topic('../bad-url','空気圧計')
    good=topic('eligible-new','ベランダ用サンダル')
    busy=topic('another-existing','既存案件の商品')
    replies=iter([[bad],[bad,busy,good]])
    calls=[]
    def route(role,schema,prompt,local):
        calls.append(schema['properties']['candidates']['maxItems'])
        return {'candidates':next(replies)},{}
    rows=[product(i,'features '+str(i),100*i) for i in range(1,13)]
    with patch.object(pr,'route',side_effect=route),patch.object(b,'_git',return_value='fixture'),patch.object(b,'discover_products',return_value=rows),patch.object(b,'_verified_product',side_effect=lambda row,**kw:row),patch.object(pr,'plan_candidate_groups',return_value=({'mode':'standard','groups':[]},{})),patch('product_candidate_registry.is_ng',return_value=False),patch('safety_recall.unsafe_products',return_value=([],[])),patch.object(b,'independent_review',side_effect=independent),patch.object(b,'select_viable_topic',wraps=b.select_viable_topic) as select:
        planned=rs._plan(provided=None,exclude=[])
        assert planned['candidate_slugs']==[good['slug']]
        admission={'allowed':True,'slot':'10:17','receipt':{'admission_id':'2026-12-08::10:17','admitted_at':gr.utcnow().isoformat()}}
        result=rs._create_job(cache_only=False,candidates=planned['candidates'],provider=planned['provider'],admission=admission)
        assert result['slug']==good['slug'] and not result.get('deferred')
        rs._commit_planning(result['slug'],provider=None,admission=admission)
        assert select.call_count==1
        assert [r['slug'] for r in select.call_args.args[0]]==[good['slug']]
    assert calls==[1,3]
    events=[json.loads(l) for l in (gr.STATE_ROOT/'fresh-topic-attempts.jsonl').read_text().splitlines()]
    assert [e['candidate_index'] for e in events if e['status']=='PLANNING_INVALID_INPUT']==[0,0]
    assert set(x['slug'] for x in gr.all_jobs())=={'existing-job','eligible-new'}
    assert gr.read_artifact('eligible-new','scheduled-admission.json')['slot']=='10:17'


def test_all_malformed_rows_get_only_one_refill(setup):
    t=topic('../bad-url','空気圧計')
    with patch.object(pr,'route',return_value=({'candidates':[t]},{})) as provider:
        with pytest.raises(gr.NoFreshTheme):
            rs._plan(provided=None,exclude=[])
    assert provider.call_count==2


@pytest.mark.parametrize('missing_sources', [False, True])
def test_only_persisted_grouping_shortage_can_release_candidate(setup,missing_sources):
    from candidate_first import GroupingBlocked
    t=topic('held-candidate','候補不足の商品')
    claim={'allowed':True,'slot':'10:17','receipt':{'admission_id':'2026-12-08::10:17',
           'admitted_at':gr.utcnow().isoformat()}}
    def select(*args,**kwargs):
        probe={'slug':t['slug'],'grouping_block':{'shortage':True,'reason':'only four eligible products'}}
        if missing_sources:
            probe['grouping_block']['missing_verified_product_evidence']=True
        gr.hold_fresh_grouping(t['slug'],probe['grouping_block'],'fixture')
        err=GroupingBlocked('only four eligible products',shortage=True)
        err.viability_probes=[probe]
        raise err
    with patch.object(b,'_git',return_value='fixture'),patch.object(b,'select_viable_topic',side_effect=select):
        out=rs._create_job(cache_only=False,candidates=[t],provider=None,admission=claim)
    assert bool(out.get('slot_candidate_shortage')) is not missing_sources
    assert bool(out.get('deferred')) is missing_sources
    assert gr.load_job(t['slug'])['current_stage']=='PRODUCT_HOLD'
    assert gr.read_artifact(t['slug'],'scheduled-admission.json')==claim['receipt']


def test_scheduler_prefers_usable_replacement_to_original_product_hold(setup):
    from adaptive_publish import AdaptivePublishController
    claim={'allowed':True,'slot':'10:17','receipt':{'admission_id':'2026-12-08::10:17',
           'admitted_at':gr.utcnow().isoformat()}}
    for slug in ('zz-held-candidate','aa-winner'):
        t=topic(slug,'テーマ '+slug)
        gr.create_job(topic=t,evidence={'slug':slug,'products':[]},selection={},
                      planning_provider=None,viability_probes=[],admission=claim)
    gr.hold_fresh_grouping('zz-held-candidate',{'shortage':True,'reason':'only four eligible products'},'fixture')
    controller=object.__new__(AdaptivePublishController)
    assert controller._claimed_jobs('2026-12-08')[claim['receipt']['admission_id']]['slug']=='aa-winner'
