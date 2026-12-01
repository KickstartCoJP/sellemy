import sys
from pathlib import Path
from unittest.mock import patch

import pytest
import growth_recovery as gr
import role_stage_exec
import unified_article_review as review
from quality_fixtures import accepted_fixture

sys.path.insert(0, '/Users/kickstart/ai-management-os')
from ai_management_os.local import unified_ceo_review as db, ceo_review_decision as dispatch


def setup_job(monkeypatch, tmp_path, *, stage='CEO_REVIEW_PENDING'):
    monkeypatch.setattr(gr, 'JOBS_ROOT', tmp_path/'jobs')
    monkeypatch.setattr(gr, 'EVENTS_PATH', tmp_path/'events.jsonl')
    root=tmp_path/'registry'
    monkeypatch.setattr(review, '_registry', lambda: (db,root))
    p,e,a=accepted_fixture()
    slug=p['slug']; rid='unified:BU002-test-product-return'
    e={**e,'product_acceptance':a}
    for name,item in {
        'state':{'slug':slug,'status':'ACTIVE','current_stage':stage,'review_id':rid,
                 'source':'legacy_repair','published_commit':'old-public-commit'},
        'topic':{'slug':slug,'candidate_first':True},'payload':p,'evidence':e,
        'product-search-progress':{'complete':True,'excluded_asins':['old-exclusion']},
        'editorial-plan':{'test':True},
    }.items(): gr.write_artifact(slug,name+'.json',item)
    return root,slug,rid,p,e


def assert_product_route(slug, e, refs):
    expected=sorted(p['asin'] for p in e['products'] if p['ref'] in refs)
    state=gr.load_job(slug)
    assert state['status']=='ACTIVE' and state['current_stage']=='WRITER_PENDING'
    assert state['published_commit']=='old-public-commit'
    assert gr._retry_role(state)=='product'
    assert role_stage_exec._inspect(slug,cache_only=True)['action']=='product'
    assert gr.read_artifact(slug,'product-qa-remediation.json')['needs_remediation_asins']==expected
    assert gr.read_artifact(slug,'product-search-progress.json')['excluded_asins']==sorted([*expected,'old-exclusion'])
    assert gr.read_artifact(slug,'evidence.json')==e


@pytest.mark.parametrize('actor,refs',[('coo',['p6']),('ceo',['p3','p4'])])
def test_exact_same_review_returns_to_product(monkeypatch,tmp_path,actor,refs):
    root,slug,rid,p,e=setup_job(monkeypatch,tmp_path)
    review.submit_article(slug,p,e,rid)
    reason='[商品再選定:'+','.join(refs)+'] 商品種別が対象外'
    result=dispatch.complete(root,rid,'差戻し',reason,{},reviewer_role=actor,reviewer_identity=actor+'-test')
    assert result['native_result']['next']=='WRITER_PENDING'
    assert db.status(root,rid)['handoff']==reason
    assert db.status(root,rid)['reviewer_role']==actor
    assert_product_route(slug,e,refs)
    assert review.apply_result(rid)['already_applied']
    with pytest.raises(ValueError): review.require_article_approval(slug,payload=p,evidence=e)


@pytest.mark.parametrize('note',['説明を簡潔に。p6にも触れる。','[商品再選定:p7] 不明な枠','[商品再選定:p6]'])
def test_non_exact_return_stays_in_writer(monkeypatch,tmp_path,note):
    root,slug,rid,p,e=setup_job(monkeypatch,tmp_path)
    review.submit_article(slug,p,e,rid)
    dispatch.complete(root,rid,'差戻し',note,{},reviewer_role='coo',reviewer_identity='coo-test')
    assert gr.load_job(slug)['current_stage']=='QA_FAILED'
    assert role_stage_exec._inspect(slug,cache_only=True)['action']=='writer'
    assert not gr.read_artifact(slug,'product-qa-remediation.json',{})


def test_product_runner_excludes_rejected_asin_only_for_this_job(monkeypatch,tmp_path):
    import growth_role_business as b
    root,slug,rid,p,e=setup_job(monkeypatch,tmp_path)
    review.submit_article(slug,p,e,rid)
    dispatch.complete(root,rid,'差戻し','[商品再選定:p6] ハンド美容液は対象外',{},
                      reviewer_role='coo',reviewer_identity='coo-test')
    asin=e['products'][5]['asin']
    tapped={}
    def select(topic, _seed, **kwargs):
        tapped.update(kwargs)
        return {'_verified_candidate_pool':[], '_accepted_selection_metadata':{}},[],None
    with patch.object(b,'_select_candidate_first_topic',side_effect=select), \
         patch.object(b,'build_evidence',return_value={'slug':slug}), \
         patch.object(b,'replace_product_evidence') as replaced:
        b._reselect_products(slug,cache_only=True)
    assert tapped['excluded']=={asin,'old-exclusion'}
    assert tapped['cache_only'] is True
    replaced.assert_called_once_with(slug,{'slug':slug},{})
