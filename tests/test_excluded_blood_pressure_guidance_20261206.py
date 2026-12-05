"""Verify the frozen editorial correction files."""
import hashlib
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
FILES = {'article/gadget/health-management-blood-pressure-monitors.html': 'c711592153e0bd61918861fbc5585eef69410cf5685136f79957d56ce7d3eb33'}

class VerifiedArticleBodyCorrections(unittest.TestCase):
    def test_exact_preview_files(self):
        for path, digest in FILES.items():
            with self.subTest(path=path):
                self.assertEqual(hashlib.sha256((ROOT / path).read_bytes()).hexdigest(), digest)
