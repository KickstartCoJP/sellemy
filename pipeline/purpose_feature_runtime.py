from __future__ import annotations

import argparse
import hashlib
import html
import json
import shutil
import sqlite3
import subprocess
from datetime import datetime
from pathlib import Path

import article_feature_relations as relations_store
from eyecatch_router import ensure_routed_feature_eyecatch
import purpose_ui
from purpose_ui import ensure_theme_nav, nav_for_path, render_related_features as render_related_features_ui
from typing import Any
import xml.etree.ElementTree as ET

SOURCE_ROOT = Path(__file__).resolve().parents[1]
ROOT = SOURCE_ROOT
DB = ROOT / 'data' / 'sellemy.db'
ARTICLES = ROOT / 'json' / 'articles.json'
RELATION_SEED = ROOT / 'config' / 'purpose_relation_seed.json'
FEATURE_SEED = ROOT / 'config' / 'purpose_features_seed.json'
SITEMAP = ROOT / 'sitemap.xml'
TOP = ROOT / 'index.html'
THEMES = ROOT / 'themes'
BASE = 'https://www.sellemy.jp'
START = '<!-- PURPOSE_RELATED_FEATURES_START -->'
END = '<!-- PURPOSE_RELATED_FEATURES_END -->'

def configure_artifact_root(path: Path) -> None:
    """Select an existing registered feature worktree without importing its code."""
    global ROOT, DB, ARTICLES, RELATION_SEED, FEATURE_SEED, SITEMAP, TOP, THEMES
    target = path.resolve(strict=True)
    if target == SOURCE_ROOT or not target.is_dir():
        raise ValueError('feature artifact root must be a separate Git worktree')
    def common(root):
        result=subprocess.check_output(['git','rev-parse','--path-format=absolute','--git-common-dir'],
                                       cwd=root,text=True).strip()
        return Path(result).resolve()
    def top(root):
        return Path(subprocess.check_output(['git','rev-parse','--show-toplevel'],cwd=root,text=True).strip()).resolve()
    if top(target)!=target or common(target)!=common(SOURCE_ROOT):
        raise ValueError('feature artifact root is not a registered shared-source worktree')
    ROOT=target
    DB=ROOT/'data/sellemy.db'
    ARTICLES=ROOT/'json/articles.json'
    RELATION_SEED=ROOT/'config/purpose_relation_seed.json'
    FEATURE_SEED=ROOT/'config/purpose_features_seed.json'
    SITEMAP=ROOT/'sitemap.xml'
    TOP=ROOT/'index.html'
    THEMES=ROOT/'themes'
    purpose_ui.FEATURES=FEATURE_SEED


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_feature(feature_id: str) -> dict[str, Any]:
    raw = json.loads(FEATURE_SEED.read_text(encoding='utf-8'))
    matches = [x for x in raw.get('features', []) if x.get('feature_id') == feature_id]
    if len(matches) != 1:
        raise ValueError(f'feature seed not found or ambiguous: {feature_id}')
    return matches[0]


def _load_relations(feature_id: str) -> list[dict[str, Any]]:
    raw = json.loads(RELATION_SEED.read_text(encoding='utf-8'))
    return [r for r in raw.get('relations', []) if r.get('feature_id') == feature_id]


def render_related_features(features: list[dict[str, str]]) -> str:
    return render_related_features_ui(features)


def replace_related_features_block(text: str, features: list[dict[str, str]]) -> str:
    block = render_related_features_ui(features)
    if START in text and END in text:
        before, rest = text.split(START, 1)
        _old, after = rest.split(END, 1)
        return ensure_theme_nav(before + block + after)
    marker = '</main>'
    if marker not in text:
        raise ValueError('article has no </main> marker')
    return ensure_theme_nav(text.replace(marker, block + marker, 1))


def _article_path(row: dict[str, Any]) -> Path:
    return ROOT / 'article' / row['category'] / f'{row["slug"]}.html'


def _feature_display_title(title: str) -> str:
    value = str(title or '')
    value = value.replace('徹底比較', '').replace('比較｜', '｜').replace('を比較', '').replace('比較', '')
    value = value.replace('｜｜', '｜').replace('  ', ' ').strip(' ｜')
    return value


