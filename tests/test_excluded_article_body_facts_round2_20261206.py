"""Verify the frozen editorial correction files."""
import hashlib
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
FILES = {'article/gadget/wireless-chargers-6-picks.html': 'a771b2e48bb204ee7e8fd82431cb637065d0e8205b3cd3de20c960aa80ab3dba', 'article/gadget/electric-toothbrushes-6-picks.html': '48a0b1ed8c78075f3e571a97ec12c0d66db44e1324249711071d767a41c87253', 'article/gadget/usb-c-docking-stations-6-picks.html': '3c49808ea34778f731c9de0dd902b2b74d6ac982245e6cca1d8945783238f7ec', 'article/gadget/led-lanterns-for-autumn-outings-6-picks.html': '31ca87dc60e38a4886e317e0c992a3b6c5297c62f5d6addee029cdfd276b3765', 'article/gadget/dash-cameras-6-picks.html': 'f7ecc0b7562ba50b2177ba6156ae86adb469b0f74a7d1d25cef81729946015d9', 'article/gadget/foot-spa-baths-6-picks.html': '20debe8168f35f6209df16bebd76fbd7c033e0dd914a713a47dbf23e25afc66f', 'article/gadget/shoe-dryers-6-picks.html': 'af640d0fa3830387d5d6e391726ab23715fe499aac54420143eb6446f1bfe375', 'article/gadget/heated-gloves-6-picks.html': 'bd297c9b67a577afed0d651df40711482e39cbba6db048caaeb1056f9f6b0646', 'article/beauty/summer-refresh-body-scrubs-6-picks.html': 'f2478274042f93a2ae310109936866e70dc0f66164aa99820ab2fc44430d3dac', 'article/beauty/best-vitamin-e-serums-for-summer.html': '269af57fdb7b96795a830d9f44b04b7c85a56f8c31a7920266a264063033de17', 'article/beauty/warming-eye-masks-6-picks.html': '844d99f5ef8f023b5d8bbae0a76c7df3d13aee37d779503142b62e391cbb1dc8', 'article/beauty/summer-skin-protection-primers-6-choices.html': '7c87ff0331c6c32dcf8ed4eabb72c3f3750791b98a5f72a95df33b16993cedb3', 'article/beauty/summer-sunscreen-top6.html': '4d8065c0f3bcbd4e5f2718320c09bed4a7c2e8a5ad513fb858cb65e8a9516b18', 'article/beauty/vitamin-c-serums.html': '0fed68d445d7106691a04c15c78d4a7fe14d08e40c288f3cbc861ab46ce1db3b', 'article/beauty/facial-beauty-devices-6-picks.html': '58b7f925cf1cf756bc20071387be9f85915e626a2491ed14d639b1c026b7a0b2'}

class VerifiedArticleBodyCorrections(unittest.TestCase):
    def test_exact_preview_files(self):
        for path, digest in FILES.items():
            with self.subTest(path=path):
                self.assertEqual(hashlib.sha256((ROOT / path).read_bytes()).hexdigest(), digest)
