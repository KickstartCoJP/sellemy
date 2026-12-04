"""Guard the existing live Sellemy operating-profile/feedback overlay in the Purpose PR."""
import json,unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
class PurposePreflightOverlay(unittest.TestCase):
    def test_existing_live_operating_switches_preserved(self):
        cfg=json.loads((ROOT/'config/operating-profile.json').read_text())
        self.assertIs(cfg['ceo_failed_ten_enabled'],False)
        self.assertIs(cfg['feedback_task_enabled'],False)
        self.assertEqual(cfg['ceo_review_every_n_articles'],10)
        self.assertIs(cfg['postpublish_ceo_enabled'],True)
    def test_existing_feedback_bridge_disabled_flag_preserved(self):
        source=(ROOT/'pipeline/feedback_task_bridge.py').read_text()
        self.assertIn("config.get('feedback_task_enabled') is False",source)
        self.assertIn("'disabled_by_operating_profile': True",source)
if __name__=='__main__':unittest.main()
