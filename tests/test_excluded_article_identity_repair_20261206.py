"""Verify the frozen editorial correction files."""
import hashlib
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
FILES = {'articles.html': '86e390de392531276294dc6dcf2539bb94dc5ab4d5d43043711fa0e19e663107', 'products.html': '2b3f6bc0d29c082c316b9aceb1dd997fac5bbb20e8c6ba8a6037b6973776ba15', 'json/products.json': '28851574df717c5887c0b559f4f86ccf5ba5aa4c827c1931cfbc9a9f9751b62c', 'json/articles.json': '906943461cc84c28c74f8f7d97341de21e4dcfc73d41e3acdc330dfaa0b7a55b', 'article/gadget/home-projectors-6-recommendations.html': '067bedb38c8ab139af84d726c6b54c4e4c8891c70e1231f736aa3f1f9c386510', 'article/gadget/essential-portable-water-bottles-6-choices.html': 'a6080b0245f7e4b2a5828ccea20bf958022c7450268027ee5cb44da9919341cb', 'article/gadget/smart-home-appliances-top-6.html': '48eff735fed556fe7a781cf0d53fb311dff0019b330201f9ee2c46a7d1bb9f83', 'themes/summer-comfort.html': '853956afacdc7fbfb8c7fc3bd5baf0ec45b05e36b048bf3090e7760a6bf487be', 'themes/easy-outings.html': '63b69ae8de7d1704ea3d6d522417188e04140176feecf40735061abd11a563ca'}

class VerifiedArticleBodyCorrections(unittest.TestCase):
    def test_exact_preview_files(self):
        for path, digest in FILES.items():
            with self.subTest(path=path):
                self.assertEqual(hashlib.sha256((ROOT / path).read_bytes()).hexdigest(), digest)
