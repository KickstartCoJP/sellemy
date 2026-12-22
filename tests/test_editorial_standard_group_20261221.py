from copy import deepcopy
from unittest.mock import patch
import pytest
from quality_fixtures import accepted_fixture, independent
from editorial_qa import (make_input, make_receipt, review_prompt, validate_verdict,
                          VERSION, POPULAR_VERSION, CONTRACT)
from payload_schema import PayloadValidationError
from independent_quality_gate import issue_receipts, require_receipts, QualityGateError

def standard():
    p,e,_=accepted_fixture()
    e['comparison_axes']=[{'id':'popular','label':'人気・定番の6商品','keywords':['定番']}]
    for row in e['products']:
        row['discovery_axis_id']='popular'
    e['selection']={'method':'candidate_first_v1','grouping_mode':'standard','axes':[{
        'axis_id':'popular','products':[{'asin':row['asin']} for row in e['products']]}]}
    p['comparison_groups']=[{'id':'popular','title':'人気・定番の6商品','angle':'用途に合わせて選ぶ。',
                             'product_refs':[row['ref'] for row in e['products']]}]
    e['product_acceptance']=independent(e)
    return p,e,independent(e,p)

def test_fixed_standard_prompt_and_receipt():
    p,e,_=standard()
    s=make_input(p,evidence=e)
    assert s['contract_version']==POPULAR_VERSION
    assert s['fixed_grouping']['groups'][0]['product_refs']==['p1','p2','p3','p4','p5','p6']
    prompt=review_prompt(s)
    assert 'one fixed popular/standard group of six' in prompt
    assert 'three two-product grouping layout' not in prompt
    assert 'amazon_title' not in prompt and 'sources' not in s
    r=make_receipt({'verdict':'PASS','reason':'mock','quotes':[]},s)
    assert not validate_verdict(r,s)
    assert 'stale editorial contract' in validate_verdict({**r,'contract_version':VERSION},s)

def test_ordinary_prompt_subject_and_receipt_unchanged():
    p,e,_=accepted_fixture()
    s=make_input(p,evidence=e)
    assert s==make_input(p)
    assert review_prompt(s).startswith(CONTRACT)
    assert 'three two-product grouping layout' in review_prompt(s)
    assert s['contract_version']==VERSION

def test_unverified_or_changed_assignment_is_not_accepted():
    p,e,_=standard()
    with pytest.raises(ValueError):make_input(p)
    _,ordinary,_=accepted_fixture()
    with pytest.raises(ValueError):make_input(p,evidence=ordinary)
    changed=deepcopy(p);changed['comparison_groups'][0]['product_refs'].reverse()
    with pytest.raises(PayloadValidationError):make_input(changed,evidence=e)
    normal,_,_=accepted_fixture()
    with pytest.raises(PayloadValidationError):make_input(normal,evidence=e)
    bad=deepcopy(e);bad['selection']['grouping_mode']='features'
    with pytest.raises(ValueError):make_input(p,evidence=bad)

@pytest.mark.parametrize('mode',['standard','ordinary'])
def test_production_issue_and_require_use_same_evidence(mode):
    p,e,a=standard() if mode=='standard' else accepted_fixture()
    subject=make_input(p,evidence=e)
    er=make_receipt({'verdict':'PASS','reason':'mock','quotes':[]},subject)
    # Isolate the independent editorial stage, without manufacturing live receipts.
    with patch('independent_quality_gate.require_acceptance'),patch('independent_quality_gate.claim_input',return_value={'article':{'products':[]}}),patch('independent_quality_gate.reusable_findings',return_value={}),patch('independent_quality_gate.claim_prompt',return_value='claim'),patch('independent_quality_gate.claim_receipt',return_value={'verdict':'PASS'}),patch('independent_quality_gate._issue_safety',return_value={'verdict':'PASS'}):
        def judge(prompt):
            if prompt!='claim':
                assert prompt==review_prompt(subject)
            return {'verdict':'PASS','reason':'mock','quotes':[]}
        receipts=issue_receipts(p,e,a,judge=judge)
    assert receipts['editorial']==er
    with patch('independent_quality_gate.require_acceptance'),patch('independent_quality_gate.claim_input'),patch('independent_quality_gate.validate_receipt',return_value=[]),patch('independent_quality_gate.require_safety_receipt'):
        assert require_receipts(p,e,a,receipts)
        with pytest.raises(QualityGateError):require_receipts(p,e,a,{**receipts,'editorial':{**er,'article_sha256':'wrong'}})
