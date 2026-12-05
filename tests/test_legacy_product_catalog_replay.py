from __future__ import annotations
import json
from pathlib import Path
import sys
from unittest.mock import patch
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'pipeline'))
import publish_payload
from fixtures import valid_evidence, valid_payload


class LegacyProductCatalogReplayTests(unittest.TestCase):
    def test_replay_uses_latest_catalog_and_keeps_unrelated_published_product(self):
        e, d = valid_evidence(), valid_payload()
        slug = e['slug']
        expected = publish_payload._catalog_product_entries(d, e)
        newer_same_id = {**expected[0], 'articleSlug': 'just-published-other-article', 'name': 'Do not replace'}
        source = [{'articleSlug': slug, 'asin': 'B0OBSOLETE'}, newer_same_id]
        recorded = {'source': 'legacy_repair', 'current_stage': 'PUBLISHED', 'category': e['category']}
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            path = base / 'article' / e['category'] / (slug + '.html')
            path.parent.mkdir(parents=True)
            path.write_text(''.join('<div data-asin="' + x['asin'] + '"></div>' for x in expected))
            with patch.object(publish_payload, 'ROOT', base), patch.object(publish_payload, '_load', return_value=(d,e)):
                fresh, result = publish_payload._reconcile_published_catalog(source,[slug],lambda _:recorded)
                same, repeat = publish_payload._reconcile_published_catalog(fresh,[slug],lambda _:recorded)
                self.assertEqual(same, fresh)
                self.assertFalse(repeat['updated_articles'])
                unchanged, skip = publish_payload._reconcile_published_catalog(
                    source, [slug], lambda _: {**recorded,'current_stage':'PUBLISH_PENDING'}
                )
                self.assertEqual(unchanged, source)
                self.assertEqual(skip['skipped'][0][1], 'not_exact_published_recovery')
                path.write_text('<div data-asin="B0OBSOLETE"></div>')
                unchanged, skip = publish_payload._reconcile_published_catalog(source,[slug],lambda _:recorded)
                self.assertEqual(unchanged, source)
                self.assertEqual(skip['skipped'][0][1], 'published_product_mismatch')
        self.assertEqual(result['updated_articles'], [slug])
        self.assertEqual(fresh, [*expected, newer_same_id])
