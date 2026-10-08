import unittest
from cutover_audit import UNIT, REQUIRED, verify

class CutoverTest(unittest.TestCase):
    def test_missing_evidence_fails_closed(self):
        result=verify({})
        self.assertFalse(result['ready'])
        self.assertEqual(len(result['checks']),len(REQUIRED[UNIT]))
    def test_empty_or_noncanonical_evidence_fails_closed(self):
        self.assertFalse(verify({name:{'passed':True,'artifact_sha256':'x'*64,'canonical_event_id':'e','verified_at':'today'} for name in REQUIRED[UNIT]})['ready'])
