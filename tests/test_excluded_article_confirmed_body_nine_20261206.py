"""Verify the frozen editorial correction files."""
import hashlib
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
FILES = {'article/dailygoods/2027-wall-desk-calendars-6-picks.html': 'e58e3a17ce8683f66c3ae15948bfb6b123015670e7face0cfeba1db09ec4a71c', 'article/dailygoods/oseibo-gift-sets-6-picks.html': '9e15c163adb2e98851932c1487582ea6647250750cb39bf4d6d5e5a6a19a39a0', 'article/dailygoods/anti-slip-snow-boots-6-picks.html': '5fd87b8a36efaccb25bbb0da225d38a4802242c9c53027f6bd7a687a870db299', 'article/gadget/webcams-6-picks.html': '0ffd6c5aa2e94210b97a205240eeb08ea3a5d900c700c36683d0f965b2fa1caf', 'article/gadget/gaming-chairs-6-picks.html': '79498a90c8bb37abbf3b22abd5b0bc9a2be948ae2997de33d726c7fa2f74a60c', 'article/gadget/heated-vests-6-picks.html': 'e818ca8ed98fed95778dc175ebd263f46294e61db3b01a4d18d86deac614d751', 'article/gadget/home-paper-shredders-6-picks.html': 'e02d294b2b973c625f6a2312af56f1f65039c28fcb21075bcc5cf72a32b748c8', 'article/gadget/electric-tire-inflators-6-picks.html': '1436ecd88a8dc6ccb4d329e40717f5acc680d96e2463c519cdbd1e7d8a4bdcdd', 'article/gadget/gaming-keyboards-6-picks.html': '21f02147f599eefc489ecd9f3dd482fc94411d776645f7afe0f28fda52c64e04'}

class VerifiedArticleBodyCorrections(unittest.TestCase):
    def test_exact_preview_files(self):
        for path, digest in FILES.items():
            with self.subTest(path=path):
                self.assertEqual(hashlib.sha256((ROOT / path).read_bytes()).hexdigest(), digest)
