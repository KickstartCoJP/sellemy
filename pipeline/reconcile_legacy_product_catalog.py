"""Prepare a reviewed, catalog-only correction for exact previously published articles."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
from pathlib import Path

from listing_static import END, START, product_card
from publish_payload import _catalog_product_entries, _replace_article_catalog_rows

ROOT = Path(__file__).resolve().parents[1]
FIRST_RECOVERY_PARENT = 'e6e53c7c172ea37930a5f1896b13bca93dc32f01'
PRODUCTS_JSON = 'json/products.json'
PRODUCTS_HTML = 'products.html'


def _git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT)


def _commit_file(tip, path):
    return _git('show', f'{tip}:{path}')


def _catalog_html(text, rows):
    if text.count(START) != 1 or text.count(END) != 1:
        raise ValueError('invalid static catalog markers')
    before, tail = text.split(START, 1)
    _, after = tail.split(END, 1)
    return before + START + '\n' + ''.join(product_card(row) for row in rows) + '\n' + END + after


def prepare(tip, slugs):
    if not re.fullmatch(r'[0-9a-f]{40}', tip) or not slugs or len(slugs) != len(set(slugs)):
        raise ValueError('explicit commit and distinct article slugs required')
    before = {item['slug']: item for item in json.loads(_commit_file(FIRST_RECOVERY_PARENT, 'json/articles.json'))}
    live = {item['slug']: item for item in json.loads(_commit_file(tip, 'json/articles.json'))}
    rows = json.loads(_commit_file(tip, PRODUCTS_JSON))
    allowed = {
        found.group(1)
        for line in _git('log', '--first-parent', '--format=%s', f'{FIRST_RECOVERY_PARENT}..{tip}').decode().splitlines()
        if (found := re.fullmatch(r'Publish Writer-generated growth article: ([a-z0-9-]+)(?: \(#\d+\))?', line))
    }
    requested = set(slugs)
    remaining = [row for row in rows if row.get('articleSlug') not in requested]
    report = []
    for slug in slugs:
        if slug not in allowed or slug not in before or slug not in live:
            raise ValueError(f'{slug}: not a verified existing article republish')
        cat = live[slug]['category']
        if before[slug]['category'] != cat or live[slug]['status'] != 'published':
            raise ValueError(f'{slug}: article identity changed')
        article = _commit_file(tip, f'article/{cat}/{slug}.html').decode()
        evidence = json.loads(_commit_file(tip, f'data/evidence/{slug}.json'))
        payload = json.loads(_commit_file(tip, f'data/payloads/{slug}.json'))
        if (evidence.get('slug'), evidence.get('category'), evidence.get('canonical_url'), payload.get('slug')) != (
            slug, cat, f'https://www.sellemy.jp/article/{cat}/{slug}.html', slug,
        ):
            raise ValueError(f'{slug}: publication evidence identity mismatch')
        desired = _catalog_product_entries(payload, evidence)
        found = re.findall(r'data-asin="([A-Z0-9]{10})"', article)
        if len(found) != 6 or set(found) != {row['asin'] for row in desired}:
            raise ValueError(f'{slug}: published body and product IDs do not match')
        old = [r for r in rows if r.get('articleSlug') == slug]
        report.append({'slug': slug, 'before': len(old), 'after': len(desired),
                       'old': len({r.get('asin') for r in old} - set(found)),
                       'missing': len(set(found) - {r.get('asin') for r in old})})
        rows = _replace_article_catalog_rows(rows, slug, desired)
    if [row for row in rows if row.get('articleSlug') not in requested] != remaining:
        raise ValueError('unexpected changes outside the target articles')
    html = _catalog_html(_commit_file(tip, PRODUCTS_HTML).decode(), rows)
    return {
        PRODUCTS_JSON: (json.dumps(rows, ensure_ascii=False, indent=2) + '\n').encode(),
        PRODUCTS_HTML: html.encode(),
    }, report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tip', required=True, help='Exact production source commit')
    parser.add_argument('--apply-to-staging', action='store_true')
    parser.add_argument('slugs', nargs='+')
    args = parser.parse_args()
    products, report = prepare(args.tip, args.slugs)
    if args.apply_to_staging:
        if _git('rev-parse', 'HEAD').decode().strip() != args.tip:
            raise ValueError('staging checkout does not match the source commit')
        if any((ROOT / name).read_bytes() != _commit_file(args.tip, name) for name in products):
            raise ValueError('catalog files already contain local changes')
        for name, contents in products.items():
            (ROOT / name).write_bytes(contents)
    print(json.dumps({'articles': len(report), 'obsolete': sum(r['old'] for r in report),
                      'missing': sum(r['missing'] for r in report), 'staged_only': args.apply_to_staging,
                      'output_sha256': {k: hashlib.sha256(v).hexdigest() for k, v in products.items()},
                      'rows': report}, ensure_ascii=False))


if __name__ == '__main__':
    main()
