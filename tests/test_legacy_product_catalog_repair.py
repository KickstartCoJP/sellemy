from __future__ import annotations
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'pipeline'))
import publish_payload as publisher
from fixtures import valid_evidence, valid_payload


class LegacyProductCatalogRepairTests(unittest.TestCase):
    def test_only_replaces_target_and_preserves_shared_product(self):
        payload, evidence = valid_payload(), valid_evidence()
        slug = evidence['slug']
        wanted = publisher._catalog_product_entries(payload, evidence)
        unrelated = {'articleSlug': 'another-article', 'asin': wanted[0]['asin'], 'name': 'keep old other article'}
        stale = {'articleSlug': slug, 'asin': 'B0STALE001', 'name': 'stale'}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'products.json'
            path.write_text(json.dumps([unrelated, stale, *wanted, stale]), encoding='utf-8')
            with patch.object(publisher, 'PRODUCTS_JSON', path), patch.object(
                publisher, '_backfill_catalog_identities', side_effect=AssertionError('must not update other rows')
            ):
                publisher._sync_products_json(payload, evidence, legacy_repair=True)
                first = path.read_bytes()
                publisher._sync_products_json(payload, evidence, legacy_repair=True)
                self.assertEqual(first, path.read_bytes())
        self.assertEqual(json.loads(first), [unrelated, *wanted])

    def test_input_with_wrong_slug_and_duplicate_products_refused(self):
        slug = 'one'
        rows = [{'asin': f'B0TEST{i:04d}', 'articleSlug': slug} for i in range(1, 7)]
        for bad in ([*rows[:5], rows[0]], [*rows[:5], {**rows[5], 'articleSlug': 'another'}], rows[:5]):
            with self.assertRaisesRegex(ValueError, 'unexpected'):
                publisher._replace_article_catalog_rows([], slug, bad)
