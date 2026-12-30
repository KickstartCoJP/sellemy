from __future__ import annotations

import argparse
import html
import json
import re
import requests
import sqlite3
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo
from pathlib import Path

from affiliate_config import amazon_url

from category_metadata import get_category
from qa import run_qa
from comparison_acceptance import load_receipt
from publish_gate import require_publishing_enabled
from renderer import render_article
from listing_static import sync as sync_static_catalogs
from article_feature_relations import article_related_features, reconcile_published_feature_seeds
from review_gate import run_review_gate

ROOT = Path(__file__).resolve().parents[1]
ARTICLES = ROOT / 'json' / 'articles.json'
PRODUCTS_JSON = ROOT / 'json' / 'products.json'
SITEMAP = ROOT / 'sitemap.xml'
TOP = ROOT / 'index.html'
DB = ROOT / 'data' / 'sellemy.db'
TOP_START = '<!-- PUBLICATION:RECENT:START -->'
TOP_END = '<!-- PUBLICATION:RECENT:END -->'
JST = ZoneInfo('Asia/Tokyo')


def _load(slug: str) -> tuple[dict, dict]:
    payload = json.loads((ROOT / 'data' / 'payloads' / f'{slug}.json').read_text(encoding='utf-8'))
    evidence = json.loads((ROOT / 'data' / 'evidence' / f'{slug}.json').read_text(encoding='utf-8'))
    return payload, evidence


def _jst_now() -> datetime:
    return datetime.now(JST)


def _article_entry(payload: dict, evidence: dict, *, existing: dict | None, now: datetime) -> dict:
    published_at = (existing or {}).get('published_at') or now.isoformat()
    source = (existing or {}).get('published_at_source') or 'publish_event'
    from growth_recovery import read_artifact
    from article_theme import product_theme
    topic = read_artifact(payload['slug'], 'topic.json', {}) or {}
    theme_source = topic if any(topic.get(k) for k in ('product_theme', 'theme', 'title', 'query')) else (existing or {})
    if not any(theme_source.get(k) for k in ('product_theme', 'theme', 'title', 'query')):
        theme_source = {'title': payload['h1']}
    theme = product_theme(theme_source)
    return {
        'article_id': payload['slug'],
        'title': payload['h1'],
        'product_theme': theme,
        'slug': payload['slug'],
        'category': payload['category'],
        'img': evidence['eyecatch_image'],
        'summary': payload['summary'],
        'status': 'published',
        'published_at': published_at,
        'updated_at': now.isoformat(),
        'published_at_source': source,
    }


def require_update_identity(payload: dict, evidence: dict, *, root: Path | None = None) -> str:
    """Require an existing published article and preserve its immutable URL.

    UPDATE is an explicit publication intent. The existing site and registry,
    not the incoming rewritten payload, establish the original URL.
    """
    site = root or ROOT
    slug = payload.get('slug')
    category = payload.get('category')
    if not isinstance(slug, str) or not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', slug):
        raise ValueError('UPDATE requires valid original slug')
    rows = json.loads((site / 'json' / 'articles.json').read_text(encoding='utf-8'))
    matches = [row for row in rows if row.get('slug') == slug]
    if len(matches) != 1:
        raise ValueError('UPDATE requires exactly one existing article')
    existing = matches[0]
    if (existing.get('status') != 'published'
            or existing.get('article_id') != slug
            or existing.get('category') != category
            or evidence.get('slug') != slug or evidence.get('category') != category):
        raise ValueError('UPDATE would change existing article identity')
    canonical = f'https://www.sellemy.jp/article/{category}/{slug}.html'
    baseline_path = site / 'data' / 'evidence' / f'{slug}.json'
    baseline = json.loads(baseline_path.read_text(encoding='utf-8'))
    if (not isinstance(baseline, dict) or baseline.get('canonical_url') != canonical
            or evidence.get('canonical_url') != canonical
            or not (site / 'article' / category / f'{slug}.html').is_file()):
        raise ValueError('UPDATE would change existing canonical URL or article path')
    return canonical


def _update_articles(payload: dict, evidence: dict, *, allow_existing: bool, now: datetime) -> dict:
    rows = json.loads(ARTICLES.read_text(encoding='utf-8'))
    matches = [i for i, row in enumerate(rows) if row.get('slug') == payload['slug']]
    if matches and not allow_existing:
        raise ValueError(f'article slug already exists: {payload["slug"]}')
    if len(matches) > 1:
        raise ValueError(f'article slug is duplicated: {payload["slug"]}')
    if not matches and any(row.get('title') == payload['h1'] for row in rows):
        raise ValueError(f'article title already exists with another slug: {payload["h1"]}')
    existing = rows[matches[0]] if matches else None
    entry = _article_entry(payload, evidence, existing=existing, now=now)
    if matches:
        rows[matches[0]] = entry
        action = 'updated'
    else:
        rows.append(entry)
        action = 'added'
    ARTICLES.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return {'action': action, 'metadata': entry}


