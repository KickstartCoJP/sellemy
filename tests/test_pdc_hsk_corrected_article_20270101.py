"""Exact safety-copy release, tested without modifying the shared catalog."""
import hashlib
import json
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT / "pipeline"))
import pdc_hsk_catalog_reconciliation as reconciliation

SLUG = reconciliation.SLUG
HTML = "article/beauty/wash-off-face-masks.html"
EXPECTED = {"B01H6EHVK4","B07JQSQJWY","B084362MGM","B00TESNHLS","B0BTP2D1W3"}
BASE = "5af4914ace3528739155e790bd9defc3e953f684"

class CorrectedPdcSafety(unittest.TestCase):
    def test_activation_and_exact_copy(self):
        self.assertTrue(reconciliation.active(ROOT))
        for path, sha in reconciliation.FILES.items():
            self.assertEqual(hashlib.sha256((ROOT/path).read_bytes()).hexdigest(),sha)
        h=(ROOT/HTML).read_text()
        self.assertEqual(set(re.findall(r'data-asin="([^"]+)"', h)),EXPECTED)
        self.assertEqual(h.count('class="item-card"'),5)
        self.assertEqual(h.count('class="link-button"'),15)
        self.assertNotIn(reconciliation.ASIN,h)
        self.assertNotIn("61Ri-Da5-3L",h)
        self.assertEqual(h.count("ワフードメイド 発酵酒粕パック"),1)
        for s in ("HSKパック","4961989609508","製造ロットを問わず自主回収",
                  "目や肌を傷つけるおそれ","使用を控え","商品名と数量",
                  "0120-127131","2026年12月26日〜2027年1月4日は休業",
                  "出荷25ロット","メーカーの案内はロットを限定していません",
                  "pdc_info_20261221.pdf","recallno=2-13094","00000036337",
                  "推薦と購入リンクを保留","蔵元発 灘 純米酒と酒粕のパック"):
            self.assertIn(s,h)
        self.assertNotIn("すべての製品が対象ではありません",h)
        self.assertEqual([x.count('class="item-card"') for x in re.findall(
            r'<section id="(?:popular|sake_ingredients|five_minute_use)">.*?</section>',h,re.S)],[2,1,2])

    def test_retained_affiliate_links_and_source_consistency(self):
        h=(ROOT/HTML).read_text()
        old=subprocess.check_output(["git","show",BASE+":"+HTML],cwd=ROOT,text=True)
        pattern=r'<a\b[^>]*class="link-button"[^>]*>.*?</a>'
        links=re.findall(pattern,h,re.S)
        old_links=re.findall(pattern,old,re.S)
        self.assertEqual(len(links),15)
        self.assertEqual(len(old_links),18)
        self.assertTrue(all(x in old_links for x in links))
        p=json.loads((ROOT/"data/payloads"/(SLUG+".json")).read_text())
        e=json.loads((ROOT/"data/evidence"/(SLUG+".json")).read_text())
        self.assertEqual({x["asin"] for x in e["products"]},EXPECTED)
        self.assertEqual({x["asin"] for g in e["selection"]["axes"] for x in g["products"]},EXPECTED)
        self.assertEqual({x["ref"] for x in p["products"]},
                         {x["ref"] for x in e["products"]})
        self.assertEqual({x["ref"] for x in p["products"]},
                         {r for g in p["comparison_groups"] for r in g["product_refs"]})
        self.assertNotIn("p3",{x["ref"] for x in p["products"]})
        self.assertNotIn("product_acceptance",e)
        self.assertFalse((ROOT/"data/acceptance"/(SLUG+".json")).exists())
