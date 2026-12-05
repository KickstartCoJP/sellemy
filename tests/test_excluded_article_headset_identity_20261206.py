"""Verify the frozen editorial correction files."""
import hashlib
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
FILES = {'products.html': '648206c00517e725dcac124233cc43785766536831d70c733e2893736081d999', 'json/products.json': '49127a7bd230a285b873cf7ce146519b68da58ddea1870563b9e79dad17a4e83', 'article/gadget/gaming-headsets-6-picks.html': '196f921bd0966d07c763b1a1b2b9331ebdd8e68cdc94bb21236b8866fa81b130'}

class VerifiedArticleBodyCorrections(unittest.TestCase):
    def test_exact_preview_files(self):
        for path, digest in FILES.items():
            with self.subTest(path=path):
                self.assertEqual(hashlib.sha256((ROOT / path).read_bytes()).hexdigest(), digest)
