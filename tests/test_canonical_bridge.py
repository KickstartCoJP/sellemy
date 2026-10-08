import unittest
from canonical_bridge import read_binding, append_stage_evidence, EXPECTED_PROJECT

class FakeCanonical:
    def __init__(self):
        self.latest={'status':'in_progress','record_hash':'hash0','message_id':'initial','role_id':'owner'}
        self.events=[]
    def read(self,task_id):
        return {'task':{'task_id':task_id,'task_owner_role_id':'owner','project_id':EXPECTED_PROJECT},'latest':dict(self.latest)}
    def append(self,**payload):
        assert payload['expected_record_hash']==self.latest['record_hash']
        self.events.append(payload)
        self.latest.update({'message_id':payload['message_id'],'record_hash':'hash1','status':'in_progress'})
        return {'record_hash':'hash1'}

class BridgeTests(unittest.TestCase):
    def test_exact_event_readback(self):
        store=FakeCanonical()
        value=append_stage_evidence('TASK-X',job_id='job1',stage='writer',artifact_sha256='a'*64,
                    actor_role_id='owner',expected_record_hash='hash0',tasks=store)
        self.assertTrue(value['verified'])
        self.assertEqual(read_binding('TASK-X',tasks=store)['record_hash'],'hash1')
        self.assertEqual(len(store.events),1)
    def test_stale_and_wait_protected(self):
        store=FakeCanonical()
        values={'task_id':'TASK-X','job_id':'job1','stage':'qa','artifact_sha256':'a'*64,
                'actor_role_id':'owner','tasks':store}
        with self.assertRaisesRegex(RuntimeError,'stale'):
            append_stage_evidence(expected_record_hash='wrong',**values)
        store.latest['status']='user_decision_required'
        with self.assertRaisesRegex(RuntimeError,'waiting'):
            append_stage_evidence(expected_record_hash='hash0',**values)
        self.assertEqual(store.events,[])
    def test_cross_unit_write_denied(self):
        store=FakeCanonical()
        old=store.read
        def cross(task_id):
            state=old(task_id);state['task']['project_id']='SOME-OTHER-BU';return state
        store.read=cross
        with self.assertRaisesRegex(RuntimeError,'cross-unit'):
            append_stage_evidence('TASK-X',job_id='job1',stage='qa',artifact_sha256='a'*64,actor_role_id='owner',expected_record_hash='hash0',tasks=store)
