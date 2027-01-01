"""Exact approved PDC safety article only; never modifies a nonmatching article."""
from hashlib import sha256

SLUG = "wash-off-face-masks"
ASIN = "B0HGWXMHKV"
PID = "AMZ-" + ASIN
FILES = {
    "article/beauty/wash-off-face-masks.html": "449edeb229bac4a1a10a18d72d9bdf5c46cc51896ce905ab00778c3f87b8502b",
    "data/payloads/wash-off-face-masks.json": "41a63ea6096303c44513adcf943442c1561f3b3e517821159cd2a135d1de4db8",
    "data/evidence/wash-off-face-masks.json": "463c2ffac857f27a3093e346dca57866a0622adfb9dda4eef85af77735997708",
}


def active(root):
    # Inert before the separate formally approved article PR is merged.
    paths = list(FILES)
    if not (root / paths[0]).is_file() or sha256((root / paths[0]).read_bytes()).hexdigest() != FILES[paths[0]]:
        return False
    if any(sha256((root / p).read_bytes()).hexdigest() != FILES[p] for p in paths[1:]):
        raise ValueError("PDC safety article artifact mismatch")
    return True


def guard_incoming(evidence):
    # The target-specific recall exclusion is durable even if article copy changes.
    if evidence.get("slug") == SLUG:
        if any(p.get("asin", "").upper() == ASIN for p in evidence["products"]):
            raise ValueError("PDC safety article must not reintroduce recalled item")


def reconcile_db(connection, *, activated):
    if not activated:
        return 0
    before_fk = sorted(connection.execute("pragma foreign_key_check").fetchall())
    rows = connection.execute("select product_id,article_file from products where asin=?", (ASIN,)).fetchall()
    if not rows:
        return 0
    if len(rows) != 1 or rows[0][0] != PID:
        raise ValueError("PDC unexpected canonical identity")
    pointer = rows[0][1]
    refs = {r[0] for r in connection.execute("select article_slug from product_articles where product_id=?", (PID,))}
    other = sorted(refs - {SLUG})
    evidence_ref = connection.execute("select 1 from evidence where product_id=?", (PID,)).fetchone()
    if not other and pointer not in (SLUG + ".html",):
        raise ValueError("PDC unexpected product pointer")
    if not other and evidence_ref:
        raise ValueError("PDC retained evidence reference")
    count = connection.execute("delete from product_articles where product_id=? and article_slug=?", (PID, SLUG)).rowcount
    if other:
        if pointer == SLUG + ".html":
            connection.execute("update products set article_file=? where product_id=?", (other[0] + ".html", PID))
    else:
        connection.execute("delete from products where product_id=?", (PID,))
    if sorted(connection.execute("pragma foreign_key_check").fetchall()) != before_fk:
        raise ValueError("PDC foreign key violations changed")
    return count


def reconcile_json(rows, *, activated):
    if not activated:
        return rows
    return [row for row in rows if not (
        row.get("articleSlug") == SLUG and str(row.get("asin", "")).upper() == ASIN)]
