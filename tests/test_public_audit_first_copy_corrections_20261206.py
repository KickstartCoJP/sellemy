import json,re,subprocess,unittest
from pathlib import Path

class AuditCopy(unittest.TestCase):
    def test_copy_only_and_scope(self):
        root=Path(__file__).resolve().parents[1]
        checks={
            'throat-lozenges-gargle-6-picks':('メーカーが案内する用途','風邪予防を目的'),
            'summer-sunscreen-top6':('夏の日焼け止め6選','敏感肌の方にも安心してお使いいただけるのが魅力です'),
            'drum-washer-dryers-6-picks':('洗濯容量は8kg、乾燥容量は6kg','洗濯・乾燥容量は8kg'),
            'home-sewing-machines-comparison':('速度調整に対応する初心者向け電動ミシン','縫い目は14種類'),
            'hot-pot-soup-bases-6-picks':('無添加・無塩の粉末だしとだしパック','無添加・無塩にこだわっただしパックタイプ'),
            'gaming-keyboards-6-picks':('75%と60%のコンパクトキーボードを比較','75%レイアウトの個性派'),
        }
        for slug,(new,old) in checks.items():
            p=next((root/'article').glob('*/'+slug+'.html'))
            text=p.read_text()
            self.assertIn(new,text); self.assertNotIn(old,text)
            try: base=subprocess.check_output(['git','show','HEAD^:'+str(p.relative_to(root))],cwd=root).decode()
            except subprocess.CalledProcessError: continue
            hrefs=lambda s:re.findall(r'href="([^"]+)"',s)
            self.assertEqual(hrefs(text),hrefs(base))
            self.assertEqual(re.findall(r'data-asin="([^"]+)"',text),re.findall(r'data-asin="([^"]+)"',base))
        catalog=json.loads((root/'json/products.json').read_text())
        for asin,slug,phrase in [('B0GH7XNZ71','drum-washer-dryers-6-picks','乾燥容量は6kg'),('B07WT23R35','throat-lozenges-gargle-6-picks','口臭の除去'),('B07MFX87LV','summer-sunscreen-top6','注意表示')]:
            rows=[r for r in catalog if r.get('asin')==asin and r.get('articleSlug')==slug]
            self.assertEqual(len(rows),1); self.assertIn(phrase,rows[0]['description'])
