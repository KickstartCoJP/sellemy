import inspect
from role_execution_writer import writer as _writer_stage
from growth_recovery import mark_failure

def test_writer_has_no_retry_limit():
    assert 'writer retry exhausted' not in inspect.getsource(_writer_stage)

def test_quality_retry_is_uncapped_until_tenth_consecutive_failure(tmp_path,monkeypatch):
    import growth_recovery as gr
    for name,path in {'STATE_ROOT':tmp_path,'JOBS_ROOT':tmp_path/'jobs','EVENTS_PATH':tmp_path/'events.jsonl'}.items():
        monkeypatch.setattr(gr,name,path)
    monkeypatch.setattr('operating_profile.normal_profile',lambda:True)
    slug='quality-retry-contract'
    gr.create_job(topic={'slug':slug,'category':'gadget'},evidence={},selection={},planning_provider={},viability_probes=[])
    for count in range(1,11):
        state=mark_failure(slug,stage='writer',failure_class='role_quality',failure_code='REVIEW_QA_FAILED',reason='verified rejection',role='writer',role_return=True)
        assert state['consecutive_quality_failures']==count
        assert state['status']==('ACTIVE' if count<10 else 'FAILED')
        assert state['current_stage']==('QA_FAILED' if count<10 else 'WRITER_FAILED')

def test_tenth_quality_failure_requires_ceo_inspection(tmp_path, monkeypatch):
    import growth_recovery as gr
    monkeypatch.setattr(gr, 'JOBS_ROOT', tmp_path/'jobs')
    monkeypatch.setattr(gr, 'EVENTS_PATH',tmp_path/'events.jsonl')
    monkeypatch.setattr(gr, 'STATE_ROOT',tmp_path)
    initial={'schema_version':1,'slug':'testcase','status':'ACTIVE','current_stage':'WRITER_PENDING',
             'created_at':gr._iso(),'updated_at':gr._iso(),'next_retry_at':gr._iso()}
    gr._save_state(initial,event='CREATED')
    from unittest.mock import patch
    with patch('operating_profile.normal_profile',return_value=True):
        for n in range(10):
            result=gr.mark_failure('testcase',stage='writer',failure_class='role_quality',
                                   failure_code='REVIEW_QA_FAILED',reason='needs revision',role='writer',role_return=True)
            assert result['status'] == ('ACTIVE' if n < 9 else 'FAILED')
    assert result['current_stage']=='WRITER_FAILED'
    assert gr.read_artifact('testcase','ceo-inspection-required.json')['failure_count']==10

def test_legacy_selection_requires_new_planning(tmp_path, monkeypatch):
    import growth_recovery as gr
    monkeypatch.setattr(gr,'JOBS_ROOT',tmp_path/'jobs')
    monkeypatch.setattr(gr,'EVENTS_PATH',tmp_path/'events.jsonl')
    s={'schema_version':1,'slug':'old-case','status':'FAILED','current_stage':'WRITER_FAILED',
       'created_at':gr._iso(),'updated_at':gr._iso(),'next_retry_at':None}
    gr._save_state(s,event='CREATED')
    gr.write_artifact('old-case','topic.json',{'slug':'old-case'})
    assert gr.recover_legacy_failed_jobs()==['old-case']
    assert gr.load_job('old-case')['status']=='DISCARDED'
    assert gr.read_artifact('old-case','planning-restart-required.json')['previous_stage']=='WRITER_FAILED'


def test_published_site_job_is_never_discarded_by_legacy_schema(tmp_path, monkeypatch):
    import growth_recovery as gr
    monkeypatch.setattr(gr,'JOBS_ROOT',tmp_path/'jobs')
    monkeypatch.setattr(gr,'EVENTS_PATH',tmp_path/'events.jsonl')
    published={'schema_version':1,'slug':'published-old-schema','status':'ACTIVE',
        'current_stage':'WRITER_PENDING','published_commit':'a'*40,
        'created_at':gr._iso(),'updated_at':gr._iso(),'next_retry_at':None}
    gr._save_state(published,event='CREATED')
    gr.write_artifact('published-old-schema','selection.json',{'axes':[]})
    assert gr.recover_legacy_failed_jobs()==[]
    state=gr.load_job('published-old-schema')
    assert state['status']=='ACTIVE'
    assert state['published_commit']=='a'*40
