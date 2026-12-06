import re,unittest
from pathlib import Path
class GuideAudit(unittest.TestCase):
    def test_old_guides_keep_urls_without_empty_compare(self):
        r=Path(__file__).resolve().parents[1]
        for path in ('article/beauty/incorporate-plant-extracts.html', 'article/beauty/natural-beauty-routine.html', 'article/dailygoods/comfortable-slippers.html', 'article/dailygoods/convenient-daily-goods.html', 'article/dailygoods/essential-cleaning-tools.html', 'article/dailygoods/scent-of-life.html', 'article/gadget/how-to-choose-indoor-lighting.html'):
            page=(r/path).read_text()
            self.assertIn('class="lead"',page)
            self.assertNotRegex(page,r'id="(?:lowrange|midrange|highrange)"')
            self.assertRegex(page,r'id="how-to-choose".*?<h2>[^<]+</h2></div><p>[^<]+</p>')
            self.assertNotIn('肌の再生を助け',page)
            self.assertNotIn('トラブルを未然に防ぐ',page)
            self.assertNotIn('心を落ち着けたり、気分を高揚',page)