def _update_sitemap(evidence: dict, *, updated_at: str) -> str:
    canonical = evidence['canonical_url']
    lastmod = datetime.fromisoformat(updated_at).astimezone(JST).date().isoformat()
    text = SITEMAP.read_text(encoding='utf-8')
    escaped = re.escape(canonical)
    pattern = re.compile(r'(  <url>\n    <loc>'+escaped+r'</loc>\n)(?:    <lastmod>[^<]+</lastmod>\n)?(  </url>)')
    if pattern.search(text):
        replacement = r'\1    <lastmod>' + lastmod + r'</lastmod>\n\2'
        new_text = pattern.sub(replacement, text, count=1)
        SITEMAP.write_text(new_text, encoding='utf-8')
        return 'updated' if new_text != text else 'unchanged'
    entry = f'  <url>\n    <loc>{canonical}</loc>\n    <lastmod>{lastmod}</lastmod>\n  </url>\n'
    if '</urlset>' not in text:
        raise ValueError('sitemap.xml has no closing urlset tag')
    SITEMAP.write_text(text.replace('</urlset>', entry + '</urlset>', 1), encoding='utf-8')
    return 'added'


def _inject_article_times(rendered: str, metadata: dict) -> str:
    published = html.escape(metadata['published_at'], quote=True)
    modified = html.escape(metadata['updated_at'], quote=True)
    tags = (
        f'<meta property="article:published_time" content="{published}">\n'
        f'<meta property="article:modified_time" content="{modified}">'
    )
    if '<meta property="article:published_time"' in rendered:
        rendered = re.sub(r'<meta property="article:published_time" content="[^"]*">', tags.split('\n')[0], rendered, count=1)
        if '<meta property="article:modified_time"' in rendered:
            return re.sub(r'<meta property="article:modified_time" content="[^"]*">', tags.split('\n')[1], rendered, count=1)
    if '</head>' not in rendered:
        raise ValueError('rendered article has no closing head tag')
    return rendered.replace('</head>', tags + '\n</head>', 1)


def _ensure_product_schema(connection: sqlite3.Connection) -> None:
    connection.execute('CREATE UNIQUE INDEX IF NOT EXISTS products_asin_unique ON products(asin) WHERE asin IS NOT NULL')
    connection.execute('''CREATE TABLE IF NOT EXISTS product_articles (
        product_id TEXT NOT NULL, article_slug TEXT NOT NULL, category TEXT NOT NULL,
        article_title TEXT NOT NULL, linked_at TEXT NOT NULL,
        PRIMARY KEY(product_id, article_slug),
        FOREIGN KEY(product_id) REFERENCES products(product_id)
    )''')


def _upsert_products(payload: dict, evidence: dict, *, pdc_reconcile: bool = False) -> list[str]:
    now = datetime.now(timezone.utc).isoformat()
    payload_by_ref = {p['ref']: p for p in payload['products']}
    canonical_ids = []
    with sqlite3.connect(DB) as connection:
        _ensure_product_schema(connection)
        from retired_duplicate_consolidation import reconcile
        reconcile(connection, root=ROOT)
        reconcile_published_feature_seeds(connection, root=ROOT)
        for product in evidence['products']:
            asin = product['asin'].upper()
            old = connection.execute('SELECT product_id FROM products WHERE asin=?', (asin,)).fetchone()
            product_id = f'AMZ-{asin}'
            if old and old[0] != product_id:
                if connection.execute('SELECT 1 FROM products WHERE product_id=?', (product_id,)).fetchone():
                    raise ValueError(f'canonical product id collision for ASIN {asin}')
                connection.execute('UPDATE products SET product_id=? WHERE product_id=?', (product_id, old[0]))
            values = (
                product['amazon_title'], asin, f'{evidence["slug"]}.html',
                amazon_url(asin), product['image_url'],
                product.get('brand'), product.get('observed_price'), now if product.get('observed_price') is not None else None,
                product['amazon_title'], product_id,
            )
            if old:
                connection.execute('''UPDATE products SET canonical_name=?,asin=?,article_file=?,amazon_url=?,image_url=?,status='amazon_verified',brand=?,observed_price=COALESCE(?,observed_price),observed_at=COALESCE(?,observed_at),amazon_title=? WHERE product_id=?''', values)
            else:
                connection.execute('''INSERT INTO products (canonical_name,asin,article_file,amazon_url,image_url,status,brand,observed_price,observed_at,amazon_title,product_id) VALUES (?,?,?,?,?,'amazon_verified',?,?,?,?,?)''', values)
            connection.execute('''INSERT INTO product_articles(product_id,article_slug,category,article_title,linked_at) VALUES(?,?,?,?,?) ON CONFLICT(product_id,article_slug) DO UPDATE SET category=excluded.category,article_title=excluded.article_title,linked_at=excluded.linked_at''', (product_id, evidence['slug'], evidence['category'], payload['h1'], now))
            product['product_id'] = product_id
            canonical_ids.append(product_id)
        from pdc_hsk_catalog_reconciliation import reconcile_db
        reconcile_db(connection, activated=pdc_reconcile)
        connection.commit()
    return canonical_ids


