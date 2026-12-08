"""Regression for the two actual food-freezer-bag job identities, without touching live jobs."""
import json
from unittest.mock import patch
import pytest
import growth_recovery as gr
import planning_runtime as pr
import role_stage_exec as rs
from test_production_independent_acceptance_20261207 import isolated

OLD='household-freezer-storage-bags'
NEW='freezer-storage-bags-for-food'
FEEDBACK={'topic_metrics':[],'product_metrics':[]}

def topic(slug,theme):
    return {'slug':slug,'category':'dailygoods','query':theme,'product_theme':theme,
            'intent_key':slug,'reader_persona':{'reader':'家庭の購入者','knowledge_level':'一般的な知識','purchase_goal':theme+'を選ぶ','editorial_depth':'日常語で説明する'},
            'signals':{k:.8 for k in ('search_demand','purchase_intent','product_viability','seasonality','profitability','evidence_availability')},
            'discovery_queries':[theme],'candidate_first':True,'comparison_axes':[dict(pr.POPULAR_AXIS)]}

@pytest.fixture
def pair(isolated,monkeypatch):
    tmp,repo=isolated
    articles=tmp/'articles.json'
    articles.write_text('[]')
    monkeypatch.setattr(pr,'ARTICLES',articles)
    monkeypatch.setattr(pr,'load_feedback',lambda:FEEDBACK)
    monkeypatch.setattr('analytics_feedback.load_feedback',lambda:FEEDBACK)
    old=topic(OLD,'食品用の冷凍保存袋')
    new=topic(NEW,'食品用冷凍保存袋')
    gr.create_job(topic=old,evidence={'slug':OLD,'products':[]},selection={},planning_provider={},viability_probes=[])
    gr.set_stage(OLD,'PLANNING_HOLD')
    gr.create_job(topic=new,evidence={'slug':NEW,'products':[]},selection={},planning_provider={},viability_probes=[])
    gr.discard(NEW,'fixture recorded discard')
    return old,new,articles

def test_real_pair_excluded_without_restarting_either_job(pair):
    old,new,_=pair
    snapshots={s:gr.state_path(s).read_bytes() for s in (OLD,NEW)}
    assert pr._same_purchase_intent(new,old)
    assert pr.rank_candidates([new],FEEDBACK)==[]
    with pytest.raises(gr.NoFreshTheme):
        rs._plan(provided=[new],exclude=[])
    with patch('growth_role_business._git',return_value='fixture'):
        with pytest.raises(ValueError,match='already has a durable job'):
            rs._create_job(cache_only=False,candidates=[new],provider=None,admission=None)
    assert gr.load_job(OLD)['current_stage']=='PLANNING_HOLD'
    assert gr.load_job(NEW)['status']=='DISCARDED'
    assert {s:gr.state_path(s).read_bytes() for s in (OLD,NEW)}==snapshots

@pytest.mark.parametrize('slug,theme',[('clothes-storage-bags','衣類用の圧縮保存袋'),('breast-milk-storage-bags','母乳用の冷凍保存袋'),('food-refrigerator-bags','食品用の冷蔵保存袋'),('food-freezer-containers','食品用の冷凍保存容器')])
def test_distinct_use_not_excluded(pair,slug,theme):
    old,new,_=pair
    candidate=topic(slug,theme)
    assert not pr._same_purchase_intent(candidate,old)
    assert [r['slug'] for r in pr.rank_candidates([candidate],FEEDBACK)]==[slug]
    assert rs._plan(provided=[candidate],exclude=[])['candidate_slugs']==[slug]

def test_published_alias_and_candidate_batch_remain_deduplicated(pair):
    old,new,articles=pair
    articles.write_text(json.dumps([{'slug':'published-freezer-bags','category':'dailygoods','product_theme':new['product_theme']}],ensure_ascii=False))
    with patch.object(pr,'_active_topic_intents',return_value=[]):
        assert pr.rank_candidates([old],FEEDBACK)==[]
        articles.write_text('[]')
        assert len(pr.rank_candidates([old,new],FEEDBACK))==1
