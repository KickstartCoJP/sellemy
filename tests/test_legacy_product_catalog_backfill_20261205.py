from __future__ import annotations
import collections
import json
import re
import unittest
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SLUGS = ['window-insulation-films-6-picks', 'aroma-diffusers-6-picks', 'electric-kettles-6-picks', 'autumn-gentle-face-cleansers-6-picks', 'mobile-batteries-6-picks', 'countertop-food-processors', 'digital-photo-frames', 'automatic-soup-makers', 'replacement-bathtub-covers', 'warm-washable-mattress-pads-6-picks', 'wool-knitting-yarns', 'autumn-hand-creams-6-picks', 'clothing-washing-machine-nets', 'hand-pruning-shears', 'over-ear-noise-cancelling-headphones-6-picks', 'personal-blenders-6-picks', 'portable-photo-printers-6-picks', 'portable-ssd-6-picks', 'manual-nail-clippers', 'mascaras-6-picks', 'miso-strainers', 'noise-cancelling-earbuds-6-picks', 'loose-leaf-teapots', 'manual-coffee-drippers-6-picks', 'manual-eyelash-curlers', 'compact-clothes-dryers-6-picks', 'everyday-false-eyelashes', 'freestanding-entryway-shoe-racks', 'gratin-baking-dishes-6-picks', 'home-portable-musical-keyboards', 'kitchen-knife-whetstones', 'lip-scrubs-6-picks', 'usb-condenser-microphones-6-picks', 'tablets-6-picks', 'home-bakery-bread-makers-6-picks', 'electric-fruit-vegetable-juicers', 'closet-moisture-absorbers-6-picks', 'christmas-cakes-6-picks', 'capsule-coffee-makers-6-picks', 'bluetooth-tv-audio-transmitters', 'autumn-humidifiers-6-picks', 'autumn-hair-loss-care-shampoo-6-picks', 'adhesive-lint-rollers-for-fabrics', 'air-fryers-6-picks', 'hand-blenders-for-cooking', 'electric-air-dusters', 'bookends-for-shelves-and-desks', 'beard-length-trimmers', 'bathroom-stools', 'book-reading-stands', 'whitening-toothpaste-6-picks', 'leave-in-hair-treatments-6-picks', 'laundry-pretreatment-stain-removers', 'hair-setting-sprays', 'womens-body-shavers-6-picks', 'floor-cleaning-wiper-handles']

class _ProductCards(HTMLParser):
    def __init__(self):
        super().__init__()
        self.paths = collections.Counter()
    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == 'a' and 'item-card' in (a.get('class') or '').split():
            self.paths[a.get('href')] += 1

class LegacyProductCatalogBackfillTest(unittest.TestCase):
    def test_target_article_asins_match_both_public_catalogs(self):
        by_slug = collections.defaultdict(list)
        for row in json.loads((ROOT / 'json/products.json').read_text()):
            by_slug[row.get('articleSlug')].append(row)
        cards = _ProductCards()
        cards.feed((ROOT / 'products.html').read_text())
        self.assertEqual(len(set(SLUGS)), 56)
        for slug in SLUGS:
            with self.subTest(slug=slug):
                rows = by_slug[slug]
                self.assertEqual(len(rows), 6)
                category = rows[0]['category']
                self.assertTrue(all(r['category'] == category for r in rows))
                relative = f'article/{category}/{slug}.html'
                exact = re.findall(r'data-asin="([A-Z0-9]{10})"', (ROOT / relative).read_text())
                self.assertEqual(len(exact), 6)
                self.assertEqual(set(exact), {r['asin'] for r in rows})
                self.assertEqual(cards.paths['/' + relative], 6)
