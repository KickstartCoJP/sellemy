"""Verify the frozen editorial correction files."""
import hashlib
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
FILES = {'products.html': 'd9dfe8d01b18841e24522bc844eb36090a2fa906e5f6b768150606b074724fc5', 'json/products.json': '08b5f21977da1dae9b31b014f17c18df075446e537d2e8c27fd55ca20b6ef0ac', 'article/dailygoods/cool-towels-for-summer-6-picks.html': '33c3e4b45fdf394c1111069b855fa4f17c75f0f40fe416896c38634702cf385d', 'article/gadget/enjoy-summer-portable-fans-6-picks.html': '5a4db47476518e2d4ce625a1bb0e2ef0d2d7b9d4a30cc40cc79f3d4870bc772f'}

class VerifiedArticleBodyCorrections(unittest.TestCase):
    def test_exact_preview_files(self):
        for path, digest in FILES.items():
            with self.subTest(path=path):
                self.assertEqual(hashlib.sha256((ROOT / path).read_bytes()).hexdigest(), digest)