def render_feature_page(conn: sqlite3.Connection, feature_id: str) -> str:
    feature_cfg = _load_feature(feature_id)
    feature = conn.execute('''SELECT slug,title,purpose_statement,intro,seo_title,meta_description,hero_image FROM features WHERE feature_id=?''', (feature_id,)).fetchone()
    if not feature:
        raise ValueError(feature_id)
    slug, title, purpose, intro, seo_title, meta_description, hero_image = feature
    rows = conn.execute('''
      SELECT a.slug,a.title,a.category,a.summary,r.relation_type,r.display_order
      FROM article_feature_relations r JOIN articles a ON a.article_id=r.article_id
      WHERE r.feature_id=? AND r.active=1 AND a.status='published'
      ORDER BY CASE r.relation_type WHEN 'core' THEN 0 ELSE 1 END,r.display_order,a.slug
    ''', (feature_id,)).fetchall()
    def card(row: tuple) -> str:
        a_slug, a_title, category, summary, _typ, _order = row
        display_title = _feature_display_title(a_title)
        return (
            f'<a class="feature-article-card" href="/article/{html.escape(category)}/{html.escape(a_slug)}.html">'
            f'<img src="/img/{html.escape(a_slug)}/{html.escape(a_slug)}.png" alt="{html.escape(display_title)}" />'
            f'<div><h3>{html.escape(display_title)}</h3><span class="feature-article-link">記事を見る →</span></div></a>'
        )
    explicit_sections = feature_cfg.get('ui_sections') if isinstance(feature_cfg, dict) else None
    if isinstance(explicit_sections, list) and explicit_sections:
        by_id = {str(row[0]): row for row in rows}
        rendered_sections=[]; used=set()
        for section in explicit_sections:
            if not isinstance(section, dict):
                continue
            heading=str(section.get('heading') or '').strip(); cards=[]
            for article_id in [str(v) for v in (section.get('article_ids') or [])]:
                row=by_id.get(article_id)
                if row is None or article_id in used:
                    continue
                used.add(article_id); cards.append(card(row))
            if heading and cards:
                rendered_sections.append(f'<section><div class="section-title"><h2>{html.escape(heading)}</h2></div><div class="feature-article-list">{"".join(cards)}</div></section>')
        remaining=[row for row in rows if str(row[0]) not in used]
        if remaining:
            rendered_sections.append('<section><div class="section-title"><h2>そのほかの身だしなみケア</h2></div><div class="feature-article-list">'+''.join(card(row) for row in remaining)+'</div></section>')
        sections_html=''.join(rendered_sections)
    else:
        core=''.join(card(row) for row in rows if row[4]=='core')
        supporting=''.join(card(row) for row in rows if row[4]=='supporting')
        core_heading = str(feature_cfg.get('core_heading') or '暮らしが少しよくなるもの')
        sections_html=(f'<section><div class="section-title"><h2>{html.escape(core_heading)}</h2></div><div class="feature-article-list">{core}</div></section>'
            + (f'<section><div class="section-title"><h2>{html.escape(str(feature_cfg.get("supporting_heading") or "暮らしがもっと心地よくなるもの"))}</h2></div><div class="feature-article-list">{supporting}</div></section>' if supporting else ''))
    canonical=f'{BASE}/themes/{slug}.html'
    nav=nav_for_path('/themes/')
    return (
        '<!DOCTYPE html><html lang="ja"><head><meta charset="UTF-8" /><meta name="viewport" content="width=device-width, initial-scale=1.0" />'
        f'<title>{html.escape(seo_title)}</title><meta name="description" content="{html.escape(meta_description)}" />'
        f'<link rel="canonical" href="{canonical}" /><link rel="stylesheet" href="/css/style.css" />'
        '<script async src="https://www.googletagmanager.com/gtag/js?id=G-SZ5RQR5H7L"></script><script src="/js/ga4.js"></script>'
        '</head><body class="feature-detail" data-category="themes">'
        '<header class="site-header"><div class="brand"><a href="/index.html"><img src="/img/sellemy-logo.png" alt="Sellemyロゴ" class="logo" /></a><span class="tagline">選びやすくて、わたしにちょうどいい情報ガイド</span></div>'+nav+'</header><main>'
        f'<nav class="breadcrumb"><ul><li><a href="/index.html">Top</a></li><li><a href="/themes/">特集</a></li><li><span>{html.escape(title)}</span></li></ul></nav>'
        f'<div class="section-title feature-title"><h1>{html.escape(title)}</h1></div>'
        + (f'<img class="feature-hero-image" src="{html.escape(hero_image)}" alt="{html.escape(title)}" />' if hero_image else '')
        + f'<p class="feature-purpose">{html.escape(purpose)}</p><p class="lead">{html.escape(intro)}</p>'
        + sections_html
        + '</main><footer><p>&copy; 2026 Sellemy. All rights reserved.</p></footer></body></html>'
    )


