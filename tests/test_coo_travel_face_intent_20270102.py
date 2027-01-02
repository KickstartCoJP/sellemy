"""Observed January 2 fresh duplicates, with conditional exact aliases."""
import json
import pytest
import planning_runtime as p
from test_planning_theme_aliases_20261209 import topic, FEEDBACK

def t(slug,category,theme,query,discovery):
    x=topic(slug,theme)
    x.update(category=category,query=query,discovery_queries=discovery)
    return x

CASES=[
 (t('international-plug-adapters','gadget','海外用変換プラグ','海外旅行用の変換プラグを購入したい',['海外用変換プラグ','旅行用変換プラグ']),
  t('travel-plug-adapters','gadget','旅行用変換プラグ','旅行先で使う変換プラグを購入したい',['旅行用変換プラグ']),'旅行用変換プラグ'),
 (t('face-towels','dailygoods','フェイスタオル','日常使いするフェイスタオルを購入したい',['フェイスタオル','洗顔タオル']),
  t('facial-washing-towels','beauty','洗顔用タオル','洗顔後に使うタオルを選びたい',['洗顔用タオル']),'洗顔用タオル'),
]
@pytest.mark.parametrize('fresh,old,key',CASES)
def test_exact_fresh_published_collision(monkeypatch,tmp_path,fresh,old,key):
    path=tmp_path/'articles.json'
    path.write_text(json.dumps([old],ensure_ascii=False))
    monkeypatch.setattr(p,'ARTICLES',path)
    monkeypatch.setattr(p,'_active_topic_intents',lambda:[])
    assert p.planning_purchase_key(fresh,fresh['product_theme'])==key
    assert p.planning_purchase_key(old,old['product_theme'])==key
    rejects=[]
    assert p.rank_candidates([fresh],FEEDBACK,rejections=rejects)==[]
    assert rejects[0]['reasons']==['published_product_theme']

@pytest.mark.parametrize('fresh,old,key',CASES)
def test_exact_inflight_collision(monkeypatch,tmp_path,fresh,old,key):
    path=tmp_path/'articles.json';path.write_text('[]')
    monkeypatch.setattr(p,'ARTICLES',path)
    monkeypatch.setattr(p,'_active_topic_intents',lambda:[old])
    rejects=[]
    assert p.rank_candidates([fresh],FEEDBACK,rejections=rejects)==[]
    assert rejects[0]['reasons']==['existing_job_purchase_intent']

@pytest.mark.parametrize('fresh,old,key',CASES)
def test_different_query_or_discovery_stays_separate(fresh,old,key):
    for row in [{**fresh,'query':'専用の用途で使う製品を比較したい'},
                {**fresh,'discovery_queries':[fresh['product_theme']]},
                {**fresh,'discovery_queries':['別用途の専用品']}]:
        assert p.planning_purchase_key(row,row['product_theme'])!=key

@pytest.mark.parametrize('theme,query,key',[
    ('海外用変圧器','日本100V専用機器を使う','旅行用変換プラグ'),
    ('海外用変換プラグ','アース付きSE専用品だけを選ぶ','旅行用変換プラグ'),
    ('USB-C海外旅行充電器','USB電源だけ使う','旅行用変換プラグ'),
    ('使い捨てフェイスタオル','洗顔後に廃棄する','洗顔用タオル'),
    ('フェイスタオル','台所や洗面所に置く手拭きとして選ぶ','洗顔用タオル'),
    ('スポーツタオル','運動時の汗拭き','洗顔用タオル'),
])
def test_distinct_condition(theme,query,key):
    row=t('special-purpose-article','dailygoods',theme,query,[theme])
    assert p.planning_purchase_key(row,theme)!=key
