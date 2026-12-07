
import json
import subprocess
from unittest.mock import Mock
import pytest
import codex_provider as codex
import codex_eyecatch as ce
import eyecatch_router as router
import eyecatch_visual_qa as visual
import growth_recovery as gr
import role_execution_publish as publish

SLUG='designer-fixture'
@pytest.fixture
def native(tmp_path, monkeypatch):
    monkeypatch.setattr(gr,'STATE_ROOT',tmp_path)
    monkeypatch.setattr(gr,'JOBS_ROOT',tmp_path/'jobs')
    monkeypatch.setattr(gr,'EVENTS_PATH',tmp_path/'events.jsonl')
    monkeypatch.setattr(gr,'EXECUTION_EVENTS_PATH',tmp_path/'execution-events.jsonl')
    monkeypatch.setattr('operating_profile.normal_profile',lambda:True)
    monkeypatch.setattr(publish,'_preflight',lambda _: ({},{},{'h1':'fixture'},'dailygoods'))
    monkeypatch.setattr(publish,'context_session_id',lambda _:None)
    context=Mock();monkeypatch.setattr(publish,'record_context_quality',context)
    gr.create_job(topic={'slug':SLUG,'category':'dailygoods'},evidence={},selection={},planning_provider=None,viability_probes=[])
    gr.set_stage(SLUG,'EYECATCH_PENDING')
    return context

def test_compaction_startup_retries_without_editorial_failure(native,tmp_path,monkeypatch):
    monkeypatch.setattr(ce,'_command',lambda:('fixture-codex',))
    monkeypatch.setattr(router,'_load_config',lambda: {
        'mode':'test','codex_share':100,'api_share':0,'codex_reserve_percent':0,
        'api_fallback_on_codex_failure':False,'codex_fallback_on_api_failure':False})
    monkeypatch.setattr(router,'_latest_codex_rate_limit',lambda:None)
    stdout='{"type":"thread.started","thread_id":"fixture"}\n{"type":"turn.failed","error":{"message":"private data"}}\n'
    run=Mock(return_value=subprocess.CompletedProcess([],2,stdout,'rmcp transport closed AuthRequiredError with private OAuth header'))
    monkeypatch.setattr(codex.subprocess,'run',run)
    def invoke(*args,**kwargs):
        return codex._start_compacted_thread(('fixture-codex',),'fixture',tmp_path,'designer',tmp_path/'brief',timeout=2)
    monkeypatch.setattr(ce,'generate_persistent',invoke)
    qa=Mock();monkeypatch.setattr(visual,'review_image',qa)
    with pytest.raises(publish.GrowthRuntimeError,match='exit=2'):
        publish.designer(SLUG)
    x=gr.load_job(SLUG)
    assert x['status']=='ACTIVE' and x['current_stage']=='EYECATCH_PENDING'
    assert x['last_failure_class']=='runtime_infrastructure'
    assert x['last_failure_code']=='PROVIDER_TEMPORARILY_UNAVAILABLE'
    assert x['provider_retry']['role']=='designer'
    from datetime import datetime
    assert (datetime.fromisoformat(x['next_retry_at'])-datetime.fromisoformat(x['provider_retry']['failed_at'])).total_seconds()==300
    assert 'turn.failed' in x['last_failure_reason'] and 'stderr_hint=mcp-auth-required' in x['last_failure_reason']
    assert 'private' not in x['last_failure_reason']
    assert x['runtime_retries']['designer']==1 and x['role_returns']['designer']==0
    assert not x.get('consecutive_quality_failures') and not (tmp_path/'quality-failure-streak.json').exists()
    assert not (gr.job_dir(SLUG)/'ceo-inspection-required.json').exists()
    event=json.loads(gr.EXECUTION_EVENTS_PATH.read_text())
    assert event['event_type']=='runtime_retry' and event['failure_class']=='runtime_infrastructure'
    qa.assert_not_called();native.assert_not_called();run.assert_called_once()

def test_genuine_visual_rejection_still_counts_as_editorial_quality(native,tmp_path,monkeypatch):
    import hashlib
    from PIL import Image
    from quality_fixtures import accepted_fixture
    p,e,_=accepted_fixture()
    gr.write_artifact(SLUG,'payload.json',p);gr.write_artifact(SLUG,'evidence.json',e)
    monkeypatch.setattr(publish,'_preflight',lambda _: ({},e,p,'dailygoods'))
    def generated(**kwargs):
        Image.new('RGB',(1536,1024),'white').save(kwargs['output'])
        return {'width':1536,'height':1024,'image_sha256':hashlib.sha256(kwargs['output'].read_bytes()).hexdigest()}
    monkeypatch.setattr(router,'ensure_routed_eyecatch',generated)
    qa=Mock(side_effect=visual.EyecatchVisualRejection('visual QA failed: wrong subject'))
    monkeypatch.setattr(visual,'review_image',qa)
    with pytest.raises(publish.GrowthRuntimeError,match='wrong subject'):
        publish.designer(SLUG)
    x=gr.load_job(SLUG)
    assert x['last_failure_class']=='role_quality' and x['role_returns']['designer']==1
    assert x['consecutive_quality_failures']==1 and x['runtime_retries']['designer']==0
    assert json.loads((tmp_path/'quality-failure-streak.json').read_text())['count']==1
    assert [json.loads(line)['event_type'] for line in gr.EXECUTION_EVENTS_PATH.read_text().splitlines()]==['turn','return']
    native.assert_called_once();qa.assert_called_once()