def render_themes_index(conn: sqlite3.Connection) -> str:
    rows = conn.execute('''
      SELECT slug,title,purpose_statement,hero_image FROM features
      WHERE lifecycle_status='published' AND navigation_visibility IN ('promoted','listed')
      ORDER BY editorial_priority DESC,title
    ''').fetchall()
    cards = ''.join(
        f'<a class="feature-card" href="/themes/{html.escape(slug)}.html">'
        + (f'<img class="feature-card-image" src="{html.escape(hero_image)}" alt="" loading="lazy" />' if hero_image else '')
        + f'<div class="feature-card-copy"><h2>{html.escape(title)}</h2><p>{html.escape(purpose)}</p><span class="feature-card-arrow" aria-hidden="true">→</span></div></a>'
        for slug, title, purpose, hero_image in rows
    )
    return (
        '<!DOCTYPE html><html lang="ja"><head><meta charset="UTF-8" /><meta name="viewport" content="width=device-width, initial-scale=1.0" />'
        '<title>特集 - Sellemy</title><meta name="description" content="暮らしが少しよくなるテーマを、Sellemyの特集としてまとめています。" />'
        f'<link rel="canonical" href="{BASE}/themes/" /><link rel="stylesheet" href="/css/style.css" />'
        '<script async src="https://www.googletagmanager.com/gtag/js?id=G-SZ5RQR5H7L"></script><script src="/js/ga4.js"></script>'
        '</head><body class="feature-index" data-category="themes"><header class="site-header"><div class="brand">'
        '<a href="/index.html"><img src="/img/sellemy-logo.png" alt="Sellemyロゴ" class="logo" /></a>'
        '<span class="tagline">選びやすくて、わたしにちょうどいい情報ガイド</span></div>'
        + nav_for_path('/themes/') + '</header><main>'
        + '<nav class="breadcrumb"><ul><li><a href="/index.html">Top</a></li><li><span>特集</span></li></ul></nav>'
        '<div class="section-title feature-index-title"><h1>特集</h1></div><div class="feature-index-heading"><p>暮らしが少しよくなるテーマを、特集としてまとめています。</p></div>'
        f'<div class="feature-card-list">{cards}</div></main><footer><p>&copy; 2026 Sellemy. All rights reserved.</p></footer></body></html>'
    )


def _ensure_top_link() -> None:
    """Keep the site-wide seven-link navigation consistent on regeneration."""
    text = TOP.read_text(encoding='utf-8')
    updated = ensure_theme_nav(text, page_path='/index.html')
    if updated != text:
        TOP.write_text(updated, encoding='utf-8')


def _ensure_sitemap_urls(urls: list[str]) -> None:
    text = SITEMAP.read_text(encoding='utf-8')
    marker = '</urlset>'
    if marker not in text:
        raise ValueError('sitemap.xml has no closing urlset tag')
    today = datetime.now().date().isoformat()
    blocks=[]
    for url in urls:
        if f'<loc>{url}</loc>' in text:
            continue
        blocks.append(
            '  <url>\n'
            f'    <loc>{url}</loc>\n'
            f'    <lastmod>{today}</lastmod>\n'
            '  </url>'
        )
    if not blocks:
        return
    insertion='\n'.join(blocks) + '\n'
    text=text.replace(marker, insertion + marker, 1)
    SITEMAP.write_text(text, encoding='utf-8')


