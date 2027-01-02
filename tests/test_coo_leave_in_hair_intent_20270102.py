"""Regression of the exact generic leave-in treatment proposal denied Jan 2."""
import json
import pytest
import planning_runtime as p
from test_planning_theme_aliases_20261209 import topic, FEEDBACK

KEY = '洗い流さないトリートメント'
def row(slug,theme,query,discovery):
    x = topic(slug,theme)
    x.update(category='beauty',query=query,discovery_queries=discovery)
    return x

FRESH = row('leave-in-hair-treatments','洗い流さないヘアトリートメント',
            '洗い流さないトリートメントを購入する前に、自分に合う製品を知りたい',
            ['洗い流さないトリートメント','アウトバストリートメント'])
OLD = row('leave-in-hair-treatments-6-picks',KEY,
          '洗い流さないトリートメント 夜 朝 使い分け',
          ['髪 アウトバス トリートメント ミルク オイル','洗い流さない ヘアケア トリートメント'])

@pytest.mark.parametrize('published',[True,False])
def test_exact_generic_proposal_excluded_at_shared_gate(tmp_path,monkeypatch,published):
    path = tmp_path/'articles.json'
    path.write_text(json.dumps([OLD] if published else [],ensure_ascii=False))
    monkeypatch.setattr(p,'ARTICLES',path)
    monkeypatch.setattr(p,'_active_topic_intents',lambda: [] if published else [OLD])
    assert p.planning_purchase_key(FRESH,FRESH['product_theme']) == KEY
    assert p.planning_purchase_key(OLD,OLD['product_theme']) == KEY
    rejects = []
    assert p.rank_candidates([FRESH],FEEDBACK,rejections=rejects) == []
    assert rejects[0]['reasons'] == (['published_product_theme'] if published else ['existing_job_purchase_intent'])

@pytest.mark.parametrize('different',[
    dict(query='熱保護に特化した洗い流さないヘアトリートメントを選ぶ'),
    dict(discovery_queries=['洗い流さないヘアトリートメント']),
    dict(discovery_queries=['洗い流さないトリートメント','アウトバストリートメント','カラー専用']),
    dict(product_theme='洗い流すトリートメント'),
    dict(product_theme='ヘアオイル'),
    dict(product_theme='洗い流さないヘアミルク'),
    dict(product_theme='洗い流さない熱保護ヘアトリートメント'),
])
def test_distinct_specialized_or_ambiguous_proposals_not_collapsed(different):
    candidate = {**FRESH,**different}
    assert p.planning_purchase_key(candidate,candidate['product_theme']) != KEY
