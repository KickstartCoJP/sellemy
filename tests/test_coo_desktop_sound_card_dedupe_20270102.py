"""Exact confirmed desktop internal-card duplicate, retain unrelated intents."""
import json
from unittest.mock import patch
import pytest
import planning_runtime as p
import growth_recovery as g
import role_stage_exec as rs
from test_planning_theme_aliases_20261209 import topic, FEEDBACK

KEY='デスクトップpc用内蔵サウンドカード'
def t(slug,theme,query='',intent=''):
    x=topic(slug,theme)
    x.update(category='gadget',query=query,intent_key=intent)
    return x
def incumbent():
    return t('desktop-pc-sound-cards','デスクトップPC用サウンドカード')
def internal():
    return t('internal-pc-sound-cards','デスクトップPC用内蔵サウンドカード','デスクトップPC用の内蔵サウンドカードを選びたい','internal-pc-sound-card-purchase')
def generic():
    return t('pc-sound-cards','PC用サウンドカード','デスクトップPCに増設するサウンドカードを探したい','デスクトップPC用サウンドカードの購入')
@pytest.mark.parametrize('case',[incumbent(),internal(),generic()])
def test_confirmed_keys(case):
    assert p.planning_purchase_key(case,case['product_theme'])==KEY
@pytest.mark.parametrize('case',[
    t('usb-external-sound-cards','USB外付けサウンドカード'),
    t('usb-card','PC用サウンドカード','デスクトップPCにUSB接続で増設'),
    t('desktop-external','デスクトップPC用サウンドカード','外付けUSBタイプ'),
    t('laptop-card','PC用サウンドカード','ノートPC用内蔵サウンドカード'),
    t('generic-card','PC用サウンドカード','PC用サウンドカードを探す'),
    t('desktop-ambiguous','PC用サウンドカード','デスクトップPCで使う'),
    t('audio-interfaces','USBオーディオインターフェース'),
])
def test_not_collapsing_distinct_or_ambiguous(case):
    assert p.planning_purchase_key(case,case['product_theme'])!=KEY
def test_fresh_and_resume(monkeypatch,tmp_path):
    path=tmp_path/'articles.json';path.write_text(json.dumps([incumbent()],ensure_ascii=False))
    monkeypatch.setattr(p,'ARTICLES',path);monkeypatch.setattr(p,'_active_topic_intents',lambda:[])
    reject=[]
    assert p.rank_candidates([internal(),generic()],FEEDBACK,rejections=reject)==[]
    assert {r['slug'] for r in reject}=={'internal-pc-sound-cards','pc-sound-cards'}
    assert all(r['reasons']==['published_product_theme'] for r in reject)
    state={'current_stage':'PUBLISHED','published_commit':'verified'}
    with patch.object(g,'load_job',return_value=state):
        assert p.confirmed_published_purchase_conflict(internal())=={'slug':'desktop-pc-sound-cards','purchase_key':KEY}
    with patch.object(g,'load_job',return_value={'current_stage':'STATE_HOLD'}):
        assert p.confirmed_published_purchase_conflict(internal()) is None
def test_old_unreviewed_qa_failed_discards_before_writer(monkeypatch,tmp_path):
    path=tmp_path/'articles.json';path.write_text(json.dumps([incumbent()],ensure_ascii=False));monkeypatch.setattr(p,'ARTICLES',path)
    state={'source':'runtime','status':'ACTIVE','current_stage':'QA_FAILED'}
    def job(slug):
        return {'current_stage':'PUBLISHED','published_commit':'verified'} if slug=='desktop-pc-sound-cards' else state
    with patch.object(g,'load_job',side_effect=job),patch.object(g,'read_artifact',return_value=internal()),patch.object(g,'discard') as discard:
        result=rs._inspect('internal-pc-sound-cards',cache_only=False)
        assert result['action']=='duplicate_discarded';discard.assert_called_once()
    state['review_id']='previous'
    with patch.object(g,'load_job',return_value=state),patch.object(p,'confirmed_published_purchase_conflict') as conflict,patch.object(g,'discard') as discard:
        try: rs._inspect('internal-pc-sound-cards',cache_only=False)
        except Exception: pass
        conflict.assert_not_called();discard.assert_not_called()
