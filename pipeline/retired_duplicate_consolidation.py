"""Reconcile the CEO-reviewed seven-article consolidation in the existing
normal publication transaction, avoiding a stale binary DB in the release PR.
No network, no new job or release route, and no effects on other articles.
"""
from __future__ import annotations
import json
from pathlib import Path

PAIRS = {'aluminum-foil-selection': 'food-aluminum-foils', 'wall-clocks-selection': 'wall-clocks', 'electric-pepper-mills': 'electric-salt-pepper-mills', 'kitchen-peelers': 'handheld-vegetable-peelers-6-picks', 'kitchen-tongs': 'kitchen-cooking-tongs', 'makeup-brush-cleansing-liquids': 'makeup-brush-cleaner', 'towel-hangers': 'bathroom-towel-bars'}
EXPECTED = {'aluminum-foil-selection': ['AMZ-B004GUTY0C', 'AMZ-B07MR676SY', 'AMZ-B07P8XV35P', 'AMZ-B08VSTPCK8', 'AMZ-B09ZTYK4JV', 'AMZ-B0DK8DRMX8'], 'wall-clocks-selection': ['AMZ-B008TLF4CG', 'AMZ-B07GJQG679', 'AMZ-B08FM4DYV2', 'AMZ-B0CPSBM2TC', 'AMZ-B0DN4SF5FP', 'AMZ-B0GY2JRQ46'], 'electric-pepper-mills': ['AMZ-B09MSXWRJP', 'AMZ-B0BV9B1NJR', 'AMZ-B0CY4TMTST', 'AMZ-B0DBSQ5GZC', 'AMZ-B0DNK9KKLH', 'AMZ-B0FH7363JS'], 'kitchen-peelers': ['AMZ-B00004OCIP', 'AMZ-B00004OCIU', 'AMZ-B0009WCIDQ', 'AMZ-B0009WCIE0', 'AMZ-B00J89XOZW', 'AMZ-B0BQF3Y8MP'], 'kitchen-tongs': ['AMZ-B0000CCY1L', 'AMZ-B003L0OYJ4', 'AMZ-B08LN1T5M1', 'AMZ-B08VW7VBW1', 'AMZ-B08VWXNG8D', 'AMZ-B0DJ2QKQNV'], 'makeup-brush-cleansing-liquids': ['AMZ-B076M7PNJR', 'AMZ-B07G14L233', 'AMZ-B07M95DD5N', 'AMZ-B094N8MP3P', 'AMZ-B0D4Y99Q15', 'AMZ-B0D6V3K292'], 'towel-hangers': ['AMZ-B0035IEBAO', 'AMZ-B0083P2PDY', 'AMZ-B00BCVTYXA', 'AMZ-B01BXZTSRG', 'AMZ-B01KXGTYVQ', 'AMZ-B0BBQCRFFH']}
RESTORE = {'AMZ-B0009WCIDQ': 'handheld-vegetable-peelers-6-picks', 'AMZ-B094N8MP3P': 'makeup-brush-cleaner', 'AMZ-B00004OCIP': 'handheld-vegetable-peelers-6-picks', 'AMZ-B0009WCIE0': 'handheld-vegetable-peelers-6-picks', 'AMZ-B0D6V3K292': 'makeup-puff-cleansers-for-home', 'AMZ-B076M7PNJR': 'makeup-brush-cleaner', 'AMZ-B08VWXNG8D': 'kitchen-cooking-tongs', 'AMZ-B0DJ2QKQNV': 'kitchen-cooking-tongs', 'AMZ-B0BV9B1NJR': 'electric-salt-pepper-mills', 'AMZ-B0DNK9KKLH': 'electric-salt-pepper-mills', 'AMZ-B0CY4TMTST': 'electric-salt-pepper-mills', 'AMZ-B0FH7363JS': 'electric-salt-pepper-mills', 'AMZ-B07G14L233': 'makeup-puff-cleansers-for-home', 'AMZ-B08FM4DYV2': 'wall-clocks', 'AMZ-B0GY2JRQ46': 'wall-clocks', 'AMZ-B07GJQG679': 'wall-clocks', 'AMZ-B008TLF4CG': 'wall-clocks', 'AMZ-B08VSTPCK8': 'food-aluminum-foils', 'AMZ-B07P8XV35P': 'food-aluminum-foils', 'AMZ-B07MR676SY': 'food-aluminum-foils', 'AMZ-B00BCVTYXA': 'bathroom-towel-bars', 'AMZ-B0035IEBAO': 'bathroom-towel-bars'}
EXCLUSIVE = frozenset(['AMZ-B00004OCIU', 'AMZ-B0000CCY1L', 'AMZ-B003L0OYJ4', 'AMZ-B004GUTY0C', 'AMZ-B0083P2PDY', 'AMZ-B00J89XOZW', 'AMZ-B01BXZTSRG', 'AMZ-B01KXGTYVQ', 'AMZ-B07M95DD5N', 'AMZ-B08LN1T5M1', 'AMZ-B08VW7VBW1', 'AMZ-B09MSXWRJP', 'AMZ-B09ZTYK4JV', 'AMZ-B0BBQCRFFH', 'AMZ-B0BQF3Y8MP', 'AMZ-B0CPSBM2TC', 'AMZ-B0D4Y99Q15', 'AMZ-B0DBSQ5GZC', 'AMZ-B0DK8DRMX8', 'AMZ-B0DN4SF5FP'])
IDS = frozenset(x for ids in EXPECTED.values() for x in ids)
OLD_FILES = {s+".html" for s in PAIRS}

