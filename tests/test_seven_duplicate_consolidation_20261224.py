"""Verify the actual staged consolidation against its immutable baseline."""
import collections
import importlib.util
import json
from pathlib import Path
import sqlite3
import subprocess
import xml.etree.ElementTree as ET
import pytest

ROOT=Path(__file__).resolve().parents[1]
BASE="013d982840cf0892d2b8bf4b8b47d355101ef6ae"
spec=importlib.util.spec_from_file_location("consolidation",ROOT/"scripts/stage_seven_duplicate_consolidation_20261224.py")
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
OLD_ART=m.git_json(ROOT,BASE,"json/articles.json")
BY={r["slug"]:r for r in OLD_ART}
OLD_PROD=m.git_json(ROOT,BASE,"json/products.json")
HIST={s:m.git_json(ROOT,h+"^","json/products.json") for s,(_,h) in m.PAIRS.items()}
ACTIVE={r["slug"] for r in OLD_ART if r["status"]=="published" and r["slug"] not in m.PAIRS}
EXPECTED,RESTORED,REMOVED=m.restore_products(OLD_PROD,HIST,ACTIVE)

def baseline(path):
    return subprocess.check_output(["git","show",BASE+":"+path],cwd=ROOT)

@pytest.mark.parametrize("slug,info",m.PAIRS.items())
def test_exact_redirect_and_unchanged_incumbent(slug,info):
    inc=info[0];src=m.article_path(BY[slug]);dst=m.article_path(BY[inc])
    assert (ROOT/src).read_text()==m.redirect(BY[inc])
    assert (ROOT/dst).read_bytes()==baseline(dst)
    assert 'http-equiv="refresh"' not in (ROOT/dst).read_text()
    for folder in ("payloads","evidence","acceptance","eyecatch-receipts"):
        rel=f"data/{folder}/{slug}.json"
        assert (ROOT/rel).read_bytes()==baseline(rel)
    rel=f"img/{slug}/{slug}.webp"
    assert (ROOT/rel).read_bytes()==baseline(rel)

def test_public_catalog_exact_old_rows_restored_and_unrelated_preserved():
    a=json.loads((ROOT/"json/articles.json").read_text())
    p=json.loads((ROOT/"json/products.json").read_text())
    assert a == [r for r in OLD_ART if r["slug"] not in m.PAIRS]
    assert p == EXPECTED and len(RESTORED)==22 and len(REMOVED)==20
    assert len(p)==len(OLD_PROD)-20
    for slug in m.PAIRS:
        assert not any(r.get("articleSlug")==slug for r in p)
    for row in RESTORED.values():
        assert row in p and row["articleSlug"] in ACTIVE
        assert row["asin"] in (ROOT/m.article_path(BY[row["articleSlug"]])).read_text()

def urls(raw):
    return [v.text for v in ET.fromstring(raw).iter() if v.tag.endswith("}loc")]

def test_site_navigation_and_sitemap():
    old=urls(baseline("sitemap.xml"))
    retired={m.DOMAIN+m.article_path(BY[s]) for s in m.PAIRS}
    assert urls((ROOT/"sitemap.xml").read_bytes())==[u for u in old if u not in retired]
    for page in ("index.html","articles.html","products.html"):
        raw=(ROOT/page).read_text()
        for s in m.PAIRS:
            assert m.article_path(BY[s]) not in raw
        assert raw.count('class="article-card"')>=6 if page!="products.html" else 'class="item-card"' in raw
    assert (ROOT/"index.html").read_text().count('class="article-card"')>=6

def test_database_scope(tmp_path):
    old_path=tmp_path/"before.db";old_path.write_bytes(baseline("data/sellemy.db"))
    assert (ROOT/"data/sellemy.db").read_bytes()==baseline("data/sellemy.db")
    migrated=tmp_path/"migrated.db";migrated.write_bytes(old_path.read_bytes())
    import sys
    sys.path.insert(0,str(ROOT/"pipeline"))
    from retired_duplicate_consolidation import reconcile
    with sqlite3.connect(old_path) as old, sqlite3.connect(migrated) as new:
        assert reconcile(new,root=ROOT)=={"already_reconciled":False,"removed_edges":42,"updated_pointers":22,"removed_exclusive_products":20}
        assert reconcile(new,root=ROOT)=={"already_reconciled":True,"removed_edges":0}
        assert new.execute("pragma integrity_check").fetchone()==("ok",)
        assert sorted(old.execute("pragma foreign_key_check").fetchall())==sorted(new.execute("pragma foreign_key_check").fetchall())
        for name in ("articles","features","article_feature_relations","pipeline_runs","evidence"):
            assert old.execute(f"select * from {name}").fetchall()==new.execute(f"select * from {name}").fetchall()
        before_edges=old.execute("select * from product_articles").fetchall()
        assert sorted(new.execute("select * from product_articles").fetchall())==sorted(row for row in before_edges if row[1] not in m.PAIRS)
        new_products={row[0]:row for row in new.execute("select * from products")}
        old_products={row[0]:row for row in old.execute("select * from products")}
        assert set(new_products)==set(old_products)-REMOVED
        for pid,row in new_products.items():
            prior=list(old_products[pid])
            if pid in RESTORED: prior[5]=RESTORED[pid]["articleSlug"]+".html"
            assert tuple(prior)==row

def test_rejects_ambiguous_or_nonactive_old_catalog():
    s=next(iter(m.PAIRS));new={"articleSlug":s,"asin":"B012345678","productId":"AMZ-B012345678"}
    old={**new,"articleSlug":"known"}
    with pytest.raises(ValueError,match="ambiguous"):
        m.restore_products([new],{s:[old,old]},{"known"})
    with pytest.raises(ValueError,match="not in an active"):
        m.restore_products([new],{s:[old]},set())

def test_existing_publication_transaction_applies_retirement(tmp_path,monkeypatch):
    import publish_payload as p
    db=tmp_path/"publication.db";db.write_bytes(baseline("data/sellemy.db"))
    monkeypatch.setattr(p,"DB",db)
    monkeypatch.setattr(p,"ROOT",ROOT)
    payload,evidence=p._load("window-insulation-films")
    assert len(p._upsert_products(payload,evidence))==6
    with sqlite3.connect(db) as conn:
        assert not any(r[0] in m.PAIRS for r in conn.execute("select article_slug from product_articles"))
        assert all(not conn.execute("select 1 from products where product_id=?",(pid,)).fetchone() for pid in REMOVED)

def test_retirement_rollback_leaves_original_edges(tmp_path):
    from retired_duplicate_consolidation import reconcile
    db=tmp_path/"rollback.db";db.write_bytes(baseline("data/sellemy.db"))
    with sqlite3.connect(db) as conn:
        before=conn.execute("select * from product_articles").fetchall()
        with pytest.raises(RuntimeError,match="next publication fails"):
            with conn:
                reconcile(conn,root=ROOT)
                raise RuntimeError("next publication fails")
        assert conn.execute("select * from product_articles").fetchall()==before
