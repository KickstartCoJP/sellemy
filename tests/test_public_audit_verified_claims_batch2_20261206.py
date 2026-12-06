import re,subprocess,unittest
from pathlib import Path
class AuditClaimsRound2(unittest.TestCase):
    def test_primary_changes_and_product_links(self):
        root=Path(__file__).resolve().parents[1]
        for slug,new,old in [
            ('anti-slip-snow-boots-6-picks','凍結した路面で滑らないわけではありません','雪道・凍結路に強い！'),
            ('compression-socks-6-picks','足先が開いた靴下型','医療機器認証を受けた段階着圧設計'),
            ('futon-dryers-6-picks','FAAZの布団乾燥機','布団の除菌や消臭をあわせて'),
            ('cordless-vacuum-cleaners-6-picks','Yuussc コードレス掃除機','50000Pa')]:
            p=next((root/'article').glob('*/'+slug+'.html')); h=p.read_text()
            shown=re.sub(r'href="[^"]+"', "", h)
            self.assertIn(new,shown);self.assertNotIn(old,shown)
            before=subprocess.check_output(['git','show','HEAD^:'+str(p.relative_to(root))],cwd=root).decode()
            self.assertEqual(re.findall(r'href="([^"]+)"',before),re.findall(r'href="([^"]+)"',h))
            self.assertEqual(re.findall(r'data-asin="([^"]+)"',before),re.findall(r'data-asin="([^"]+)"',h))
