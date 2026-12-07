import io
import json
import sys

import pytest


@pytest.mark.parametrize('role', ['writer','reviewer','product','inspect'])
@pytest.mark.parametrize('stage', ['QA_FAILED','WRITER_PENDING'])
def test_coo_return_stale_role_does_not_change_state_or_receipt(monkeypatch,capsys,role,stage):
    import growth_recovery as g
    import role_stage_exec as entry
    import unified_article_review as reviews
    row={'slug':'door-hooks','status':'ACTIVE','source':'runtime','updated_at':'exact',
         'quality_ng_by_gate':{'writer':10},'current_stage':stage,'review_id':'unified:registered-return'}
    captured=dict(row)
    monkeypatch.setattr(g,'load_job',lambda slug:row)
    monkeypatch.setattr(reviews,'coo_returned_slugs',lambda rows:{'door-hooks'} if rows==[row] else set())
    def forbidden(*args,**kw):raise AssertionError('COO skip must precede all state writes and model execution')
    for name in ('defer_if_provider_waiting','handle_role_failure','recover_quality_transition','write_artifact'):
        monkeypatch.setattr(g,name,forbidden)
    monkeypatch.setattr(sys,'argv',['role_stage_exec','--role',role,'--slug','door-hooks'])
    monkeypatch.setattr(sys,'stdin',io.StringIO('{"parallel_recovery_revision":"exact","parallel_attempt_id":"old"}'))
    entry.main()
    assert row==captured
    result=json.loads(capsys.readouterr().out)
    assert result['ok'] is True
    assert result['result']['action']==('coo_review' if role=='inspect' else 'skipped')
    assert result['result']['updated_at']=='exact'
