"""Read-only projection of postpublication decisions from the common registry."""
from __future__ import annotations
from pathlib import Path

def reconcile_feedback(*,canonical_root:Path,jobs:list[dict],read_artifact,write_artifact):
    from unified_article_review import _registry
    registry,_=_registry()
    result=[]
    for job in jobs:
        if job.get('status')!='PUBLISHED' or job.get('operating_profile')!='normal':continue
        slug=job['slug'];audit=read_artifact(slug,'postpublish-ceo-delivered.json',{}) or {}
        rid=audit.get('review_id')
        if not rid:continue
        row=registry.read_one(canonical_root,rid);decision=registry.status(canonical_root,rid)
        if row.get('producer_kind')!='sellemy-check' or row.get('scope')!='BU-002':
            raise ValueError('audit review identity mismatch')
        if decision.get('decision')=='確認済み':
            result.append({'slug':slug,'review_id':rid,'outcome':'ACKNOWLEDGED'})
    return result