def _catalog_product_entries(payload: dict, evidence: dict) -> list[dict]:
    payload_by_ref = {p['ref']: p for p in payload['products']}
    return [
        {
            'productId': product['product_id'], 'asin': product['asin'],
            'name': payload_by_ref[product['ref']]['h3'],
            'brand': product.get('brand') or '', 'amazonUrl': amazon_url(product['asin']),
            'imageUrl': product['image_url'], 'description': payload_by_ref[product['ref']]['description'],
            'articleSlug': evidence['slug'], 'articleTitle': payload['h1'], 'category': evidence['category'],
        }
        for product in evidence['products']
    ]


def _replace_article_catalog_rows(rows: list[dict], slug: str, desired: list[dict]) -> list[dict]:
    """Only replace links belonging to this article, including shared ASINs."""
    asins = [row.get('asin') for row in desired]
    if (not slug or len(asins) != 6 or len(set(asins)) != 6
            or any(not isinstance(asin, str) or not re.fullmatch(r'[A-Z0-9]{10}', asin) for asin in asins)
            or any(row.get('articleSlug') != slug for row in desired)):
        raise ValueError('unexpected article product listing')
    result = []
    inserted = False
    for row in rows:
        if row.get('articleSlug') == slug:
            if not inserted:
                result.extend(desired)
                inserted = True
        else:
            result.append(row)
    if not inserted:
        result.extend(desired)
    return result


def _reconcile_published_catalog(rows: list[dict], slugs: list[str], load_job) -> tuple[list[dict], dict]:
    """Replay only the fixed, previously approved recovery cohort in the normal publication unit."""
    reconciled = []
    skipped = []
    for slug in slugs:
        if not isinstance(slug, str) or not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', slug):
            skipped.append([str(slug), 'invalid_slug'])
            continue
        try:
            job = load_job(slug)
            cat = job.get('category')
            if (job.get('source'), job.get('current_stage')) != ('legacy_repair', 'PUBLISHED') or cat not in ('beauty', 'dailygoods', 'gadget'):
                skipped.append([slug, 'not_exact_published_recovery'])
                continue
            payload, evidence = _load(slug)
            canonical = f'https://www.sellemy.jp/article/{cat}/{slug}.html'
            if (payload.get('slug'), evidence.get('slug'), evidence.get('category'), evidence.get('canonical_url')) != (slug, slug, cat, canonical):
                skipped.append([slug, 'published_identity_mismatch'])
                continue
            body = (ROOT / 'article' / cat / f'{slug}.html').read_text(encoding='utf-8')
            ids = re.findall(r'data-asin="([A-Z0-9]{10})"', body)
            desired = _catalog_product_entries(payload, evidence)
            if len(ids) != 6 or len(set(ids)) != 6 or set(ids) != {x['asin'] for x in desired}:
                skipped.append([slug, 'published_product_mismatch'])
                continue
            before = [x for x in rows if x.get('articleSlug') == slug]
            if before != desired:
                rows = _replace_article_catalog_rows(rows, slug, desired)
                reconciled.append(slug)
        except (OSError, ValueError, KeyError, TypeError):
            skipped.append([slug, 'unavailable_exact_published_artifacts'])
    return rows, {'updated_articles': reconciled, 'skipped': skipped}


