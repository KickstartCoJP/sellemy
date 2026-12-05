"""Shared article-feature relation persistence and read projections.

Growth and Purpose use the same existing database and writers. This module
does not render pages, generate images, launch either runtime, or own Jobs.
Callers explicitly select their current artifact root for every operation.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def load_articles(root: Path) -> list[dict[str, Any]]:
    raw = json.loads((root/'json/articles.json').read_text(encoding='utf-8'))
    return raw if isinstance(raw, list) else raw.get('articles', [])


def _article_id(row: dict[str, Any]) -> str:
    return str(row.get('article_id') or row.get('id') or row['slug'])


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.execute('PRAGMA foreign_keys=ON')
    conn.executescript('''
    CREATE TABLE IF NOT EXISTS articles (
      article_id TEXT PRIMARY KEY,
      slug TEXT NOT NULL UNIQUE,
      title TEXT NOT NULL,
      category TEXT NOT NULL,
      summary TEXT NOT NULL DEFAULT '',
      status TEXT NOT NULL,
      published_at TEXT,
      updated_at TEXT,
      semantic_metadata_json TEXT NOT NULL DEFAULT '{}',
      metadata_updated_at TEXT
    );
    CREATE TABLE IF NOT EXISTS features (
      feature_id TEXT PRIMARY KEY,
      slug TEXT NOT NULL UNIQUE,
      title TEXT NOT NULL,
      purpose_statement TEXT NOT NULL,
      scope_include TEXT NOT NULL,
      scope_exclude TEXT NOT NULL,
      intro TEXT NOT NULL,
      lifecycle_status TEXT NOT NULL CHECK(lifecycle_status IN ('draft','published','archived')),
      navigation_visibility TEXT NOT NULL CHECK(navigation_visibility IN ('promoted','listed','hidden')),
      seo_state TEXT NOT NULL CHECK(seo_state IN ('index','noindex')),
      seo_title TEXT NOT NULL,
      meta_description TEXT NOT NULL,
      hero_image TEXT NOT NULL DEFAULT '',
      editorial_priority INTEGER NOT NULL DEFAULT 0,
      created_at TEXT NOT NULL,
      updated_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS article_feature_relations (
      article_id TEXT NOT NULL,
      feature_id TEXT NOT NULL,
      relation_type TEXT NOT NULL CHECK(relation_type IN ('core','supporting')),
      relevance_score REAL,
      confidence REAL,
      display_order INTEGER NOT NULL DEFAULT 0,
      rationale TEXT NOT NULL DEFAULT '',
      source TEXT NOT NULL CHECK(source IN ('manual','runtime')),
      first_linked_at TEXT NOT NULL,
      last_revalidated_at TEXT NOT NULL,
      review_candidate INTEGER NOT NULL DEFAULT 0,
      review_reason TEXT NOT NULL DEFAULT '',
      active INTEGER NOT NULL DEFAULT 1,
      PRIMARY KEY(article_id, feature_id),
      FOREIGN KEY(article_id) REFERENCES articles(article_id),
      FOREIGN KEY(feature_id) REFERENCES features(feature_id)
    );
    CREATE INDEX IF NOT EXISTS idx_article_feature_relations_feature
      ON article_feature_relations(feature_id, active, relation_type, display_order);
    CREATE INDEX IF NOT EXISTS idx_article_feature_relations_article
      ON article_feature_relations(article_id, active, display_order);
    ''')


def sync_articles(conn: sqlite3.Connection, *, root: Path) -> int:
    rows = [r for r in load_articles(root) if r.get('slug')]
    for row in rows:
        semantic = {
            k: row.get(k)
            for k in ('purpose', 'problem', 'use_case', 'season', 'target', 'environment', 'product_type', 'keywords')
            if row.get(k) not in (None, '', [])
        }
        conn.execute('''
        INSERT INTO articles(article_id,slug,title,category,summary,status,published_at,updated_at,semantic_metadata_json,metadata_updated_at)
        VALUES(?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(article_id) DO UPDATE SET
          slug=excluded.slug,title=excluded.title,category=excluded.category,summary=excluded.summary,status=excluded.status,
          published_at=excluded.published_at,updated_at=excluded.updated_at,semantic_metadata_json=excluded.semantic_metadata_json,
          metadata_updated_at=excluded.metadata_updated_at
        ''', (
            _article_id(row), row['slug'], row.get('title') or row['slug'], row.get('category') or '', row.get('summary') or '',
            row.get('status') or '', row.get('published_at'), row.get('updated_at'), json.dumps(semantic, ensure_ascii=False), _now(),
        ))
    return len(rows)


def upsert_feature(conn: sqlite3.Connection, feature: dict[str, Any]) -> None:
    now = _now()
    existing = conn.execute('SELECT created_at FROM features WHERE feature_id=?', (feature['feature_id'],)).fetchone()
    created = existing[0] if existing else now
    conn.execute('''
    INSERT INTO features(feature_id,slug,title,purpose_statement,scope_include,scope_exclude,intro,lifecycle_status,navigation_visibility,seo_state,seo_title,meta_description,hero_image,editorial_priority,created_at,updated_at)
    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
    ON CONFLICT(feature_id) DO UPDATE SET
      slug=excluded.slug,title=excluded.title,purpose_statement=excluded.purpose_statement,scope_include=excluded.scope_include,
      scope_exclude=excluded.scope_exclude,intro=excluded.intro,lifecycle_status=excluded.lifecycle_status,
      navigation_visibility=excluded.navigation_visibility,seo_state=excluded.seo_state,seo_title=excluded.seo_title,
      meta_description=excluded.meta_description,hero_image=excluded.hero_image,editorial_priority=excluded.editorial_priority,
      updated_at=excluded.updated_at
    ''', (
        feature['feature_id'], feature['slug'], feature['title'], feature['purpose_statement'], feature['scope_include'],
        feature['scope_exclude'], feature['intro'], feature['lifecycle_status'], feature['navigation_visibility'], feature['seo_state'],
        feature['seo_title'], feature['meta_description'], feature.get('hero_image') or '', int(feature.get('editorial_priority') or 0), created, now,
    ))


def upsert_relations(conn: sqlite3.Connection, feature: dict[str, Any], relations: list[dict[str, Any]], *, root: Path) -> int:
    rows = {r['slug']: r for r in load_articles(root) if r.get('slug')}
    now = _now()
    count = 0
    for order, rel in enumerate(relations, 1):
        article = rows.get(rel['slug'])
        if not article or article.get('status') != 'published':
            raise ValueError(f'accepted relation article is not published: {rel["slug"]}')
        article_id = _article_id(article)
        existing = conn.execute(
            'SELECT first_linked_at FROM article_feature_relations WHERE article_id=? AND feature_id=?',
            (article_id, feature['feature_id'])
        ).fetchone()
        first = existing[0] if existing else now
        confidence = rel.get('confidence')
        if confidence is None:
            confidence = 0.90 if rel.get('relation_type') == 'core' else 0.82
        score = 1.0 if rel.get('relation_type') == 'core' else 0.8
        conn.execute('''
        INSERT INTO article_feature_relations(article_id,feature_id,relation_type,relevance_score,confidence,display_order,rationale,source,first_linked_at,last_revalidated_at,review_candidate,review_reason,active)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,1)
        ON CONFLICT(article_id,feature_id) DO UPDATE SET
          relation_type=excluded.relation_type,relevance_score=excluded.relevance_score,confidence=excluded.confidence,
          display_order=excluded.display_order,rationale=excluded.rationale,source=excluded.source,
          last_revalidated_at=excluded.last_revalidated_at,review_candidate=0,review_reason='',active=1
        ''', (
            article_id, feature['feature_id'], rel['relation_type'], score, float(confidence), order,
            rel.get('rationale') or 'Owner-accepted semantic review state', 'manual', first, now, 0, '',
        ))
        count += 1
    return count


def article_related_features(slug: str, *, db_path: Path) -> list[dict[str, str]]:
    if not db_path.exists():
        return []
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute('''
          SELECT f.feature_id,f.slug,f.title,r.relation_type
          FROM articles a
          JOIN article_feature_relations r ON r.article_id=a.article_id AND r.active=1
          JOIN features f ON f.feature_id=r.feature_id
          WHERE a.slug=? AND f.lifecycle_status='published' AND f.navigation_visibility!='hidden'
          ORDER BY CASE r.relation_type WHEN 'core' THEN 0 ELSE 1 END, f.editorial_priority DESC, f.feature_id
          LIMIT 3
        ''', (slug,)).fetchall()
        return [
            {'feature_id': row[0], 'slug': row[1], 'title': row[2], 'relation_type': row[3], 'url': f'/themes/{row[1]}.html'}
            for row in rows
        ]
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()


def reconcile_published_feature_seeds(conn: sqlite3.Connection, *, root: Path) -> list[str]:
    """Backfill only released feature identities missing from the shared DB.

    A CEO-approved feature release carries immutable seeds and static pages,
    never a competing binary DB snapshot. Article publication materializes its
    released feature data in the same normal DB publication unit.
    """
    features = json.loads((root/'config/purpose_features_seed.json').read_text(encoding='utf-8')).get('features', [])
    relations = json.loads((root/'config/purpose_relation_seed.json').read_text(encoding='utf-8')).get('relations', [])
    added=[]
    for feature in features:
        if feature.get('lifecycle_status') != 'published':
            continue
        fid=feature['feature_id'];slug=feature['slug']
        if not ((root/'themes') / f'{slug}.html').is_file():
            continue  # Never materialize a feature without its released page.
        if conn.execute('SELECT 1 FROM features WHERE feature_id=?',(fid,)).fetchone():
            continue
        accepted=[x for x in relations if x.get('feature_id')==fid]
        if len(accepted)<6 or sum(x.get('relation_type')=='core' for x in accepted)<4:
            raise ValueError('released feature seed fails minimum relation gate: '+fid)
        upsert_feature(conn,feature)
        if upsert_relations(conn,feature,accepted,root=root)!=len(accepted):
            raise ValueError('released feature relation readback mismatch: '+fid)
        added.append(fid)
    return added
