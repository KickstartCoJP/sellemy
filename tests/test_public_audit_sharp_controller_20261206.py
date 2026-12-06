import json,re,unittest
from pathlib import Path
class Verified(unittest.TestCase):
    def test_live_candidates_replace_exact_slots(self):
        r=Path(__file__).resolve().parents[1]
        p=json.loads((r/'json/products.json').read_text())
        for s,new,old,txt in [
            ('humidifying-air-purifiers-6-picks','B0CL954B27','B0FHGN1TQV','最大加湿量は500mL/h'),
            ('wireless-game-controllers-6-picks','B0DM18Q2M1','B0HDRT5SXL','ファームウェアを更新')]:
            h=(r/'article/gadget'/(s+'.html')).read_text()
            ids=re.findall(r'data-asin="([A-Z0-9]{10})"',h)
            self.assertEqual(len(set(ids)),6)
            self.assertCountEqual(ids,[x['asin'] for x in p if x['articleSlug']==s])
            self.assertIn(f'/dp/{new}?tag=sellemy-22',h)
            self.assertNotIn(old,h)
            self.assertIn(txt,h)
