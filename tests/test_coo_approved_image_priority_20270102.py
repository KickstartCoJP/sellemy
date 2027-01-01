"""An already-approved image job cannot be starved by scheduled fresh intake."""
from unittest.mock import patch
import growth_runtime as rt

def test_due_approved_image_precedes_fresh_slot():
    job={'slug':'computer-keyboard-covers','status':'ACTIVE','current_stage':'EYECATCH_PENDING'}
    calls=[]
    def role(name,slug='',**kw):
        calls.append((name,slug,kw.get('request')))
        if name=='ceo_reconcile':return {}
        if name=='recovery':return {}
        if name=='state_queue':return {'eligible':job,'unfinished':[job],'provider_wait_roles':[]}
        if name=='scheduler' and kw['request']['operation']=='current_state':
            return {'publish_paused':False,'target_per_day':96}
        if name=='inspect':return {'action':'designer'}
        if name=='designer':return {'eyecatch':{'fixture':True}}
        raise AssertionError(f'unexpected role {name}')
    with patch.object(rt,'require_publishing_enabled'),patch.object(rt,'execute_role',side_effect=role),patch.object(rt,'load_job',return_value=job):
        out=rt.run(publish=True,scheduled=True,lane='production',report_path=None)
    assert out['approved_image_priority']==job['slug']
    assert out['status']=='ready_for_publication' and not out['published']
    assert ('designer',job['slug'],None) in calls
    assert not any(x[0] in {'planning','fresh_create','publish'} for x in calls)
    assert not any(x[0]=='scheduler' and x[2]['operation']=='admit_scheduled' for x in calls)
