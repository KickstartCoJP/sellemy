from pathlib import Path
from unittest.mock import patch
import ceo_audit_feedback as audit
from unified_article_review import _registry

def test_postpublish_acknowledgement_uses_same_registry(tmp_path):
    db,root=_registry()
    rid=db.submit(root,submission_id='CHECK',scope='BU-002',producer_kind='sellemy-check')['review_id']
    jobs=[{'slug':'a','status':'PUBLISHED','operating_profile':'normal'}]
    def read(slug,name,default=None):return {'review_id':rid} if name=='postpublish-ceo-delivered.json' else default
    with patch('unified_article_review._registry',return_value=(db,root)),patch('ceo_audit_feedback.Path',Path):
        with patch('ceo_audit_feedback.reconcile_feedback',wraps=audit.reconcile_feedback) as fn:
            assert fn(canonical_root=root,jobs=jobs,read_artifact=read,write_artifact=lambda *_:None)==[]
            db.decide(root,rid,'確認済み','',reviewer_role='ceo',reviewer_identity='test-only')
            assert fn(canonical_root=root,jobs=jobs,read_artifact=read,write_artifact=lambda *_:None)==[{'slug':'a','review_id':rid,'outcome':'ACKNOWLEDGED'}]
