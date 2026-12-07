"""Image QA checks visible consistency; unresolved images go back to Product."""
from copy import deepcopy
from unittest.mock import patch, Mock
import io
import json
from pathlib import Path
import pytest
import product_image_audit as ia
import growth_recovery as gr
import growth_role_business as b
import role_stage_exec as rs
from test_production_independent_acceptance_20261207 import isolated, new_job, image_proof

@pytest.mark.parametrize('unknown_refs,pair,expected',[
    ([],('p1','p3'),['p3']),            # perfume atomizers
    (['p3','p4'],None,['p3','p4']),    # nail files
    (['p1','p2','p3','p4','p6'],None,['p1','p2','p3','p4','p6']),
    (['p1','p2','p4','p5'],None,['p1','p2','p4','p5']),
    (['p3'],None,['p3']),             # battery chargers
    (['p2'],('p4','p5'),['p2','p5']), # simultaneous independent ambiguities
])
def test_unresolved_image_after_exact_source_check_returns_candidate_not_quality(isolated,unknown_refs,pair,expected):
    slug,p,e=new_job()
    gr.write_artifact(slug,'product-image-audit.json',{})
    receipt={'status':'REVIEW_REQUIRED','issues':[],'hard_fail_pairs':[],
             'identity_checks':[{'ref':r,'verdict':'UNKNOWN','reason':'unresolved actual image'} for r in unknown_refs],
             'visual_checks':[{'left':pair[0],'right':pair[1],'verdict':'UNKNOWN','invalid_refs':[],'reason':'ambiguous pair'}] if pair else [],
             'suspect_pairs':[{'left':pair[0],'right':pair[1]}] if pair else []}
    by_ref={r['ref']:r for r in e['products']}
    by_asin={r['asin']:r for r in e['products']}
    def exact_source(asin,title,**kw):
        assert kw['include_image'] is True and kw['review_status'] is True
        assert title==by_asin[asin]['amazon_title']
        return {'verified':True,'image_url':by_asin[asin]['image_url']}
    with patch.object(ia,'audit_remote_product_images',return_value=receipt),patch.object(b,'fetch_amazon_item_source',side_effect=exact_source) as fetch:
        b.ensure_product_images(slug)
    expected_fetch=set(unknown_refs)|set(pair or ())
    assert {a.args[0] for a in fetch.call_args_list}=={by_ref[r]['asin'] for r in expected_fetch}
    state=gr.load_job(slug)
    assert state['status']=='ACTIVE' and state['current_stage']=='WRITER_PENDING'
    assert state.get('consecutive_quality_failures',0)==0
    actual=gr.read_artifact(slug,'product-qa-remediation.json')
    assert set(actual['needs_remediation_asins'])=={by_ref[r]['asin'] for r in expected}
    assert set(actual['retained_asins'])==set(by_asin)-set(actual['needs_remediation_asins'])
    assert rs._inspect(slug,cache_only=True)['action']=='product'
    assert gr.read_artifact(slug,'payload.json')==p

def test_visual_prompt_does_not_demand_unobservable_specs_and_rejects_wrong_images(isolated):
    from PIL import Image
    slug,p,e=new_job()
    buf=io.BytesIO();Image.new('RGB',(64,64),'white').save(buf,format='PNG')
    images={r['ref']:buf.getvalue() for r in e['products']}
    def reviewer(cmd,**kw):
        prompt=kw['input']
        assert 'not independent proof of every textual specification' in prompt
        assert 'need not be visible in a product photo' in prompt
        assert 'verify those separately using the product sources' in prompt
        assert 'Similar silhouette alone is not duplication' in prompt
        assert 'Reject diagrams alone, unrelated products, visibly wrong variants/counts' in prompt
        assert 'Do not infer distinct product series from color' in prompt
        assert all(r['asin'] in prompt for r in e['products'])
        Path(cmd[cmd.index('--output-last-message')+1]).write_text(json.dumps({'identities':[
            {'ref':r['ref'],'verdict':'FAIL' if r['ref']=='p3' else 'PASS','reason':'fixture visible comparison'}
            for r in e['products']],'pairs':[]}))
        return Mock(returncode=0,stderr='')
    with patch('api_role_binding.require_codex_settings',return_value=('fixture','low')),patch('core_codex_environment.prepare',return_value=(None,{},[])),patch('core_codex_environment.command_with_policy',side_effect=lambda cmd,policy:cmd),patch('subprocess.run',side_effect=reviewer):
        actual=ia.review_similar_products(e['products'],images,[])
    assert [x['ref'] for x in actual['identities'] if x['verdict']=='FAIL']==['p3']


def test_unavailable_exact_item_source_is_not_candidate_rejection(isolated):
    from product_sources import SourceTemporarilyUnavailable
    slug,p,e=new_job()
    gr.write_artifact(slug,'product-image-audit.json',{})
    receipt={'status':'REVIEW_REQUIRED','issues':[],'hard_fail_pairs':[],
             'identity_checks':[{'ref':'p3','verdict':'UNKNOWN','reason':'unresolved actual image'}],
             'visual_checks':[],'suspect_pairs':[]}
    with patch.object(ia,'audit_remote_product_images',return_value=receipt),patch.object(b,'fetch_amazon_item_source',side_effect=SourceTemporarilyUnavailable('fixture temporary item outage')):
        with pytest.raises(SourceTemporarilyUnavailable):b.ensure_product_images(slug)
    state=gr.load_job(slug)
    assert state['status']=='ACTIVE' and state['provider_retry']['role']=='product'
    assert state.get('consecutive_quality_failures',0)==0
    assert not gr.read_artifact(slug,'product-qa-remediation.json',{}).get('needs_remediation_asins')
    assert gr.read_artifact(slug,'evidence.json')==e
