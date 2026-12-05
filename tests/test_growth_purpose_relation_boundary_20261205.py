"""The common relation module is independent of Purpose generation and has no new state."""
from pathlib import Path
import ast
import json
import sqlite3
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'pipeline'))
import article_feature_relations as shared

def test_growth_import_does_not_load_purpose_generator():
    code="import sys,publish_payload as p,article_feature_relations as s; assert 'purpose_feature_runtime' not in sys.modules; assert p.article_related_features is s.article_related_features; assert p.reconcile_published_feature_seeds is s.reconcile_published_feature_seeds"
    subprocess.run([sys.executable,'-c',code],cwd=ROOT/'pipeline',check=True)
    tree=ast.parse((ROOT/'pipeline/purpose_feature_runtime.py').read_text())
    names={n.name for n in tree.body if isinstance(n,ast.FunctionDef)}
    assert {'apply_feature_slice','render_feature_page','render_themes_index'} <= names
    assert not names.intersection({'article_related_features','reconcile_published_feature_seeds','upsert_feature','upsert_relations','ensure_schema','sync_articles'})
    tree=ast.parse((ROOT/'pipeline/article_feature_relations.py').read_text())
    names={n.name for n in tree.body if isinstance(n,ast.FunctionDef)}
    assert {'article_related_features','reconcile_published_feature_seeds','upsert_feature','upsert_relations','ensure_schema','sync_articles'} <= names
    assert not names.intersection({'apply_feature_slice','render_feature_page','render_themes_index'})
    for node in ast.walk(tree):
        if isinstance(node,ast.Import):
            assert all(n.name.split('.')[0] in {'json','sqlite3'} for n in node.names)
        elif isinstance(node,ast.ImportFrom):
            assert node.module in {'__future__','datetime','pathlib','typing'}

def test_shared_store_uses_exact_caller_paths_and_existing_relation_rules(tmp_path):
    for label in ('growth','purpose'):
        root=tmp_path/label
        (root/'json').mkdir(parents=True)
        (root/'config').mkdir()
        (root/'themes').mkdir()
        (root/'data').mkdir()
        articles=[{'slug':f'{label}-{i}','title':str(i),'category':'gadget','status':'published'} for i in range(6)]
        (root/'json/articles.json').write_text(json.dumps(articles))
        feature={'feature_id':f'PH-{label}','slug':label,'title':label,'purpose_statement':'p','scope_include':'i','scope_exclude':'e','intro':'intro','lifecycle_status':'published','navigation_visibility':'listed','seo_state':'index','seo_title':'t','meta_description':'d'}
        relations=[{'feature_id':feature['feature_id'],'slug':a['slug'],'relation_type':'core' if i<4 else 'supporting'} for i,a in enumerate(articles)]
        (root/'config/purpose_features_seed.json').write_text(json.dumps({'features':[feature]}))
        (root/'config/purpose_relation_seed.json').write_text(json.dumps({'relations':relations}))
        db=root/'data/sellemy.db'
        with sqlite3.connect(db) as conn:
            shared.ensure_schema(conn)
            assert shared.sync_articles(conn,root=root)==6
            # No released page, no feature inserted.
            assert shared.reconcile_published_feature_seeds(conn,root=root)==[]
            (root/'themes'/f'{label}.html').write_text('released')
            assert shared.reconcile_published_feature_seeds(conn,root=root)==[feature['feature_id']]
            assert shared.reconcile_published_feature_seeds(conn,root=root)==[]
            assert conn.execute('select count(*) from article_feature_relations').fetchone()==(6,)
            assert conn.execute('pragma integrity_check').fetchone()==('ok',)
        assert shared.article_related_features(f'{label}-0',db_path=db)==[{'feature_id':feature['feature_id'],'slug':label,'title':label,'relation_type':'core','url':f'/themes/{label}.html'}]
        other='purpose' if label=='growth' else 'growth'
        assert shared.article_related_features(f'{other}-0',db_path=db)==[]
    assert shared.article_related_features('missing',db_path=tmp_path/'nonexistent.db')==[]
    assert not (tmp_path/'nonexistent.db').exists()
