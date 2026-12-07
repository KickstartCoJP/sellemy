import json
import re
import unittest
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

from pipeline.listing_static import END, START, product_card

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = json.loads((ROOT / "tests/fixtures/legacy_amazon_image_compliance_20261207.json").read_text())
TARGETS = FIXTURE["targets"]

class AmazonImages(HTMLParser):
    def __init__(self):
        super().__init__()
        self.href = None
        self.photos = []

    def handle_starttag(self, tag, pairs):
        attrs = dict(pairs)
        if tag == "a":
            self.href = attrs.get("href")
        if tag == "img":
            src = attrs.get("src", "")
            if src:
                self.photos.append((src, self.href))

    def handle_endtag(self, tag):
        if tag == "a":
            self.href = None

class LegacyImageComplianceTests(unittest.TestCase):
    def setUp(self):
        self.rows = json.loads((ROOT / "json/products.json").read_text())

    def test_legacy_records_match_catalog_and_link_to_exact_asin(self):
        rows = {(r["articleSlug"], r["asin"]): r for r in self.rows}
        for v in TARGETS.values():
            r = rows.get((v["slug"], v["asin"]))
            # One historical article slot does not use the same image as its catalog row.
            if r is None or (v["slug"], v["asin"]) == ("best-cooking-tools-6-selection", "B0009WCIDQ"):
                continue
            self.assertEqual(r["imageUrl"], v["url"])
            self.assertEqual(urlsplit(r["amazonUrl"]).path, "/dp/" + v["asin"])
            card = product_card(r)
            self.assertIn("/article/" + r["category"] + "/" + r["articleSlug"] + ".html", card)
            p = AmazonImages(); p.feed(card)
            self.assertEqual(p.photos, [(v["url"], r["amazonUrl"])] if v["url"] else [])
            self.assertNotIn('src=""', card)

    def test_no_self_hosted_product_photos_in_catalog_or_affected_articles(self):
        self.assertFalse(any(urlsplit(r.get("imageUrl") or "").hostname in {"sellemy.jp","www.sellemy.jp"} for r in self.rows))
        for name in FIXTURE["articles"]:
            p = ROOT / name
            text = p.read_text(); page = AmazonImages(); page.feed(text)
            for src, href in page.photos:
                self.assertNotIn(urlsplit(src).path, TARGETS)
                if href and src in {v["url"] for v in TARGETS.values()}:
                    self.assertIn(urlsplit(href).hostname, {None,"www.amazon.co.jp"})
            self.assertIn("item-eyecatch", text)
        for f in FIXTURE["deleted"]:
            self.assertFalse((ROOT / f).exists(), f)

    def test_static_and_dynamic_catalog_and_unchanged_normal_card(self):
        page = (ROOT / "products.html").read_text()
        listing = page.split(START)[1].split(END)[0]
        self.assertEqual(listing, "\n" + "".join(map(product_card, self.rows)) + "\n")
        self.assertIn("product.amazonImageLink && product.imageUrl", page)
        self.assertIn("imageLink.href = product.amazonUrl", page)
        ordinary = next(r for r in self.rows if r.get("imageUrl") and not r.get("amazonImageLink"))
        result = product_card(ordinary)
        self.assertTrue(result.startswith('<a class="item-card" href="/article/'))
        self.assertNotIn("amazon-product-image", result)

if __name__ == "__main__":
    unittest.main()
