"""HTML links remain available without JavaScript and survive publish regeneration."""
from __future__ import annotations

import json
import re
from html.parser import HTMLParser
from pathlib import Path

from pipeline import listing_static


ROOT = Path(__file__).resolve().parents[1]


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hrefs = []

    def handle_starttag(self, tag, attrs):
        if tag == 'a':
            self.hrefs.append(dict(attrs).get('href'))


def test_static_article_and_product_links_match_json():
    articles = json.loads((ROOT / 'json/articles.json').read_text())
    products = json.loads((ROOT / 'json/products.json').read_text())
    for name, rows, kind, slug_key in [
        ('articles.html', articles, 'article-card', 'slug'),
        ('products.html', products, 'item-card', 'articleSlug'),
    ]:
        content = (ROOT / name).read_text()
        assert content.count(listing_static.START) == 1
        assert content.count(listing_static.END) == 1
        block = content.split(listing_static.START)[1].split(listing_static.END)[0]
        parser = Links()
        parser.feed(block)
        expected = [f"/article/{row['category']}/{row[slug_key]}.html" for row in rows]
        assert parser.hrefs == expected
        assert block.count(f'class="{kind}"') == len(rows)
        assert all((ROOT / href.lstrip('/')).is_file() for href in expected)


def test_html_escaping_and_idempotence(tmp_path):
    path = tmp_path / 'articles.html'
    path.write_text('before' + listing_static.START + listing_static.END + 'after')
    row = {'category': 'beauty', 'slug': 'abc', 'title': 'A<&"B', 'summary': '<script>alert(1)</script>'}
    assert listing_static.update(path, [row], kind='article') == 1
    first = path.read_bytes()
    assert b'&lt;script&gt;' in first
    assert b'&lt;&amp;&quot;' in first
    listing_static.update(path, [row], kind='article')
    assert path.read_bytes() == first


def test_home_link_labels_and_amazon_only_in_footer():
    top = (ROOT / 'index.html').read_text()
    assert '美容・家電・日用品の比較記事をもっと見る</a>' in top
    assert '紹介商品をカテゴリ別に探す</a>' in top
    assert 'Amazonのアソシエイトとして' in top
    assert top.count('Amazonのアソシエイトとして') == 1
    assert top.index('<footer>') < top.index('Amazonのアソシエイトとして') < top.index('</footer>')
    assert top.count('site-advertising-notice') == 1


def test_publish_updates_catalogs_and_top_links():
    source = (ROOT / 'pipeline/publish_payload.py').read_text()
    assert "result['static_catalogs'] = sync_static_catalogs()" in source
    assert '美容・家電・日用品の比較記事をもっと見る' in source
    assert "result['top'] = _update_top()" in source


def test_publication_gate_exact_paths_updated():
    from ops.change_contract_gate import publication_paths
    paths = publication_paths('x', 'beauty')
    assert {'articles.html', 'products.html'} <= paths
    assert 'pipeline/listing_static.py' not in paths


def test_each_card_is_a_line_without_changing_links_or_text(tmp_path):
    for kind in ('article', 'product'):
        path = tmp_path / f'{kind}.html'
        path.write_text('before' + listing_static.START + listing_static.END + 'after')
        rows = [
            {'category': 'gadget', 'slug': s, 'articleSlug': s, 'title': 'two\nlines',
             'summary': 'CR\rLF\n & < >', 'name': 'display\nname',
             'imageUrl': '/img/cover.png', 'articleTitle': 'title\nwith line break'}
            for s in ('old', 'new')
        ]
        render = listing_static.article_card if kind == 'article' else listing_static.product_card
        listing_static.update(path, rows, kind=kind)
        block = path.read_text().split(listing_static.START)[1].split(listing_static.END)[0]
        lines = block.strip('\n').split('\n')
        assert len(lines) == len(rows)
        assert [line.replace('&#13;', '\r').replace('&#10;', '\n') for line in lines] == [
            render(row) for row in rows
        ]
        parser = Links()
        parser.feed(block)
        assert parser.hrefs == ['/article/gadget/old.html', '/article/gadget/new.html']
        assert path.read_text().startswith('before' + listing_static.START)
        assert path.read_text().endswith(listing_static.END + 'after')


def test_unrelated_correction_and_append_merge(tmp_path):
    import subprocess

    path = tmp_path / 'articles.html'
    rows = [
        {'category': 'gadget', 'slug': slug, 'title': title, 'summary': summary}
        for slug, title, summary in [
            ('smart-locks', 'Smart locks', 'Original summary'),
            ('unrelated', 'Unrelated', 'Keep this card'),
            ('last', 'Last prior article', 'Keep order'),
        ]
    ]
    fixed = [dict(rows[0], summary='Corrected summary'), *rows[1:]]
    keyboard = dict(rows[-1], slug='wired-keyboards', title='Wired keyboards', summary='Added')
    for name, selected in [('base', rows), ('fix', fixed), ('publish', [*rows, keyboard])]:
        path = tmp_path / name
        path.write_text(listing_static.START + listing_static.END)
        listing_static.update(path, selected, kind='article')
    result = subprocess.run(
        ['git', 'merge-file', '-p', 'fix', 'base', 'publish'],
        cwd=tmp_path, check=True, capture_output=True, text=True,
    )
    assert result.stdout.count('Corrected summary') == 1
    assert 'Original summary' not in result.stdout
    parser = Links()
    parser.feed(result.stdout)
    assert parser.hrefs == [
        '/article/gadget/smart-locks.html',
        '/article/gadget/unrelated.html',
        '/article/gadget/last.html',
        '/article/gadget/wired-keyboards.html',
    ]
