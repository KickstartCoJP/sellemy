"""Compare the isolated catalog-only candidate with its immutable public parent."""
import hashlib
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"pipeline"))
import pdc_hsk_catalog_reconciliation as pdc
from listing_static import product_card

BASE="bee4b05b6d3756e0c9125c0e590b4527cb1e6802"
def old(path):
    return subprocess.check_output(["git","show",BASE+":"+path],cwd=ROOT)

class ExactCatalogOnly(unittest.TestCase):
    def test_already_published_article_is_unchanged(self):
        self.assertTrue(pdc.active(ROOT))
        for path in pdc.FILES:
            self.assertEqual((ROOT/path).read_bytes(),old(path))
        self.assertEqual((ROOT/"articles.html").read_bytes(),old("articles.html"))
        self.assertEqual((ROOT/"json/articles.json").read_bytes(),old("json/articles.json"))

    def test_json_and_static_only_exact_row(self):
        rows=json.loads(old("json/products.json"))
        target=[x for x in rows if (x.get("articleSlug"),x.get("asin"))==(pdc.SLUG,pdc.ASIN)]
        self.assertEqual(len(target),1)
        self.assertEqual(target[0]["productId"],pdc.PID)
        desired=[x for x in rows if x not in target]
        self.assertEqual(json.loads((ROOT/"json/products.json").read_bytes()),desired)
        self.assertEqual(pdc.reconcile_json(desired,activated=True),desired)
        card=product_card(target[0]).encode()+b"\n"
        original=old("products.html")
        self.assertEqual(original.count(card),1)
        self.assertEqual((ROOT/"products.html").read_bytes(),original.replace(card,b"",1))

    def test_db_all_tables_schema_and_integrity(self):
        with tempfile.TemporaryDirectory() as tmp:
            f=Path(tmp)/"baseline.db"
            f.write_bytes(old("data/sellemy.db"))
            with sqlite3.connect(f"file:{f}?mode=ro",uri=True) as b, sqlite3.connect(f"file:{ROOT/'data/sellemy.db'}?mode=ro",uri=True) as a:
                schema="select * from sqlite_master order by name"
                self.assertEqual(a.execute(schema).fetchall(),b.execute(schema).fetchall())
                for name, in b.execute("select name from sqlite_master where type='table'"):
                    sql='select * from "'+name+'" order by rowid'
                    before=b.execute(sql).fetchall()
                    expected=[r for r in before if r[0]!=pdc.PID] if name in ("products","product_articles") else before
                    if name in ("products","product_articles"):
                        self.assertEqual(len(before)-len(expected),1)
                    self.assertEqual(a.execute(sql).fetchall(),expected,name)
                self.assertEqual(a.execute("pragma integrity_check").fetchone(),("ok",))
                self.assertEqual(a.execute("pragma foreign_key_check").fetchall(),b.execute("pragma foreign_key_check").fetchall())
                self.assertEqual(a.execute("select count(*) from product_articles where article_slug=?",(pdc.SLUG,)).fetchone(),(5,))
                memory=sqlite3.connect(":memory:")
                self.addCleanup(memory.close)
                a.backup(memory)
                self.assertEqual(pdc.reconcile_db(memory,activated=True),0)