def _ensure_css() -> None:
    css = ROOT / 'css' / 'style.css'
    text = css.read_text(encoding='utf-8')
    marker = '/* ========= Purpose Features ========= */'
    block = '''
.feature-index main,.feature-detail main{max-width:1080px;margin:0 auto;padding:2rem;line-height:1.8}
.feature-index-heading{text-align:center;margin:2.5rem auto 2rem;max-width:680px}.feature-index-heading h1{font-size:1.8rem;font-weight:600;color:#444;margin:0 0 .7rem}.feature-index-heading p{margin:0;color:#666}
.feature-card-list{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:1.6rem;margin:2rem 0 2.5rem}.feature-card{display:block;background:#fff;border:1px solid #eee;border-radius:12px;overflow:hidden;text-decoration:none;color:#333;box-shadow:0 2px 6px rgba(0,0,0,.04);transition:transform .2s ease,box-shadow .2s ease}.feature-card:hover{transform:translateY(-2px);box-shadow:0 8px 22px rgba(0,0,0,.08)}.feature-card-image{display:block;width:100%;aspect-ratio:16/9;object-fit:cover;background:#f7f4f2}.feature-card-copy{position:relative;padding:1.15rem 3rem 1.2rem 1.25rem}.feature-card-copy h2{font-size:1.2rem;margin:0 0 .45rem;line-height:1.45}.feature-card-copy p{font-size:.9rem;color:#666;margin:0;line-height:1.7}.feature-card-arrow{position:absolute;right:1.25rem;top:1.2rem;font-size:1.2rem;color:#9a7d74}
.feature-hero-image{display:block;width:100%;aspect-ratio:16/9;object-fit:cover;border-radius:12px;margin:1.25rem 0 1.5rem;background:#f7f4f2}.feature-purpose{font-weight:600;color:#555;margin:1rem 0 .6rem}.feature-detail .lead{margin-top:.4rem}.feature-article-list{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:1.25rem;margin:1.5rem 0 2.5rem}.feature-article-card{display:block;background:#fff;border:1px solid #eee;border-radius:8px;padding:1rem;text-decoration:none;color:#333}.feature-article-card:hover{box-shadow:0 0 8px rgba(0,0,0,.08)}.feature-article-card img{width:100%;height:180px;object-fit:contain;border-radius:6px}.feature-article-card h3{font-size:1.05rem;margin:.8rem 0 .5rem}.feature-article-link{font-size:.86rem;color:#8a6a61}.feature-article-card p{font-size:.9rem;color:#666}.related-features{margin:2rem 0 0;padding:1rem 1.2rem;border-top:1px solid #eee;background:#fafafa;border-radius:8px}.related-features h2{font-size:1rem!important;background:none!important;border:0!important;padding:0!important;margin:0 0 .5rem!important;color:#666!important}.related-features ul{margin:0;padding-left:1.2rem}.related-features a{color:#6d514c;text-decoration:underline}
@media screen and (max-width:950px){.feature-article-list{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media screen and (max-width:700px){.feature-article-list{grid-template-columns:minmax(0,1fr)}}
@media screen and (max-width:700px){.feature-index main,.feature-detail main{padding:1.25rem}.feature-card-list{grid-template-columns:1fr;gap:1.1rem}.feature-card-copy{padding:1rem 2.8rem 1.05rem 1rem}.feature-card-copy h2{font-size:1.08rem}.feature-card-copy p{font-size:.86rem}.feature-hero-image{border-radius:9px}.feature-index-heading{margin:1.7rem auto 1.3rem}}
'''
    if marker in text:
        return  # Other site-level CSS follows this block; never truncate it.
    text = text.rstrip() + '\n\n' + marker + '\n' + block.strip() + '\n'
    css.write_text(text, encoding='utf-8')


