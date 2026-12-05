"""Verify the frozen editorial correction files."""
import hashlib
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
FILES = {'article/dailygoods/foot-massagers-for-summer-relaxation-6-picks.html': '45f5cffd1ede370caa9127a98ce77b826dabf5cf7691668353582c067a2754e3', 'article/gadget/vr-headsets-6-picks.html': '366f35332ee3411e94d94a37c1713d5a74f15fec57786c0fc308cc29b33e4784', 'article/gadget/home-dehumidifiers-6-picks.html': 'dbeeebb06a5736ef319712f0d69f6c9ad39d249b773da72a26214b1bf02fcd1e', 'article/gadget/hot-sandwich-makers-6-picks.html': '4e5699c79f1d921e10283a8c76c7a02db6c5918fcfe6b1112c29fc0dc624ca82', 'article/gadget/comfortable-morning-toasters.html': '6f15d8bee38789d51ac5172a1dcb80b565e9741f7f2f395179dba32531c38844', 'article/gadget/usb-c-chargers-6-picks.html': 'ec8f6a039307a62375a1d39fe9160b05efb3210c5ab26a7c418b3072c58a9ce0', 'article/gadget/smart-remote-controllers-6-picks.html': '4840adf02c2d19aa68885a96b1d307225cf40aa35a5a8f34b2b4098652209bcb', 'article/gadget/home-security-cameras-6-picks.html': '67354842b647039ff89eebd582b8fa703dc4005911ded06224b57f438652ef25', 'article/gadget/wireless-speakers-6-picks.html': '157be8aab461174bc7ce528a0566c3bc8c2f2f6c1a55c8cf96019a5c8b63df22', 'article/gadget/stay-cool-at-home-6-best-evaporative-coolers.html': '7526181f73a90b9216f06fa094e65401d3bf111fa5f17bd2c61e1bb6692ab7a9', 'article/gadget/electric-coffee-grinders-6-picks.html': '3e44c059b26ec92f61de0e6450bb301083b975e74b7435db98e1928efa5fb210', 'article/gadget/smart-home-appliances-top-6.html': '50580857d8b788aad5b48aba4937c6b62f096c59f1250f22c2b169cf800011e5', 'article/gadget/open-ear-wireless-earbuds-6-picks.html': '9ca72077768829586b63093ddf4385d06c55b2a06698f6418d2bde07e19d4c12', 'article/gadget/massage-guns-6-picks.html': '4ea78318b4846adab14e2f4f86b1ed62ef59715268fa85761701a7f6f4567ae1', 'article/gadget/refrigerators-6-picks.html': 'f3d41394a5c87b59c635fa013d2bae1214260411e3f30be4e695e97942310514', 'article/gadget/wireless-game-controllers-6-picks.html': 'd8ed93f598bbf2372c6c5dd4fc1a4fa8af907e982e497e8f164f0506e4674d79'}

class VerifiedArticleBodyCorrections(unittest.TestCase):
    def test_exact_preview_files(self):
        for path, digest in FILES.items():
            with self.subTest(path=path):
                self.assertEqual(hashlib.sha256((ROOT / path).read_bytes()).hexdigest(), digest)
