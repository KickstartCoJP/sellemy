"""Provider failures must not consume article QA or lose progress."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
import pytest
import growth_recovery as gr
import growth_runtime as rt
import legacy_article_recovery as legacy
import role_stage_exec as worker

NOW = datetime(2026, 11, 30, 11, tzinfo=timezone.utc)
CREDIT = 'Your workspace is out of credits. Add credits to continue.'
AUTH = 'PlanningError: planning Codex unavailable: Isolated Codex execution failed: Transport channel closed, when AuthRequired(AuthRequiredError'
@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch):
    for key, path in {'STATE_ROOT':tmp_path, 'JOBS_ROOT':tmp_path/'jobs',
                      'EVENTS_PATH':tmp_path/'events.jsonl', 'EXECUTION_EVENTS_PATH':tmp_path/'execution.jsonl'}.items():
        monkeypatch.setattr(gr,key,path)
    monkeypatch.setattr(gr,'utcnow',lambda:NOW)

def job(slug,stage,source='legacy_repair',status='ACTIVE'):
    gr.create_job(topic={'slug':slug,'category':'gadget','product_theme':'fixture'},evidence={'products':[]},selection={'axes':[1,2,3]},planning_provider={},viability_probes=[],source=source)
    state=gr.load_job(slug);state.update(current_stage=stage,status=status,published_commit='existing' if source=='legacy_repair' else None,next_retry_at=NOW.isoformat())
    gr._atomic_json(gr.state_path(slug),state)
    return state

@pytest.mark.parametrize('stage,role,current',[('writer','writer','WRITER_PENDING'),('review','reviewer','WRITER_PENDING'),('product','product','QA_FAILED'),('eyecatch','designer','EYECATCH_PENDING')])
def test_provider_failure_preserves_checkpoint_and_quality_budget(stage,role,current):
    prior=job('a',current);prior['consecutive_quality_failures']=9;prior['quality_ng_by_gate']={stage:9};prior['review_id']='unified:exact'
    gr._atomic_json(gr.state_path('a'),prior)
    gr.write_artifact('a','payload.json',{'immutable':'draft'})
    streak=gr.STATE_ROOT/'quality-failure-streak.json'
    gr._atomic_json(streak,{'count':9,'recent_slugs':['a']})
    before_streak=streak.read_bytes()
    with patch.object(gr,'_commit_quality_failure_locked',side_effect=AssertionError('quality counter touched')):
        after=gr.mark_failure('a',stage=stage,failure_class='role_quality',failure_code='OLD_ERROR',reason=CREDIT,role_return=True,role=role)
    assert streak.read_bytes()==before_streak
    assert after['current_stage']==current and after['status']=='ACTIVE'
    assert after['review_id']==prior['review_id']
    for key in ('retry_count_by_stage','role_returns','quality_ng_by_gate','consecutive_quality_failures'):
        assert after[key]==prior[key]
    assert after['runtime_retries'][role]==prior['runtime_retries'].get(role,0)+1
    assert after['provider_retry']['role']==role
    assert datetime.fromisoformat(after['next_retry_at'])==NOW+timedelta(minutes=5)
    assert gr.read_artifact('a','payload.json')=={'immutable':'draft'}

def test_planning_outage_then_resume_without_hold_or_rewrite():
    job('a','PLANNING_PENDING')
    gr.write_artifact('a',legacy.MARKER,{'phase':'planning_required'})
    with patch('planning_runtime.replan_published_topic',side_effect=RuntimeError(CREDIT)):
        assert legacy.replan_one('a')['action']=='deferred'
    assert gr.load_job('a')['current_stage']=='PLANNING_PENDING'
    assert gr.read_artifact('a','topic.json')['product_theme']=='fixture'
    assert gr.eligible_job(now=NOW+timedelta(minutes=4),lane='production') is None
    assert gr.eligible_job(now=NOW+timedelta(minutes=5),lane='production')['slug']=='a'
    with patch('planning_runtime.replan_published_topic',return_value=({'slug':'a','category':'gadget','product_theme':'fixture'},{})):
        assert legacy.replan_one('a')['action']=='product'
    assert gr.load_job('a')['current_stage']=='WRITER_PENDING'
    assert 'provider_retry' not in gr.load_job('a')

def test_recover_only_proven_old_provider_holds():
    for slug,reason,status in [('credits',CREDIT,'ACTIVE'),('auth',AUTH,'ACTIVE'),('quality','invalid comparison axes','ACTIVE'),('terminal',CREDIT,'FAILED')]:
        job(slug,'PLANNING_HOLD',status=status)
        gr.write_artifact(slug,legacy.MARKER,{'phase':'planning_required','adapter_revision':'shared-product-v1'})
        gr.write_artifact(slug,'legacy-planning-blocker.json',{'reason':reason})
    assert sorted(gr.recover_provider_holds())==['auth','credits']
    assert gr.load_job('quality')['current_stage']=='PLANNING_HOLD'
    assert gr.load_job('terminal')['status']=='FAILED'
    assert gr.recover_provider_holds()==[]
    assert gr.read_artifact('credits','legacy-planning-blocker.json')['reason']==CREDIT

def test_role_cooldown_does_not_sweep_queue_or_block_publication():
    job('planner-a','PLANNING_PENDING');job('planner-b','PLANNING_PENDING');job('designer','EYECATCH_PENDING');job('publication','PUBLISH_PENDING')
    gr.defer_provider('planner-a',role='planning',reason=CREDIT)
    assert gr.eligible_job(lane='publication')['slug']=='publication'
    assert gr.eligible_job(lane='production')['slug']=='designer'
    gr.set_stage('designer','PUBLISH_PENDING')
    assert gr.eligible_job(lane='production') is None
    assert gr.defer_if_provider_waiting('planner-b','planning')
    assert gr.load_job('planner-b')['runtime_retries']['planning']==0
    assert gr.load_job('planner-b')['next_retry_at']==gr.load_job('planner-a')['next_retry_at']
    assert gr.eligible_job(now=NOW+timedelta(minutes=5),lane='production')['slug'] in {'planner-a','planner-b'}

def test_review_retry_resumes_reviewer_without_rerunning_writer():
    job('a','WRITER_PENDING')
    gr.defer_provider('a',role='reviewer',reason=CREDIT)
    assert worker._inspect('a',cache_only=True)['action']=='reviewer'
    def dispatch(role,slug,**kwargs):
        if role=='inspect':
            return {'action':'reviewer' if gr.load_job(slug)['current_stage']=='WRITER_PENDING' else 'coo_review'}
        if role=='reviewer':
            gr.set_stage(slug,'COO_REVIEW_PENDING')
            return {'review_passed':True}
        raise AssertionError(role)
    with patch.object(rt,'execute_role',side_effect=dispatch):
        result={};assert rt._execute_job('a',result,lane='production') is None
        assert result['status']=='awaiting_coo_final_review'

def test_genuine_quality_failure_remains_quality_failure():
    job('a','WRITER_PENDING')
    with patch('operating_profile.normal_profile',return_value=True):
        state=gr.mark_failure('a',stage='writer',failure_class='role_quality',failure_code='WRITER_BLOCKED',reason='product evidence missing',role_return=True,role='writer')
    assert state['current_stage']=='QA_FAILED'
    assert state['quality_ng_by_gate']['writer']==1
    assert state['role_returns']['writer']==1
    assert 'provider_retry' not in state

def test_repeated_provider_retries_never_exhaust_article_budget():
    job('a','WRITER_PENDING')
    with patch('operating_profile.normal_profile',return_value=True):
        for _ in range(12):
            state=gr.mark_failure('a',stage='writer',failure_class='role_quality',failure_code='WRITER_PROVIDER_ERROR',reason=CREDIT,role_return=True,role='writer')
    assert state['status']=='ACTIVE'
    assert state['current_stage']=='WRITER_PENDING'
    assert state['retry_count_by_stage']['writer']==0
    assert state['role_returns']['writer']==0
    assert state['runtime_retries']['writer']==12
    assert not state.get('quality_ng_by_gate')
    assert not (gr.STATE_ROOT/'quality-failure-streak.json').exists()

def test_coordinator_does_not_admit_more_planning_jobs_during_outage():
    roles=[]
    def dispatch(role,slug='',**kwargs):
        roles.append(role)
        if role=='recovery':return {'recovered_provider_holds':['a']}
        if role=='state_queue':return {'eligible':None,'unfinished':[],'provider_wait_roles':['planning']}
        raise AssertionError(role)
    with patch.object(rt,'execute_role',side_effect=dispatch):
        result=rt.run(publish=True,lane='production',recovery_only=True,report_path=None)
    assert result['status']=='provider_deferred'
    assert roles==['recovery','state_queue']
