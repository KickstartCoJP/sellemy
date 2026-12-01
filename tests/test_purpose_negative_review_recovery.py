"""Do not re-review unchanged feature/article pairs classified not_related."""
import json
from pathlib import Path
import pytest
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'pipeline'))
import purpose_regular_ops_tick as mod


def fixture(monkeypatch,tmp_path):
    monkeypatch.setattr(mod,'NEGATIVE',tmp_path/'negative.json')
    source=tmp_path/'articles.json'
    source.write_text(json.dumps({'articles':[{'slug':'alarm','status':'published','title':'Clock'}, {'slug':'pillow','status':'published','title':'Pillow'}]}))
    monkeypatch.setattr(mod,'ARTICLE_SOURCE',source)
    monkeypatch.setattr(mod,'BACKLOG',['PH-SLEEP'])
    monkeypatch.setattr(mod,'published_features',lambda:set())
    report={'per_feature':[{'feature_id':'PH-SLEEP','quantity_gate':'PASS'}], 'semantic_review_queue':[
        {'slug':'alarm','candidates':[{'feature_id':'PH-SLEEP','score':0.99}]},
        {'slug':'pillow','candidates':[{'feature_id':'PH-SLEEP','score':0.75}]},
    ]}
    return source,report


def test_reject_moves_to_next_and_survives_restart(monkeypatch,tmp_path):
    source,report=fixture(monkeypatch,tmp_path)
    assert mod.select_next(report)[1]['slug']=='alarm'
    reviewed={'results':[{'slug':'alarm','semantic_review':{'decisions':[{'feature_id':'PH-SLEEP','relation_type':'not_related','rationale':'No sleep intent'}]}}]}
    assert mod.record_not_related('PH-SLEEP',reviewed,mod.article_fingerprints())==['PH-SLEEP:alarm']
    assert mod.select_next(report)[1]['slug']=='pillow'
    assert json.loads(mod.NEGATIVE.read_text())['pairs']['PH-SLEEP:alarm']['reason']=='No sleep intent'
    # If underlying article changes, previous negative review is no longer valid.
    raw=json.loads(source.read_text());raw['articles'][0]['title']='Sleep-friendly alarm';source.write_text(json.dumps(raw))
    assert mod.select_next(report)[1]['slug']=='alarm'


def test_qa_failure_not_blacklisted(monkeypatch,tmp_path):
    source,report=fixture(monkeypatch,tmp_path)
    reviewed={'results':[{'slug':'alarm','state':'needs_revision','semantic_review':{'decisions':[{'feature_id':'PH-SLEEP','relation_type':'supporting'}]},'qa':{'pass':False}}]}
    assert mod.record_not_related('PH-SLEEP',reviewed,mod.article_fingerprints())==[]
    assert mod.select_next(report)[1]['slug']=='alarm'


def test_feature_scoped_and_candidate_scoped(monkeypatch,tmp_path):
    source,report=fixture(monkeypatch,tmp_path)
    reviewed={'results':[{'slug':'alarm','semantic_review':{'decisions':[{'feature_id':'PH-SLEEP','relation_type':'not_related'}]}}]}
    mod.record_not_related('PH-SLEEP',reviewed,mod.article_fingerprints())
    monkeypatch.setattr(mod,'BACKLOG',['PH-MAKEUP','PH-SLEEP'])
    report['per_feature'].insert(0,{'feature_id':'PH-MAKEUP','quantity_gate':'PASS'})
    report['semantic_review_queue'][0]['candidates'].append({'feature_id':'PH-MAKEUP','score':0.8})
    fid,candidate=mod.select_next(report)
    assert fid=='PH-MAKEUP' and candidate['slug']=='alarm'
    assert len(candidate['candidates'])==1 and candidate['candidates'][0]['feature_id']=='PH-MAKEUP'


def test_invalid_negative_state_fails_closed(monkeypatch,tmp_path):
    fixture(monkeypatch,tmp_path)
    mod.NEGATIVE.write_text('{"schema":"wrong","pairs":{}}')
    with pytest.raises(ValueError):mod.rejected_pairs()


def test_qa_revision_is_deferred_without_becoming_negative(monkeypatch,tmp_path):
    source,report=fixture(monkeypatch,tmp_path)
    monkeypatch.setattr(mod,'PENDING',tmp_path/'pending.json')
    reviewed={'results':[{'slug':'alarm','state':'needs_revision','semantic_review':{'decisions':[{'feature_id':'PH-SLEEP','relation_type':'supporting'}]},'qa':{'pass':False,'feedback':'Need overlap evidence'}}]}
    assert mod.record_pending_revision('PH-SLEEP',reviewed,mod.article_fingerprints())==['PH-SLEEP:alarm']
    assert mod.rejected_pairs()=={}
    assert mod.select_next(report)[1]['slug']=='pillow'
    assert 'overlap evidence' in mod.pending_pairs()['PH-SLEEP:alarm']['feedback']
    raw=json.loads(source.read_text());raw['articles'][0]['summary']='new relevance evidence';source.write_text(json.dumps(raw))
    assert mod.select_next(report)[1]['slug']=='alarm'


def test_not_related_is_not_deferred_as_revision(monkeypatch,tmp_path):
    fixture(monkeypatch,tmp_path)
    monkeypatch.setattr(mod,'PENDING',tmp_path/'pending.json')
    reviewed={'results':[{'slug':'alarm','state':'needs_revision','semantic_review':{'decisions':[{'feature_id':'PH-SLEEP','relation_type':'not_related'}]},'qa':{'pass':False}}]}
    assert mod.record_pending_revision('PH-SLEEP',reviewed,mod.article_fingerprints())==[]
    assert mod.pending_pairs()=={}