def _sync_products_json(payload: dict, evidence: dict, *, legacy_repair: bool = False, load_recovery_job=None, pdc_reconcile: bool = False) -> dict:
    from pdc_hsk_catalog_reconciliation import reconcile_json
    rows = json.loads(PRODUCTS_JSON.read_text(encoding='utf-8'))
    desired = _catalog_product_entries(payload, evidence)
    if legacy_repair:
        slug = evidence['slug']
        previous = [row for row in rows if row.get('articleSlug') == slug]
        fresh = _replace_article_catalog_rows(rows, slug, desired)
        backfill = {'updated_articles': [], 'skipped': []}
        if load_recovery_job is not None:
            scope = json.loads((ROOT / 'config/legacy-catalog-repair-20261205.json').read_text(encoding='utf-8'))
            fresh, backfill = _reconcile_published_catalog(fresh, scope['slugs'], load_recovery_job)
        fresh = reconcile_json(fresh, activated=pdc_reconcile)
        if fresh != rows:
            PRODUCTS_JSON.write_text(json.dumps(fresh, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        return {'reconciled_article': slug, 'replaced_rows': len(previous), 'total': len(fresh), 'backfill': backfill}
    backfilled = _backfill_catalog_identities(rows)
    index = {str(row.get('asin', '')).upper(): i for i, row in enumerate(rows) if row.get('asin')}
    image_index = {row.get('imageUrl'): i for i, row in enumerate(rows) if row.get('imageUrl')}
    added = updated = 0
    for entry in desired:
        position = index.get(entry['asin'], image_index.get(entry['imageUrl']))
        if position is not None:
            rows[position] = entry
            index[entry['asin']] = position
            image_index[entry['imageUrl']] = position
            updated += 1
        else:
            index[entry['asin']] = len(rows)
            rows.append(entry)
            added += 1
    rows = reconcile_json(rows, activated=pdc_reconcile)
    PRODUCTS_JSON.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return {'added': added, 'updated': updated, 'identity_backfilled': backfilled, 'total': len(rows)}


def _image_identity_key(url: str | None) -> str:
    filename = (url or '').rsplit('/', 1)[-1]
    return re.split(r'\._(?:AC|SL|SY|SX)', filename, maxsplit=1)[0].lower()


def _backfill_catalog_identities(rows: list[dict]) -> int:
    """Attach DB canonical identity to legacy catalog rows without rewriting display copy/assets."""
    with sqlite3.connect(DB) as connection:
        connection.row_factory = sqlite3.Row
        products = connection.execute('SELECT product_id,asin,article_file,amazon_url,image_url,brand FROM products WHERE asin IS NOT NULL').fetchall()
    by_article_image = {}
    for product in products:
        slug = product['article_file'][:-5] if product['article_file'].endswith('.html') else product['article_file']
        by_article_image.setdefault((slug, _image_identity_key(product['image_url'])), []).append(product)
    count = 0
    for row in rows:
        if row.get('asin'):
            continue
        matches = by_article_image.get((row.get('articleSlug'), _image_identity_key(row.get('imageUrl'))), [])
        if len(matches) != 1:
            continue
        product = matches[0]
        row.update({'productId': product['product_id'], 'asin': product['asin'], 'amazonUrl': product['amazon_url']})
        if product['brand'] and not row.get('brand'):
            row['brand'] = product['brand']
        count += 1
    return count


def _update_top() -> dict:
    text = TOP.read_text(encoding='utf-8')
    old_og = 'https://takayuki-sexy-suzuki.github.io/sellemy/'
    text = text.replace(old_og, 'https://www.sellemy.jp/')
    articles = json.loads(ARTICLES.read_text(encoding='utf-8'))
    from cover_webp import cover_card_path
    cards = []
    for row in reversed(articles[-6:]):
        category = get_category(row['category'])
        cards.append(
            f'<a class="article-card" href="/article/{category.slug}/{html.escape(row["slug"])}.html">'
            f'<img src="{html.escape(cover_card_path(row), quote=True)}" alt="{html.escape(row["title"])}" />'
            f'<div class="article-text"><span class="article-category">{category.label}</span><h2>{html.escape(row["title"])}</h2><p class="summary">{html.escape(row["summary"])}</p></div></a>'
        )
    block = f'{TOP_START}\n<section class="recent-publications"><div class="section-title"><h2>新着記事</h2></div><div class="article-list">{"".join(cards)}</div><p class="recent-navigation"><a href="/articles.html">美容・家電・日用品の比較記事をもっと見る</a><a href="/products.html">紹介商品をカテゴリ別に探す</a></p></section>\n{TOP_END}'
    if TOP_START in text and TOP_END in text:
        before, rest = text.split(TOP_START, 1)
        _old, after = rest.split(TOP_END, 1)
        text = before + block + after
    else:
        marker = '<!-- フッター -->'
        if marker not in text:
            raise ValueError('index.html has no footer insertion marker')
        text = text.replace(marker, f'{block}\n\n  {marker}', 1)
    TOP.write_text(text, encoding='utf-8')
    return {'recent_articles': min(6, len(articles)), 'og_url': 'https://www.sellemy.jp/'}


def _affiliate_preflight(rendered: str) -> dict:
    links = [(html.unescape(url), label) for url, label in re.findall(r'href="([^"]+)"[^>]*>(Amazon|楽天|Yahoo)</a>', rendered)]
    if len(links) != 18:
        raise RuntimeError(f'affiliate link count invalid: {len(links)}')
    status = []
    for url, label in links:
        response = requests.get(url, timeout=8, allow_redirects=False, headers={'User-Agent': 'Mozilla/5.0'})
        code = int(response.status_code)
        if code < 200 or code >= 400:
            raise RuntimeError(f'affiliate link preflight failed: {label} HTTP {code}')
        status.append({'label': label, 'status': code})
    return {
        'count': len(status),
        'amazon': sum(x['label'] == 'Amazon' for x in status),
        'rakuten': sum(x['label'] == '楽天' for x in status),
        'yahoo': sum(x['label'] == 'Yahoo' for x in status),
        'statuses': status,
    }


def _require_article_eyecatch(output: Path) -> None:
    if not output.is_file() or output.stat().st_size == 0:
        raise RuntimeError('article eyecatch data missing')


def run(slug: str, *, apply: bool, allow_existing: bool, controlled: bool = False) -> dict:
    if apply and not controlled:
        require_publishing_enabled(ROOT)
    payload, evidence = _load(slug)
    if allow_existing:
        require_update_identity(payload, evidence)
    if not apply:
        # Explicit offline diagnostic only; not on the publication path.
        acceptance = load_receipt(ROOT, slug)
        rendered = render_article(payload, evidence, related_features=article_related_features(slug, db_path=DB))
        findings = run_review_gate(payload, evidence)
        qa = run_qa(rendered, payload, evidence, acceptance=acceptance)
        return {'slug': slug, 'review_findings': [repr(f) for f in findings], 'qa': qa, 'applied': False}
    from growth_recovery import read_artifact, load_job
    from unified_article_review import publication_review
    job = load_job(slug)
    if job.get('current_stage') != 'PUBLISH_PENDING':
        raise RuntimeError('article is not pending publication')
    publication_review(slug, payload=payload, evidence=evidence)
    from pdc_hsk_catalog_reconciliation import active as pdc_active, guard_incoming
    guard_incoming(evidence)
    pdc_reconcile = pdc_active(ROOT)
    from cover_webp import cover_display_url, cover_path
    eyecatch_path = ROOT / cover_path(slug)
    _require_article_eyecatch(eyecatch_path)
    display_evidence = {**evidence, 'eyecatch_image': cover_display_url(evidence['eyecatch_image'], slug)}
    rendered = render_article(payload, display_evidence, related_features=article_related_features(slug, db_path=DB), validate=False)
    result = {'slug': slug, 'applied': False}
    now = _jst_now()
    article_metadata = _update_articles(payload, display_evidence, allow_existing=allow_existing, now=now)
    rendered = _inject_article_times(rendered, article_metadata['metadata'])
    article_path = ROOT / 'article' / evidence['category'] / f'{slug}.html'
    article_path.write_text(rendered + '\n', encoding='utf-8')
    result['articles_json'] = article_metadata
    result['canonical_product_ids'] = _upsert_products(payload, evidence, pdc_reconcile=pdc_reconcile)
    result['products_json'] = _sync_products_json(payload, evidence, legacy_repair=job.get('source') == 'legacy_repair',
                                                   load_recovery_job=load_job, pdc_reconcile=pdc_reconcile)
    result['top'] = _update_top()
    result['static_catalogs'] = sync_static_catalogs()
    result['sitemap'] = _update_sitemap(evidence, updated_at=article_metadata['metadata']['updated_at'])
    result['article_path'] = str(article_path.relative_to(ROOT))
    result['eyecatch_path'] = str(eyecatch_path.relative_to(ROOT))
    result['applied'] = True
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description='Review, QA, render, and stage one complete publication unit.')
    parser.add_argument('slug'); parser.add_argument('--apply', action='store_true'); parser.add_argument('--allow-existing', action='store_true')
    args = parser.parse_args()
    result = run(args.slug, apply=args.apply, allow_existing=args.allow_existing)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if not args.apply and (result['review_findings'] or not result['qa']['overall_pass']):
        raise SystemExit(2)


if __name__ == '__main__':
    main()