def apply_feature_slice(feature_id: str) -> dict[str, Any]:
    feature = _load_feature(feature_id)
    relations = _load_relations(feature_id)
    if not relations:
        raise ValueError(f'no reviewed relations: {feature_id}')
    feature['hero_image'] = feature.get('hero_image') or f'/img/themes/{feature["slug"]}.png'
    eyecatch_receipt = ensure_routed_feature_eyecatch(
        feature_slug=feature['slug'],
        title=feature['title'],
        summary=feature['purpose_statement'],
        cues=[str(feature.get('intro') or ''), str(feature.get('scope_include') or '')],
        artifact_root=ROOT,
    )
    backup_dir = Path.home() / 'Library/Application Support/Sellemy/purpose-feature-backups'
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime('%Y%m%dT%H%M%S')
    backup = backup_dir / f'sellemy-before-{feature_id}-{stamp}.db'
    shutil.copy2(DB, backup)
    before_hash = _sha256(DB)
    conn = sqlite3.connect(DB)
    try:
        relations_store.ensure_schema(conn)
        synced = relations_store.sync_articles(conn,root=ROOT)
        relations_store.reconcile_published_feature_seeds(conn,root=ROOT)
        relations_store.upsert_feature(conn, feature)
        relation_count = relations_store.upsert_relations(conn, feature, relations,root=ROOT)
        conn.commit()
        THEMES.mkdir(parents=True, exist_ok=True)
        (THEMES / f'{feature["slug"]}.html').write_text(render_feature_page(conn, feature_id) + '\n', encoding='utf-8')
        (THEMES / 'index.html').write_text(render_themes_index(conn) + '\n', encoding='utf-8')
        article_rows = {r['slug']: r for r in relations_store.load_articles(ROOT) if r.get('slug')}
        patched = []
        for rel in relations:
            row = article_rows[rel['slug']]
            path = _article_path(row)
            current = path.read_text(encoding='utf-8')
            features = relations_store.article_related_features(row['slug'],db_path=DB)
            updated = replace_related_features_block(current, features)
            if updated != current:
                path.write_text(updated, encoding='utf-8')
                patched.append(str(path.relative_to(ROOT)))
        _ensure_top_link()
        _ensure_sitemap_urls([f'{BASE}/themes/', f'{BASE}/themes/{feature["slug"]}.html'])
        _ensure_css()
        feature_row = conn.execute('SELECT feature_id,slug,title,lifecycle_status,navigation_visibility,seo_state FROM features WHERE feature_id=?', (feature_id,)).fetchone()
        relation_readback = conn.execute('SELECT COUNT(*),SUM(relation_type="core"),SUM(relation_type="supporting") FROM article_feature_relations WHERE feature_id=? AND active=1', (feature_id,)).fetchone()
    finally:
        conn.close()
    return {
        'feature_id': feature_id,
        'db_backup': str(backup),
        'db_before_sha256': before_hash,
        'db_after_sha256': _sha256(DB),
        'articles_synced': synced,
        'feature_readback': feature_row,
        'relation_readback': {'total': relation_readback[0], 'core': relation_readback[1], 'supporting': relation_readback[2]},
        'article_pages_patched': patched,
        'theme_page': f'themes/{feature["slug"]}.html',
        'theme_index': 'themes/index.html',
        'feature_eyecatch': {k: eyecatch_receipt.get(k) for k in ('generation_method','generation_route','model','image_sha256','width','height')},
        'production_push': False,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description='Apply one controlled Purpose Feature production-ready slice without pushing it.')
    parser.add_argument('--feature-id', required=True)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--artifact-root',type=Path)
    args = parser.parse_args()
    if args.artifact_root is not None:
        configure_artifact_root(args.artifact_root)
    elif args.apply and SOURCE_ROOT == Path('/Users/kickstart/sellemy-prod-growth-20261016'):
        raise ValueError('production source requires explicit separate feature artifact root')
    if not args.apply:
        feature = _load_feature(args.feature_id)
        relations = _load_relations(args.feature_id)
        print(json.dumps({'feature': feature, 'relation_count': len(relations), 'apply': False}, ensure_ascii=False, indent=2))
        return
    print(json.dumps(apply_feature_slice(args.feature_id), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
