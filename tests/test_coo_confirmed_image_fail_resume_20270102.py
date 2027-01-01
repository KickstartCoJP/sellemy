"""A positive exact current image NG must not be retried endlessly on an item outage."""
from copy import deepcopy
from datetime import timedelta
from unittest.mock import patch
import pytest
import growth_recovery as gr
import growth_role_business as b
import product_image_audit as ia
from product_sources import SourceTemporarilyUnavailable
from test_production_independent_acceptance_20261207 import isolated,new_job,image_proof

def setup():
    slug,p,e=new_job()
    proof=image_proof(e)
    target=e['products'][2]
    proof['status']='FAIL'
    proof['identity_checks'][2].update(verdict='FAIL',reason='fixture: wrong visible variant')
    pool=[]
    for item in [*e['products'],{**e['products'][0],'asin':'B0EXTRA001'}]:
        c=deepcopy(item)
        c['sources']=[{'verified':True,'url':'https://www.amazon.co.jp/dp/'+c['asin'],'excerpt':'matching fixture source'}]
        pool.append(c)
    gr.write_artifact(slug,'product-search-progress.json',{'complete':True,'candidates':pool,'excluded_asins':[]})
    gr.write_artifact(slug,'product-image-audit.json',proof)
    return slug,p,e,proof,target

def test_previous_exact_item_failure_positive_image_ng_reselects_without_another_fetch_or_visual_qa(isolated):
    slug,p,e,proof,target=setup()
    gr.defer_provider(slug,role='product',reason='mandatory Amazon review-status source unavailable for '+target['asin'],item_asin=target['asin'])
    state=gr.load_job(slug);state['next_retry_at']=(gr.utcnow()-timedelta(seconds=1)).isoformat();gr._atomic_json(gr.state_path(slug),state)
    with patch.object(ia,'audit_remote_product_images',side_effect=AssertionError('no duplicate image QA')), \
         patch.object(b,'fetch_amazon_item_source',side_effect=AssertionError('no duplicate item fetch')):
        b.ensure_product_images(slug)
    assert gr.read_artifact(slug,'product-search-progress.json')['excluded_asins']==[target['asin']]
    rem=gr.read_artifact(slug,'product-qa-remediation.json')
    assert rem['needs_remediation_asins']==[target['asin']] and len(rem['retained_asins'])==5
    assert gr.load_job(slug)['current_stage']=='WRITER_PENDING'
    assert not gr.read_artifact(slug,'evidence.json').get('product_acceptance')
    assert gr.read_artifact(slug,'payload.json')==p
    assert gr.read_artifact(slug,'product-blocker.json')['needs_product_reselection']

def test_new_exact_failure_records_positive_ng_and_real_provider_wait_separately(isolated):
    slug,p,e,proof,target=setup()
    gr.write_artifact(slug,'product-image-audit.json',{})
    exc=SourceTemporarilyUnavailable('mandatory Amazon review-status source unavailable for '+target['asin'],asin=target['asin'])
    with patch.object(ia,'audit_remote_product_images',return_value=proof),patch.object(b,'fetch_amazon_item_source',side_effect=exc):
        with pytest.raises(SourceTemporarilyUnavailable):b.ensure_product_images(slug)
    st=gr.load_job(slug)
    assert st['provider_retry']['scope']=='item' and st['provider_retry']['asin']==target['asin']
    assert st['runtime_retries']['product']==1
    assert st['consecutive_quality_failures']==1
    assert gr.read_artifact(slug,'product-qa-remediation.json')['needs_remediation_asins']==[target['asin']]

@pytest.mark.parametrize('fault',['unknown','stale_manifest','wrong_sha','wrong_asin','wrong_image','insufficient_pool','incomplete_pool','unknown_source'])
def test_no_positive_bound_failure_or_six_cached_candidates_preserves_source_hold(isolated,fault):
    slug,p,e,proof,target=setup()
    if fault=='unknown':proof['identity_checks'][2]['verdict']='UNKNOWN'
    if fault=='stale_manifest':proof['manifest_sha256']='stale'
    if fault=='wrong_sha':proof['identity_checks'][2]['sha256']='a'*64
    if fault=='wrong_asin':proof['images'][2]['asin']='B0EXTRA001'
    if fault=='wrong_image':proof['images'][2]['url']='https://m.media-amazon.com/images/I/not-same.jpg'
    if fault in ('insufficient_pool','incomplete_pool','unknown_source'):
        progress=gr.read_artifact(slug,'product-search-progress.json')
        if fault=='insufficient_pool':progress['candidates']=progress['candidates'][:-1]
        if fault=='incomplete_pool':progress['complete']=False
        if fault=='unknown_source':progress['candidates'][-1]['sources']=[]
        gr.write_artifact(slug,'product-search-progress.json',progress)
    assert b._confirmed_failed_image_replacement_ref(slug,e,proof,target['asin']) is None
    gr.write_artifact(slug,'product-image-audit.json',{})
    exc=SourceTemporarilyUnavailable('mandatory Amazon review-status source unavailable for '+target['asin'],asin=target['asin'])
    with patch.object(ia,'audit_remote_product_images',return_value=proof),patch.object(b,'fetch_amazon_item_source',side_effect=exc):
        with pytest.raises(SourceTemporarilyUnavailable):b.ensure_product_images(slug)
    assert gr.load_job(slug).get('consecutive_quality_failures',0)==0
    assert not gr.read_artifact(slug,'product-search-progress.json')['excluded_asins']
    assert gr.read_artifact(slug,'evidence.json')==e

def test_global_or_manual_outage_never_excludes_candidate(isolated):
    slug,p,e,proof,target=setup()
    gr.write_artifact(slug,'product-image-audit.json',{})
    with patch.object(ia,'audit_remote_product_images',return_value=proof),patch.object(b,'fetch_amazon_item_source',side_effect=SourceTemporarilyUnavailable('Amazon VM Chrome manual verification required')):
        with pytest.raises(SourceTemporarilyUnavailable):b.ensure_product_images(slug)
    assert not gr.read_artifact(slug,'product-search-progress.json')['excluded_asins']
    assert gr.load_job(slug).get('consecutive_quality_failures',0)==0