def reconcile(connection, *, root: Path) -> dict:
    # Do not call commit: this is part of the existing publication transaction.
    placeholders = ",".join("?" for _ in PAIRS)
    edges = connection.execute(
        f"SELECT product_id,article_slug FROM product_articles WHERE article_slug IN ({placeholders})",
        tuple(PAIRS)).fetchall()
    pointers = connection.execute(
        f"SELECT product_id,article_file FROM products WHERE article_file IN ({placeholders})",
        tuple(sorted(OLD_FILES))).fetchall()
    if not edges and not pointers:
        return {"already_reconciled": True, "removed_edges": 0}
    expected = {(pid,slug) for slug,ids in EXPECTED.items() for pid in ids}
    if set(edges) != expected or len(edges) != 42 or any(p[0] not in IDS for p in pointers):
        raise ValueError("seven-article retirement DB baseline changed")
    articles = {x["slug"]:x for x in json.loads((root/"json/articles.json").read_text())}
    if set(PAIRS) & set(articles):
        raise ValueError("retired URLs are still active in articles.json")
    for slug,keeper in PAIRS.items():
        if keeper not in articles or articles[keeper]["status"] != "published":
            raise ValueError("missing incumbent for retirement")
        row=articles[keeper]
        html=(root/"article"/row["category"]/(slug+".html")).read_text()
        expected_url=f"https://www.sellemy.jp/article/{row['category']}/{keeper}.html"
        if f'<link rel="canonical" href="{expected_url}">' not in html or f'<meta http-equiv="refresh" content="0; url={expected_url}">' not in html:
            raise ValueError("retirement redirect is not reflected")
    rows=json.loads((root/"json/products.json").read_text())
    if any(row.get("articleSlug") in PAIRS for row in rows):
        raise ValueError("retired catalog links remain")
    catalog={pid:[row for row in rows if row.get("productId")==pid] for pid in IDS}
    for slug in PAIRS:
        if connection.execute("select 1 from articles where slug=?", (slug,)).fetchone() or connection.execute("select 1 from article_feature_relations where article_id=?", (slug,)).fetchone():
            raise ValueError("unexpected active article/feature relation")
    before_fk=sorted(connection.execute("pragma foreign_key_check").fetchall())
    # Validate all disposition decisions before any write.
    dispositions={}
    ptr=dict(pointers)
    for pid in IDS:
        live={r[0] for r in connection.execute("select article_slug from product_articles where product_id=?", (pid,)) if r[0] not in PAIRS}
        if pid in RESTORE and not live:
            raise ValueError("shared product lost incumbent edge: "+pid)
        if live:
            if pid in ptr:
                destinations={r["articleSlug"] for r in catalog[pid] if r["articleSlug"] in live and r["articleSlug"] in articles}
                if len(destinations)!=1:
                    raise ValueError("ambiguous active product pointer: "+pid)
                dispositions[pid]=next(iter(destinations))+".html"
        else:
            if pid not in EXCLUSIVE or catalog[pid] or connection.execute("select 1 from evidence where product_id=?", (pid,)).fetchone():
                raise ValueError("exclusive product has retained evidence or catalog: "+pid)
            dispositions[pid]=None
    connection.execute(f"delete from product_articles where article_slug in ({placeholders})", tuple(PAIRS))
    for pid,target in dispositions.items():
        if target is None:
            if connection.execute("delete from products where product_id=?", (pid,)).rowcount!=1:
                raise ValueError("exclusive product missing: "+pid)
        else:
            if connection.execute("update products set article_file=? where product_id=?", (target,pid)).rowcount!=1:
                raise ValueError("shared product missing: "+pid)
    if sorted(connection.execute("pragma foreign_key_check").fetchall())!=before_fk:
        raise ValueError("foreign key violations changed")
    return {"already_reconciled":False,"removed_edges":len(edges),"updated_pointers":sum(x is not None for x in dispositions.values()),"removed_exclusive_products":sum(x is None for x in dispositions.values())}
