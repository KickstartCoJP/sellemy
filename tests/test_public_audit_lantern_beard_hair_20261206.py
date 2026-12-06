import json,re,unittest
from pathlib import Path

class AuditThree(unittest.TestCase):
    def test_scoped_article_and_catalog_corrections(self):
        r=Path(__file__).resolve().parents[1]
        prod=json.loads((r/'json/products.json').read_text())
        for cat,slug,phrase,new,old,img in [
          ('gadget','led-lanterns-for-autumn-outings-6-picks','強は420lmで約34時間','B0C32ZRZYL','B0FJQPRP97','61Q6MaCv66L'),
          ('beauty','beard-length-trimmers','幅の狭いナロートリマー','B016JNKVHI','B09RF1XQBX','61biOmMpdvL'),
          ('beauty','hair-brushes-for-frizz-6-picks','ドライヤーを当てながら濡れた髪','B0GZV6S1PS',None,None)]:
            h=(r/'article'/cat/(slug+'.html')).read_text()
            a=re.findall(r'data-asin="([A-Z0-9]{10})"',h)
            self.assertEqual(len(set(a)),6)
            self.assertCountEqual(a,[x['asin'] for x in prod if x['articleSlug']==slug])
            self.assertIn(phrase,h)
            self.assertIn(f'https://www.amazon.co.jp/dp/{new}?tag=sellemy-22',h)
            self.assertEqual(h.count('class="link-button"'),18)
            if old: self.assertNotIn(old,h)
            if img: self.assertIn(img,h)
