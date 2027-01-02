"""Exercise the actual Purpose and Growth sitemap writers on independent copies."""
from datetime import datetime
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'pipeline'))
import purpose_feature_runtime as purpose
import publish_payload as growth

BASE = purpose.BASE
INDEX = BASE + '/themes/'
FEATURE = BASE + '/themes/runtime-regression-fixture.html'
MUSIC = BASE + '/themes/enjoy-music.html'
NS = '{http://www.sitemaps.org/schemas/sitemap/0.9}'
HISTORIC_BASE = '7d48f3c686f78fc5a7b0697b9ab37466f5364bf5'
HISTORIC_GROWTH = '8e6f42255d95aceeb49176ea88f083f3f6e84fcf'
HISTORIC_MERGE = 'c040ec09a00f90c43342ef0291b203453a52d8fa'


def entry(url, date='2027-01-02', eol=b'\n'):
    return eol.join(line.encode() for line in (
        '  <url>', f'    <loc>{url}</loc>', f'    <lastmod>{date}</lastmod>', '  </url>', ''
    ))


def locs(raw):
    return [node.text for node in ET.fromstring(raw).findall(NS + 'url/' + NS + 'loc')]


def fixture(urls, eol=b'\n'):
    return (b'<?xml version="1.0" encoding="UTF-8"?>' + eol
            + b'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + eol
            + b''.join(entry(u, '2026-12-15', eol) for u in urls) + b'</urlset>' + eol)


def git_sitemap(rev):
    return subprocess.check_output(['git', 'show', rev + ':sitemap.xml'], cwd=ROOT)


def merge(purpose_path, base_path, growth_path):
    return subprocess.run(['git', 'merge-file', '-p', str(purpose_path), str(base_path), str(growth_path)],
                          capture_output=True, check=False)


class PurposeSitemapMergeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.p = self.root / 'purpose.xml'
        self.b = self.root / 'base.xml'
        self.g = self.root / 'growth.xml'

    def purpose_write(self, before, urls):
        self.p.write_bytes(before)
        with patch.object(purpose, 'SITEMAP', self.p), patch.object(purpose, 'datetime') as clock:
            clock.now.return_value = datetime(2027, 1, 2)
            purpose._ensure_sitemap_urls(urls)
        return self.p.read_bytes()

    def growth_write(self, before, urls):
        self.g.write_bytes(before)
        with patch.object(growth, 'SITEMAP', self.g):
            for url in urls:
                self.assertEqual(growth._update_sitemap({'canonical_url': url},
                                 updated_at='2027-01-02T12:00:00+09:00'), 'added')
        return self.g.read_bytes()

    def test_real_music_conflict_and_actual_writers_merge(self):
        before = git_sitemap(HISTORIC_BASE)
        original_growth = git_sitemap(HISTORIC_GROWTH)
        original_merge = git_sitemap(HISTORIC_MERGE)
        normal = [BASE + '/article/dailygoods/document-clear-holders.html',
                  BASE + '/article/gadget/cycling-computers.html',
                  BASE + '/article/gadget/inkjet-photo-paper.html',
                  BASE + '/article/beauty/hair-iron-stands.html']
        self.b.write_bytes(before)
        actual_growth = self.growth_write(before, normal)
        self.assertEqual(actual_growth, original_growth)
        old_append = before.replace(b'</urlset>', entry(MUSIC) + b'</urlset>', 1)
        self.p.write_bytes(old_append)
        self.assertGreater(merge(self.p, self.b, self.g).returncode, 0)
        generated = self.purpose_write(before, [INDEX, MUSIC])
        self.assertEqual(generated.replace(entry(MUSIC), b'', 1), before)
        result = merge(self.p, self.b, self.g)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual(result.stdout.replace(entry(MUSIC), b'', 1), actual_growth)
        self.assertEqual(set(locs(result.stdout)), set(locs(original_merge)))
        self.assertEqual(len(locs(result.stdout)), len(set(locs(result.stdout))))
        for url in normal + [MUSIC]:
            self.assertEqual(locs(result.stdout).count(url), 1)

    def test_current_main_and_next_normal_growth_append(self):
        before = (ROOT / 'sitemap.xml').read_bytes()
        self.b.write_bytes(before)
        new_normal = BASE + '/article/gadget/runtime-regression-fixture.html'
        self.assertNotIn(FEATURE, locs(before))
        self.assertNotIn(new_normal, locs(before))
        purpose_result = self.purpose_write(before, [INDEX, FEATURE, FEATURE])
        growth_result = self.growth_write(before, [new_normal])
        result = merge(self.p, self.b, self.g)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual(result.stdout.replace(entry(FEATURE), b'', 1), growth_result)
        self.assertEqual(purpose_result.replace(entry(FEATURE), b'', 1), before)
        self.assertEqual(set(locs(result.stdout)), set(locs(before)) | {FEATURE, new_normal})
        self.assertEqual(len(locs(result.stdout)), len(locs(before)) + 2)

    def test_idempotent_duplicate_request_and_existing_lastmod(self):
        before = fixture([BASE + '/', INDEX, BASE + '/themes/old.html',
                          BASE + '/article/gadget/old.html'])
        a = self.purpose_write(before, [INDEX, FEATURE, FEATURE])
        b = self.purpose_write(a, [FEATURE, INDEX, FEATURE])
        self.assertEqual(a, b)
        self.assertEqual(a.count(entry(FEATURE)), 1)
        self.assertEqual(a.replace(entry(FEATURE), b'', 1), before)

    def test_crlf_and_unrelated_bytes_preserved(self):
        before = fixture([BASE + '/', INDEX, BASE + '/themes/old.html',
                          BASE + '/article/gadget/old.html'], b'\r\n')
        after = self.purpose_write(before, [FEATURE])
        self.assertEqual(after.replace(entry(FEATURE, eol=b'\r\n'), b'', 1), before)
        self.assertEqual(locs(after), [BASE + '/', INDEX, FEATURE, BASE + '/themes/old.html',
                                      BASE + '/article/gadget/old.html'])

    def test_multiple_new_urls_keep_request_order_and_unique(self):
        before = fixture([BASE + '/', INDEX, BASE + '/article/gadget/old.html'])
        other = BASE + '/themes/another-fixture.html'
        after = self.purpose_write(before, [INDEX, FEATURE, other, FEATURE])
        self.assertEqual(locs(after), [BASE + '/', INDEX, FEATURE, other,
                                      BASE + '/article/gadget/old.html'])
        self.assertEqual(after.replace(entry(FEATURE) + entry(other), b'', 1), before)

    def test_fail_closed_ambiguous_missing_malformed_or_tail_anchor(self):
        cases = [
            fixture([BASE + '/', BASE + '/article/gadget/old.html']),
            fixture([BASE + '/', INDEX, INDEX, BASE + '/article/gadget/old.html']),
            fixture([BASE + '/', BASE + '/article/gadget/old.html', INDEX]),
            fixture([BASE + '/', INDEX, BASE + '/article/gadget/old.html']).replace(b'</urlset>', b''),
            fixture([BASE + '/', INDEX, BASE + '/article/gadget/old.html']).replace(
                b'<loc>' + INDEX.encode() + b'</loc>', b'<loc> ' + INDEX.encode() + b' </loc>'),
            fixture([BASE + '/', INDEX, BASE + '/article/gadget/old.html']).replace(
                b'    <loc>' + INDEX.encode(), b'  <loc>' + INDEX.encode()),
        ]
        for before in cases:
            with self.subTest(before=before):
                with self.assertRaises(ValueError):
                    self.purpose_write(before, [INDEX, FEATURE])
                self.assertEqual(self.p.read_bytes(), before)

    def test_fail_closed_preexisting_duplicate_or_nonpurpose_url(self):
        old = BASE + '/article/gadget/old.html'
        for before, urls in [
            (fixture([BASE + '/', INDEX, old, old]), [FEATURE]),
            (fixture([BASE + '/', INDEX, old]), [BASE + '/article/gadget/invalid.html']),
        ]:
            with self.assertRaises(ValueError):
                self.purpose_write(before, urls)
            self.assertEqual(self.p.read_bytes(), before)


if __name__ == '__main__':
    unittest.main()
