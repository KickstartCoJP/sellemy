"""Stage only the seven CEO-requested duplicate consolidations.

Run in the isolated repair worktree, never from the production checkout.
The source publication commits establish the displaced catalog rows exactly.
No approval ledger, evidence files, products in incumbent HTML, or images are changed.
"""
from __future__ import annotations
import argparse
import collections
import html
import json
import re
import sqlite3
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOMAIN = "https://www.sellemy.jp/"
PAIRS = {
    "aluminum-foil-selection": ("food-aluminum-foils", "130124a6995e71c8d634e9d9c464c87e2f683856"),
    "wall-clocks-selection": ("wall-clocks", "7903d4ad288755bf01cb0dbece14ac77be13ec9b"),
    "electric-pepper-mills": ("electric-salt-pepper-mills", "fd1734ec4947cdd85e95c6c8dcdc5c5accf236a5"),
    "kitchen-peelers": ("handheld-vegetable-peelers-6-picks", "7234f885870119ce4d58514f48521adbadf784dd"),
    "kitchen-tongs": ("kitchen-cooking-tongs", "d955c4f7e146f2f445ad48c7fce29c6e4eef1480"),
    "makeup-brush-cleansing-liquids": ("makeup-brush-cleaner", "04630fc78e0f87ce64828411703c5cf69d3e08b2"),
    "towel-hangers": ("bathroom-towel-bars", "1e37de807c42cc02918d8989a1158f871e226c09"),
}

def git_json(root, rev, path):
    return json.loads(subprocess.check_output(["git", "show", f"{rev}:{path}"], cwd=root))

def article_path(row):
    return f"article/{row['category']}/{row['slug']}.html"

def redirect(keeper):
    url = DOMAIN + article_path(keeper)
    return ('<!doctype html>\n<html lang="ja">\n<head>\n<meta charset="utf-8">\n'
            '<meta name="viewport" content="width=device-width,initial-scale=1">\n'
            '<title>記事を統合しました - Sellemy</title>\n'
            f'<link rel="canonical" href="{url}">\n'
            f'<meta http-equiv="refresh" content="0; url={url}">\n'
            '</head>\n<body>\n'
            f'<p>この記事は「<a href="{url}">{html.escape(keeper["title"])}</a>」へ統合しました。</p>\n'
            '</body>\n</html>\n')

def restore_products(rows, history, active):
    result = []
    restored, removed = {}, set()
    for row in rows:
        slug = row.get("articleSlug")
        if slug not in PAIRS:
            result.append(row)
            continue
        asin = row["asin"]
        prior = [p for p in history[slug] if p.get("asin") == asin]
        if len(prior) > 1:
            raise ValueError(f"ambiguous prior product: {asin}")
        if prior:
            old = prior[0]
            if old["articleSlug"] not in active or old["articleSlug"] in PAIRS:
                raise ValueError(f"prior product not in an active incumbent: {asin}")
            restored[row["productId"]] = old
            result.append(old)
        else:
            removed.add(row["productId"])
    if set(restored) & removed:
        raise ValueError("conflicting product dispositions")
    return result, restored, removed

def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

