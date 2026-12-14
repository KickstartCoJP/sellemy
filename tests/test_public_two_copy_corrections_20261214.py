import json,re,subprocess,unittest
from html import escape,unescape
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
def baseline(path):
    current=(ROOT/path).read_text()
    orig=subprocess.check_output(['git','show','HEAD:'+path],cwd=ROOT,text=True)
    return subprocess.check_output(['git','show','HEAD^:'+path],cwd=ROOT,text=True) if orig==current else orig
class CopyScope(unittest.TestCase):
    def test_coordinated_public_copy(self):
        catalog=json.loads((ROOT/'json/products.json').read_text())
        original=json.loads(baseline('json/products.json'))
        for slug in ('trackball-mice','body-exfoliating-gloves'):
            f=next((ROOT/'article').glob('*/'+slug+'.html'))
            q=str(f.relative_to(ROOT))
            previous=baseline(q); page=f.read_text()
            links=lambda t:re.findall(r'(?:href|src|data-asin)="[^"]+"',t)
            self.assertEqual(links(page),links(previous))
            d='data/payloads/'+slug+'.json'
            source=json.loads((ROOT/d).read_text())
            before=json.loads(baseline(d))
            self.assertEqual(source['lead'],before['lead'])
            self.assertEqual(source['products'][:5],before['products'][:5])
            old,new=before['products'][5],source['products'][5]
            self.assertEqual({k:v for k,v in old.items() if k not in ('h3','description')},{k:v for k,v in new.items() if k not in ('h3','description')})
            self.assertIn(escape(new['description']),page)
            self.assertIn(escape(new['h3']),page)
            self.assertEqual(sum(q.get('articleSlug')==slug and q.get('description')==new['description'] for q in catalog),1)
            rr=[v for v in original if v.get('articleSlug')==slug and v.get('description')==old['description']]
            self.assertEqual(len(rr),1)
            for row in original:
                if row.get('articleSlug')!=slug:continue
                if row.get('description')!=old['description']:self.assertIn(row,catalog)
        self.assertIn('体用のミットと顔用のスポンジが1枚ずつ', (ROOT/'data/payloads/body-exfoliating-gloves.json').read_text())
        self.assertEqual(json.loads((ROOT/'data/payloads/trackball-mice.json').read_text())['products'][5]['description'].count('Bluetooth接続に対応します。'),0)
