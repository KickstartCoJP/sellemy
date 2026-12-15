from pathlib import Path
from unittest.mock import Mock
import json
import pytest
from comparison_acceptance import verified_excerpt_issues, has_verified_excerpt
from candidate_first import GroupingBlocked
from fresh_review_count import FreshReviewPool
from test_fresh_review_count_20261205 import row,TOPIC,dedupe,official
import unified_article_review as review
import growth_role_business as business
import growth_recovery as recovery

def evidenced(p):
    return {**p,'sources':[dict(verified=True,url='https://example.org/products/'+p['asin'],excerpt='Exact listing model')]}
def test_verified_pool_excludes_title_only_even_when_outranked_and_keeps_six():
    raw=[{**row(i,210+i),'sources':[]} for i in range(1,9)]
    verified={p['asin'] for p in raw[:6]}
    pool=FreshReviewPool(TOPIC,search=lambda *a,**kw:raw,prior=[raw[-1]],verify=lambda p,**kw:evidenced(p) if p['asin'] in verified else p,
                         verify_unrated=official,dedupe=dedupe,require_verified_source=True)
    result=pool.fill()
    assert {p['asin'] for p in result}==verified
    assert all(has_verified_excerpt(p) for p in result)

def test_fresh_shortage_preserves_job_before_writer_or_registry(monkeypatch):
    raw=[evidenced(row(i,250+i)) if i<=5 else {**row(i,275),'sources':[]} for i in range(1,8)]
    monkeypatch.setattr(business,'discover_products',lambda *a,**kw:raw)
    monkeypatch.setattr(business,'_verified_product',lambda p,**kw:p)
    monkeypatch.setattr(business,'read_artifact',lambda *a,**kw:{'fresh_in_progress':True})
    monkeypatch.setattr(business,'write_artifact',Mock())
    hold=Mock();monkeypatch.setattr(recovery,'hold_fresh_grouping',hold)
    with pytest.raises(GroupingBlocked,match='Only 5 candidates'):
        business._select_candidate_first_topic(TOPIC,{},cache_only=False,fresh_review_policy=True)
    assert hold.call_count==1
    assert hold.call_args.args[1]['missing_verified_product_evidence']

def test_registry_backstop_rejects_even_if_qa_receipt_would_pass(monkeypatch):
    rows=[dict(evidenced(row(i,100+i)),ref='p'+str(i)) for i in range(1,7)]
    rows[2]['sources']=[]
    evidence={'products':rows}
    monkeypatch.setattr(review,'read_artifact',lambda s,n: evidence if n=='evidence.json' else {})
    submit=Mock();monkeypatch.setattr(review,'submit_article',submit)
    with pytest.raises(ValueError,match='p3: verified source excerpt absent'):
        review._submit_certified_writer({'slug':'fixture','review_id':'unified:BU002-writer-fixture','source':'runtime'})
    submit.assert_not_called()

def test_source_complete_runtime_and_legacy_backwards_compatible(monkeypatch):
    rows=[dict(evidenced(row(i,100+i)),ref='p'+str(i)) for i in range(1,7)]
    evidence={'products':rows}
    monkeypatch.setattr(review,'read_artifact',lambda s,n: evidence if n=='evidence.json' else {})
    monkeypatch.setattr('qa_certification.require_certification',Mock())
    registry=Mock();registry.items.return_value=[];monkeypatch.setattr(review,'_registry',lambda:(registry,None))
    submit=Mock();monkeypatch.setattr(review,'submit_article',submit)
    review._submit_certified_writer({'slug':'fixture','review_id':'id','source':'runtime'})
    rows[0]['sources']=[]
    review._submit_certified_writer({'slug':'fixture','review_id':'id','source':'legacy_repair','published_commit':'published'})
    assert submit.call_count==2