def stage(root):
    import sys
    sys.path.insert(0, str(root / "pipeline"))
    from listing_static import sync
    from publish_payload import _update_top
    branch = subprocess.check_output(["git", "branch", "--show-current"], cwd=root, text=True).strip()
    if branch != "repair/bu002-seven-duplicate-consolidation-20261224" or root.name != "sellemy-seven-consolidation-20261224":
        raise ValueError("isolated repair worktree required")
    articles_file, products_file = root/"json/articles.json", root/"json/products.json"
    original_articles = json.loads(articles_file.read_text())
    article_by_slug = {row["slug"]: row for row in original_articles}
    if len(article_by_slug) != len(original_articles):
        raise ValueError("duplicate article identity")
    for slug, (keeper, commit) in PAIRS.items():
        src, dst = article_by_slug[slug], article_by_slug[keeper]
        if src["status"] != "published" or dst["status"] != "published" or src["category"] != dst["category"]:
            raise ValueError("article status/category changed")
        prior = git_json(root, commit, "json/articles.json")
        if not any(x["slug"] == slug for x in prior):
            raise ValueError(f"publication receipt missing: {slug}")
        for a in (src, dst):
            text = (root/article_path(a)).read_text()
            if f'href="{DOMAIN+article_path(a)}"' not in text or 'http-equiv="refresh"' in text:
                raise ValueError(f"canonical article changed: {a['slug']}")
    articles = [row for row in original_articles if row["slug"] not in PAIRS]
    active = {row["slug"] for row in articles if row["status"] == "published"}
    original_products = json.loads(products_file.read_text())
    history = {s: git_json(root, h+"^", "json/products.json") for s, (_, h) in PAIRS.items()}
    counts = collections.Counter(r.get("articleSlug") for r in original_products if r.get("articleSlug") in PAIRS)
    if counts != {s: 6 for s in PAIRS}:
        raise ValueError(f"expected six catalog rows per new article: {counts}")
    products, restored, removed = restore_products(original_products, history, active)
    if (len(restored), len(removed)) != (22,20):
        raise ValueError("product disposition changed")
    for row in restored.values():
        page = (root/article_path(article_by_slug[row["articleSlug"]])).read_text()
        if row["asin"] not in page:
            raise ValueError(f"incumbent product missing: {row['asin']}")
    sitemap = (root/"sitemap.xml").read_text()
    for s in PAIRS:
        url = DOMAIN+article_path(article_by_slug[s])
        exp = r'  <url>\n    <loc>'+re.escape(url)+r'</loc>\n(?:    <lastmod>[^<]+</lastmod>\n)?  </url>\n'
        sitemap, count = re.subn(exp, "", sitemap)
        if count != 1:
            raise ValueError("sitemap scope mismatch")
    db = sqlite3.connect(root/"data/sellemy.db")
    with db:
        prior_fk = sorted(db.execute("pragma foreign_key_check").fetchall())
        db.execute("PRAGMA foreign_keys=ON")
        for slug in PAIRS:
            if db.execute("select count(*) from articles where slug=?", (slug,)).fetchone()[0]:
                raise ValueError("unexpected active article DB row")
            if db.execute("select count(*) from article_feature_relations where article_id=?", (slug,)).fetchone()[0]:
                raise ValueError("unexpected feature relation")
            ids = {p[0] for p in db.execute("select product_id from product_articles where article_slug=?", (slug,))}
            expected = {p["productId"] for p in original_products if p.get("articleSlug")==slug}
            if ids != expected or len(ids)!=6:
                raise ValueError("product edges changed")
            db.execute("delete from product_articles where article_slug=?", (slug,))
        for pid, row in restored.items():
            if not db.execute("select 1 from product_articles where product_id=? and article_slug=?", (pid,row["articleSlug"])).fetchone():
                raise ValueError("incumbent edge missing")
            cur = db.execute("update products set article_file=? where product_id=? and article_file in ("+",".join("?"*len(PAIRS))+")",
                             (row["articleSlug"]+".html",pid,*[s+".html" for s in PAIRS]))
            if cur.rowcount != 1:
                raise ValueError("product pointer changed")
        for pid in removed:
            if db.execute("select 1 from product_articles where product_id=?", (pid,)).fetchone() or db.execute("select 1 from evidence where product_id=?", (pid,)).fetchone():
                raise ValueError("exclusive product has retained references")
            if db.execute("delete from products where product_id=?",(pid,)).rowcount!=1:
                raise ValueError("exclusive product missing")
        if sorted(db.execute("pragma foreign_key_check").fetchall()) != prior_fk:
            raise ValueError("database foreign key violations changed")
    db.close()
    for slug,(keeper,_) in PAIRS.items():
        (root/article_path(article_by_slug[slug])).write_text(redirect(article_by_slug[keeper]),encoding="utf-8")
    write_json(articles_file,articles)
    write_json(products_file,products)
    (root/"sitemap.xml").write_text(sitemap,encoding="utf-8")
    _update_top()
    sync(root=root)
    return {"articles":len(articles),"restored_incumbent_products":len(restored),"retired_exclusive_products":len(removed)}

if __name__ == "__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--stage",action="store_true",required=True)
    p.parse_args()
    print(json.dumps(stage(ROOT),ensure_ascii=False))
