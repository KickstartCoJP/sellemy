import hashlib
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
import pdc_hsk_catalog_reconciliation as pdc


class PdcCatalogSafety(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        files = {}
        for path in pdc.FILES:
            f = self.root / path
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(path.encode())
            files[path] = hashlib.sha256(f.read_bytes()).hexdigest()
        patcher = patch.object(pdc, "FILES", files)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            create table products(product_id text primary key, asin text, article_file text);
            create table product_articles(product_id text, article_slug text, category text,
                article_title text, linked_at text, primary key(product_id,article_slug),
                foreign key(product_id) references products(product_id));
            create table evidence(evidence_id text primary key, product_id text, source_type text,
                source_url text, field_path text, value_json text, verified integer,
                foreign key(product_id) references products(product_id));
            create table unrelated(id integer primary key, data text);
            insert into unrelated values(1,'keep');
        """)
        self.rows=[]
        for asin in (pdc.ASIN,"B084362MGM","B01H6EHVK4","B07JQSQJWY","B00TESNHLS","B0BTP2D1W3"):
            pid="AMZ-"+asin
            self.db.execute("insert into products values(?,?,?)",(pid,asin,pdc.SLUG+".html"))
            self.db.execute("insert into product_articles values(?,?,?,?,?)",(pid,pdc.SLUG,"beauty","title","now"))
            self.rows.append({"productId":pid,"asin":asin,"articleSlug":pdc.SLUG})
        self.db.commit()

    def snapshot(self):
        names = [r[0] for r in self.db.execute("select name from sqlite_master where type='table'")]
        return {n: self.db.execute('select * from "' + n + '" order by rowid').fetchall() for n in names}

    def test_exact_target_only_and_idempotent(self):
        before = self.snapshot()
        self.assertEqual(pdc.reconcile_db(self.db, activated=pdc.active(self.root)), 1)
        self.assertEqual(pdc.reconcile_db(self.db, activated=pdc.active(self.root)), 0)
        after = self.snapshot()
        for table in before:
            expected = before[table]
            if table in ("products", "product_articles"):
                expected = [r for r in expected if r[0] != pdc.PID]
            self.assertEqual(after[table], expected, table)
        expected = [r for r in self.rows if (r.get("articleSlug"),r.get("asin")) != (pdc.SLUG,pdc.ASIN)]
        self.assertEqual(len(self.rows)-len(expected), 1)
        self.assertEqual(pdc.reconcile_json(self.rows, activated=pdc.active(self.root)), expected)
        self.assertEqual(pdc.reconcile_json(expected, activated=pdc.active(self.root)), expected)
        self.assertTrue(any(r.get("asin") == "B084362MGM" for r in expected))

    def test_inert_before_article_and_hash_mismatch(self):
        before = self.snapshot()
        first = self.root / next(iter(pdc.FILES))
        original = first.read_bytes()
        first.write_bytes(b"old article")
        self.assertEqual(pdc.reconcile_db(self.db, activated=pdc.active(self.root)), 0)
        self.assertEqual(pdc.reconcile_json(self.rows, activated=pdc.active(self.root)), self.rows)
        self.assertEqual(before,self.snapshot())
        first.write_bytes(original)
        (self.root / list(pdc.FILES)[1]).write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError,"artifact mismatch"):
            pdc.reconcile_db(self.db, activated=pdc.active(self.root))
        self.assertEqual(before,self.snapshot())

    def test_shared_product_preserves_other_association(self):
        self.db.execute("insert into product_articles values(?,?,?,?,?)",(pdc.PID,"other-slug","beauty","other","now"))
        self.db.commit()
        self.assertEqual(pdc.reconcile_db(self.db, activated=pdc.active(self.root)), 1)
        self.assertEqual(self.db.execute("select article_file from products where product_id=?",(pdc.PID,)).fetchone(),("other-slug.html",))
        self.assertEqual(self.db.execute("select article_slug from product_articles where product_id=?",(pdc.PID,)).fetchall(),[("other-slug",)])
        row={"articleSlug":"other-slug","asin":pdc.ASIN}
        self.assertIn(row,pdc.reconcile_json(self.rows+[row],activated=pdc.active(self.root)))

    def test_rollback_and_reintroduction_guard(self):
        self.db.execute("insert into evidence values(?,?,?,?,?,?,?)",("test-ref",pdc.PID,"source","url","field","{}",0))
        self.db.commit()
        before=self.snapshot()
        with self.assertRaisesRegex(ValueError,"retained evidence"):
            with self.db:
                pdc.reconcile_db(self.db, activated=pdc.active(self.root))
        self.assertEqual(before,self.snapshot())
        with self.assertRaisesRegex(ValueError,"reintroduce"):
            pdc.guard_incoming({"slug":pdc.SLUG,"products":[{"asin":pdc.ASIN}]})
        pdc.guard_incoming({"slug":"other","products":[{"asin":pdc.ASIN}]})

    def test_snapshot_survives_render_and_guard_survives_changed_copy(self):
        activated=pdc.active(self.root)
        (self.root / next(iter(pdc.FILES))).write_bytes(b"updated HTML")
        self.assertFalse(pdc.active(self.root))
        self.assertEqual(pdc.reconcile_db(self.db, activated=activated),1)
        self.assertEqual(len(pdc.reconcile_json(self.rows, activated=activated)),len(self.rows)-1)
        with self.assertRaisesRegex(ValueError,"reintroduce"):
            pdc.guard_incoming({"slug":pdc.SLUG,"products":[{"asin":pdc.ASIN}]})
