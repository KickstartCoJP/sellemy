"""PH-OUTING new feature: exact published-article graph and SEO staging acceptance."""
from pathlib import Path
import hashlib
import json
import re
import sqlite3
import sys
from PIL import Image

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'pipeline'))
from purpose_feature_runtime import _ensure_css, replace_related_features_block
from article_feature_relations import article_related_features


def test_feature_build_matches_revised_independent_semantic_evidence():
    feats=json.loads((ROOT/'config/purpose_features_seed.json').read_text())['features']
    feature=next(f for f in feats if f['feature_id']=='PH-OUTING')
    assert feature['slug']=='easy-outings' and feature['seo_state']=='index'
    relations=[r for r in json.loads((ROOT/'config/purpose_relation_seed.json').read_text())['relations'] if r['feature_id']=='PH-OUTING']
    assert len(relations)==15 and sum(r['relation_type']=='core' for r in relations)>=4
    sections=feature['ui_sections'];slugs=[slug for s in sections for slug in s['article_ids']]
    assert len(slugs)==15 and len(set(slugs))==15
    assert set(slugs)=={r['slug'] for r in relations}
    with sqlite3.connect(ROOT/'data/sellemy.db') as db:
        rows=db.execute("SELECT a.slug,r.relation_type FROM article_feature_relations r JOIN articles a ON a.article_id=r.article_id WHERE r.feature_id='PH-OUTING' AND r.active=1").fetchall()
    assert len(rows)==15 and set(r[0] for r in rows)==set(slugs)
    page=(ROOT/'themes/easy-outings.html').read_text()
    assert 'rel="canonical" href="https://www.sellemy.jp/themes/easy-outings.html"' in page
    assert '<nav class="breadcrumb">' in page
    assert '<h1>外出をラクにする</h1>' in page
    assert page.count('class="feature-article-card"')==15
    for r in relations:
        article=ROOT/'article'/next(a['category'] for a in json.loads((ROOT/'json/articles.json').read_text()) if a['slug']==r['slug'])/(r['slug']+'.html')
        assert article.is_file(),r['slug']
        html=article.read_text()
        assert 'href="/themes/easy-outings.html"' in html
        assert 'class="related-feature-card"' in html
        assert 'class="related-feature-card-image"' in html
        assert f'/{r["slug"]}.html' in page
        assert 'Amazon' in html
    assert 'https://www.sellemy.jp/themes/easy-outings.html' in (ROOT/'sitemap.xml').read_text()
    assert 'href="/themes/easy-outings.html"' in (ROOT/'themes/index.html').read_text()
    hero=ROOT/'img/themes/easy-outings.png'
    with Image.open(hero) as img:
        assert img.size==(1536,1024)
    receipt=json.loads((ROOT/'data/feature-eyecatch-receipts/easy-outings.json').read_text())
    assert hashlib.sha256(hero.read_bytes()).hexdigest()==receipt['image_sha256']


def test_purpose_regeneration_keeps_existing_site_css_and_rich_related_cards():
    css=ROOT/'css/style.css'
    before=css.read_bytes()
    _ensure_css()
    assert css.read_bytes()==before
    assert b'related-feature-cards' in before
    assert b'category-catalog' in before
    features=article_related_features('shopping-carry-carts',db_path=ROOT/'data/sellemy.db')
    assert len(features)>=1
    path=ROOT/'article/dailygoods/shopping-carry-carts.html'
    original=path.read_text()
    assert replace_related_features_block(original,features)==original
    assert '<a class="related-feature-card" href="/themes/easy-outings.html">' in original
