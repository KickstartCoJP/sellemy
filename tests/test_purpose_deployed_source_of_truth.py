"""Purpose scheduled discovery must respect current deployed feature decisions."""
from pathlib import Path
import json
import sqlite3
import sys
import pytest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'pipeline'))
import purpose_regular_ops_tick as regular
import purpose_relation_discovery as discovery


def test_published_feature_set_reads_deployed_database(monkeypatch, tmp_path):
    db=tmp_path/'live.sqlite3'
    with sqlite3.connect(db) as conn:
        conn.execute('CREATE TABLE features(feature_id TEXT PRIMARY KEY,lifecycle_status TEXT)')
        conn.executemany('INSERT INTO features VALUES(?,?)', [('PH-OUTING','published'),('PH-SLEEP','draft')])
    monkeypatch.setattr(discovery,'DB',db)
    assert regular.published_features()=={'PH-OUTING'}
    report={'per_feature':[{'feature_id':'PH-OUTING','quantity_gate':'PASS'}, {'feature_id':'PH-SLEEP','quantity_gate':'PASS'}], 'semantic_review_queue':[
        {'slug':'old','candidates':[{'feature_id':'PH-OUTING','score':1}]},
        {'slug':'new','candidates':[{'feature_id':'PH-SLEEP','score':0.9}]},
    ]}
    monkeypatch.setattr(regular,'BACKLOG',['PH-OUTING','PH-SLEEP'])
    assert regular.select_next(report)==('PH-SLEEP',report['semantic_review_queue'][1])


def test_deployed_relations_supersede_stale_unpublished_seed(monkeypatch,tmp_path):
    db=tmp_path/'live.sqlite3'
    with sqlite3.connect(db) as conn:
        conn.executescript('''CREATE TABLE features(feature_id TEXT,title TEXT); CREATE TABLE articles(article_id TEXT,slug TEXT,title TEXT); CREATE TABLE article_feature_relations(feature_id TEXT,article_id TEXT,relation_type TEXT,confidence REAL,rationale TEXT,display_order INTEGER,active INTEGER);''')
        conn.execute('INSERT INTO features VALUES(?,?)',('PH-OUTING','Outings'))
        conn.execute('INSERT INTO articles VALUES(?,?,?)',('cart','cart','Cart'))
        conn.execute('INSERT INTO article_feature_relations VALUES(?,?,?,?,?,?,?)',('PH-OUTING','cart','core',0.97,'approved',1,1))
    monkeypatch.setattr(discovery,'DB',db)
    rows=discovery.load_reviewed_relations([{'feature_id':'PH-OUTING','slug':'obsolete','feature_title':'Old'}, {'feature_id':'PH-SLEEP','slug':'sleep','feature_title':'Sleep'}])
    assert [r['slug'] for r in rows if r['feature_id']=='PH-OUTING']==['cart']
    assert [r['slug'] for r in rows if r['feature_id']=='PH-SLEEP']==['sleep']
    assert next(r for r in rows if r['feature_id']=='PH-OUTING')['_source']=='reviewed_db'


def test_missing_live_db_fails_closed(monkeypatch,tmp_path):
    monkeypatch.setattr(discovery,'DB',tmp_path/'missing.sqlite3')
    with pytest.raises(FileNotFoundError):
        discovery.load_reviewed_relations([])
