"""CEO reversal: regroup after Product return, never force old comparison axes."""
from copy import deepcopy
from unittest.mock import patch
import json
import pytest
import candidate_first as cf
import growth_recovery as gr
import growth_role_business as b
import role_stage_exec as rs
from comparison_acceptance import digest
from quality_fixtures import independent
from test_candidate_first_20261201 import TOPIC,product,grouped,planned_materialize,evidence
from test_production_independent_acceptance_20261207 import isolated,new_job

@pytest.mark.parametrize('mode',['features','standard'])
def test_five_rejected_products_actual_reselection_no_fixed_axes(isolated,mode):
    rows=[product(i,'source facts '+str(i),100*i) for i in range(1,13)]
    topic,six,selection=planned_materialize(rows,grouped(rows))
    topic={**topic,'candidate_first':True}
    old=evidence(topic,six,selection);old['product_acceptance']=independent(old)
    slug=topic['slug']
    gr.create_job(topic=topic,evidence=old,selection=selection,planning_provider={},viability_probes=[])
    gr.write_artifact(slug,'product-search-progress.json',{'candidates':rows,'complete':True})
    gr.write_artifact(slug,'payload.json',{'historical':'draft'})
    gr.write_artifact(slug,'gate-feedback.json',{'ceo_rework':'only electric food reheating containers'})
    gr.record_review_product_rejection(slug,old,['p2','p3','p4','p5','p6'],'only electric food reheating containers')
    original=gr.load_job(slug)
    gr.write_artifact(slug,'state.json',{**original,'runtime_retries':{'planning':111}})
    rejected={x['asin'] for x in six[1:]}
    plan=grouped(rows,ids=('ac','car'),labels=('家庭用電源','車載用電源'),indexes=((7,8),(9,10))) if mode=='features' else {'mode':'standard','groups':[]}
    with patch('product_candidate_registry.is_ng',return_value=False),patch('candidate_first.collect',side_effect=lambda t,**kw:([x for x in rows if x['asin'] not in kw['exclude']],{})),patch('planning_runtime.route',return_value=({'candidates':[plan]},{})) as router,patch('safety_recall.unsafe_products',return_value=([],[])),patch.object(b,'independent_review',side_effect=independent):
        b._reselect_products(slug,cache_only=True)
    router.assert_called_once()
    prompt=router.call_args.args[2]
    assert 'TARGETED REPLACEMENT ONLY' not in prompt
    assert '以前の切り口・分類モード・商品割当を固定しない' in prompt
    assert 'only electric food reheating containers' in prompt
    actual=gr.read_artifact(slug,'evidence.json')
    assert not rejected & {x['asin'] for x in actual['products']}
    assert actual['selection']['grouping_mode']==mode
    assert actual['comparison_axes']!=old['comparison_axes']
    assert not b.product_issues(actual)
    assert gr.read_artifact(slug,'payload.json')=={}
    assert gr.read_artifact(slug,'gate-feedback.json')['ceo_rework']=='only electric food reheating containers'
    state=gr.load_job(slug)
    assert state['runtime_retries']['planning']==111
    assert state['consecutive_quality_failures']==0
    assert not state.get('provider_retry')
    assert rs._inspect(slug,cache_only=True)['action']=='product'

def test_tenth_genuine_quality_ng_terminal_and_operational_failure_does_not_count(isolated):
    slug,p,e=new_job()
    for count in range(1,10):
        state=gr.mark_failure(slug,stage='product',failure_class='role_quality',failure_code='PRODUCT_QA_REJECTED',reason='fixture independent product rejection',role_return=True,role='product')
        assert state['status']=='ACTIVE' and state['consecutive_quality_failures']==count
    state=gr.defer_provider(slug,role='planning',reason='fixture model output unavailable')
    assert state['consecutive_quality_failures']==9 and state['status']=='ACTIVE'
    state=gr.mark_failure(slug,stage='product',failure_class='role_quality',failure_code='PRODUCT_QA_REJECTED',reason='fixture tenth independent rejection',role_return=True,role='product')
    assert state['status']=='FAILED' and state['consecutive_quality_failures']==10
    assert gr.read_artifact(slug,'payload.json')==p
    assert gr.read_artifact(slug,'ceo-inspection-required.json')
