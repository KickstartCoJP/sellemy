import sys
from pathlib import Path
from unittest.mock import patch

import pytest
import growth_recovery as gr
import role_stage_exec
import role_execution_writer
import growth_role_business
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
    replaced.assert_called_once_with(slug,{'slug':slug},{},preserve_draft=False,completion_artifacts={'topic.json':{},'product-search-progress.json':{'candidates':[],'excluded_asins':sorted({asin,'old-exclusion'}),'complete':True}})

@pytest.mark.parametrize('kind,refs',[
    ('topic',['p4']),('duplicate',['p3','p4']),('not_confirmed',['p4']),('prose',[])
])
def test_writer_origin_only_product_owner_can_change_selection(monkeypatch,tmp_path,kind,refs):
    rw=role_execution_writer
    b=growth_role_business
    assert Path(rw.__file__).resolve().parents[1]==Path(__file__).resolve().parents[1]
    import comparison_acceptance as ca
    import writer_runtime as wr
    _,slug,_,p,e=setup_job(monkeypatch,tmp_path,stage='WRITER_PENDING')
    note=('p3とp4は同一シリーズ・同容量の香り違いで、独立した2商品として数えられません。'
          if kind=='duplicate' else ('p4は顔への使用を確認できる商品固有の根拠がない。' if refs else '文章表現を短くする。'))
    result={**p,'status':'BLOCKED','needs_product_reselection':bool(refs),'reasons':[note]}
    monkeypatch.setattr(ca,'product_issues',lambda _:[])
    monkeypatch.setattr('editorial_plan.build_editorial_plan',lambda *a,**k:{})
    monkeypatch.setattr(wr,'invoke_writer',lambda *a,**k:(result,{}))
    monkeypatch.setattr(rw,'record_execution',lambda **k:None)
    monkeypatch.setattr(gr,'STATE_ROOT',tmp_path/'state-root')
    if kind=='prose':
        with pytest.raises(rw.GrowthRuntimeError,match='editorial revision'): rw.writer(slug)
        assert role_stage_exec._inspect(slug,cache_only=True)['action']=='writer'
        return
    with pytest.raises(rw.GrowthRuntimeError,match='Product/Evidence verification'): rw.writer(slug)
    assert role_stage_exec._inspect(slug,cache_only=True)['action']=='product'
    assert not gr.read_artifact(slug,'product-qa-remediation.json').get('needs_remediation_asins')
    assert gr.read_artifact(slug,'evidence.json')==e
    assert gr.load_job(slug).get('retry_count_by_stage',{}).get('writer',0)==0
    if kind=='duplicate':
        monkeypatch.setattr(ca,'machine_pair_screen',lambda _: [{'left_ref':'p3','right_ref':'p4','status':'DUPLICATE'}])
    else:
        monkeypatch.setattr(ca,'machine_pair_screen',lambda _:[])
    independent={'review':{'products':[{'ref':'p4','topic_fit':kind!='topic',
                   'identity_key':e['products'][3]['amazon_title'],'reason':'Verified source and use do not match topic'}]}}
    with patch.object(b,'independent_review',return_value=independent) as verify, \
         patch.object(b,'_reselect_candidate_first') as reselect:
        b._reselect_products(slug,cache_only=True)
        if kind=='not_confirmed':
            reselect.assert_not_called()
            verify.assert_called_once_with(e)
        else:
            reselect.assert_called_once()
            assert verify.call_count==(kind=='topic')
    if kind=='not_confirmed':
        assert role_stage_exec._inspect(slug,cache_only=True)['action']=='writer'
        assert gr.read_artifact(slug,'evidence.json')==e
        with pytest.raises(rw.GrowthRuntimeError,match='editorial revision'): rw.writer(slug)
        assert role_stage_exec._inspect(slug,cache_only=True)['action']=='writer'
    else:
        assert_product_route(slug,e,['p4'])
