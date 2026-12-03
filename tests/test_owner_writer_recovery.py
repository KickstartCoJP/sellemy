import json
import sys,tempfile
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'pipeline'))
import growth_recovery as r
from tests.fixtures import valid_evidence

def test_owner_remediation_resumes_only_verified_failed_writer():
 with tempfile.TemporaryDirectory() as tmp,patch.object(r,'STATE_ROOT',Path(tmp)),patch.object(r,'JOBS_ROOT',Path(tmp)/'jobs'),patch.object(r,'EVENTS_PATH',Path(tmp)/'events.jsonl'),patch.object(r,'EXECUTION_EVENTS_PATH',Path(tmp)/'execution.jsonl'),patch('operating_profile.normal_profile',return_value=True),patch('comparison_acceptance.product_issues',return_value=[]):
  r.create_job(topic={'slug':'unit-test','category':'gadget'},evidence=valid_evidence(),selection={},planning_provider={},viability_probes=[])
  for _ in range(10):r.mark_failure('unit-test',stage='writer',failure_class='role_quality',failure_code='QA',reason='bad')
  state=r.load_job('unit-test')
  history=r.job_dir('unit-test')/'history.jsonl'
  prior_history=history.read_bytes()
  assert state['current_stage']=='WRITER_FAILED' and state['consecutive_quality_failures']==10
  r.write_artifact('unit-test','owner-quality-case.json',{'case_state':'AWAITING_OWNER_ANALYSIS','job_state_revision':state['updated_at'],'ng_count':10})
  try:r.reopen_writer_failed_after_owner_remediation('unit-test',reason='',verified_revision='1234567');assert False
  except ValueError:pass
  assert r.load_job('unit-test')['consecutive_quality_failures']==10
  assert history.read_bytes()==prior_history
  x=r.reopen_writer_failed_after_owner_remediation('unit-test',reason='image audit actually executed at Writer QA',verified_revision='3df911c')
  assert x['current_stage']=='QA_FAILED' and x['status']=='ACTIVE'
  assert x['quality_ng_by_gate']['writer']==0
  assert r.read_artifact('unit-test','owner-quality-case.json')['case_state']=='REMEDIATED'
  assert x['consecutive_quality_failures']==0
  assert history.read_bytes().startswith(prior_history)
  resumed=json.loads(history.read_bytes().splitlines()[-1])
  assert resumed['event']=='OWNER_REMEDIATION_WRITER_RESUMED'
  assert resumed['detail']['prior_consecutive_quality_failures']==10
  for count in range(1,11):
   post=r.mark_failure('unit-test',stage='writer',failure_class='role_quality',failure_code='QA',reason='bad')
   assert post['consecutive_quality_failures']==count
   assert post['quality_ng_by_gate']['writer']==count
   if count<10:
    assert post['current_stage']=='QA_FAILED' and post['status']=='ACTIVE' and post['next_retry_at']
   else:
    assert post['current_stage']=='WRITER_FAILED' and post['status']=='FAILED' and post['next_retry_at'] is None
