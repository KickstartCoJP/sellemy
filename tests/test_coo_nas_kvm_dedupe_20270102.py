"""Actual confirmed Jan 1-2 purchase decisions, plus strict negative cases."""
import json
from unittest.mock import patch
import planning_runtime as p
import growth_recovery as g
import role_stage_exec as rs
import growth_runtime as rt
from test_planning_theme_aliases_20261209 import topic,FEEDBACK

def home_nas():
    t=topic('home-network-storage-nas','NAS')
    t.update(category='gadget',query='自宅の写真や書類を保存するNASを探している',
             intent_key='家庭用NASの購入',discovery_queries=['NAS','ネットワークストレージ'])
    return t

def prior_nas():
    t=topic('home-network-attached-storage','家庭用NAS')
    t['category']='gadget'
    return t

def test_confirmed_nas_and_kvm_families(monkeypatch,tmp_path):
    path=tmp_path/'articles.json'
    kvm=topic('kvm-switches-for-computers','KVMスイッチ');kvm['category']='gadget'
    path.write_text(json.dumps([prior_nas(),kvm],ensure_ascii=False))
    monkeypatch.setattr(p,'ARTICLES',path)
    monkeypatch.setattr(p,'_active_topic_intents',lambda:[])
    rejected=[]
    pc=topic('pc-kvm-switches','PC用KVMスイッチ');pc['category']='gadget'
    assert p.rank_candidates([home_nas(),pc],FEEDBACK,rejections=rejected)==[]
    assert {r['slug'] for r in rejected}=={home_nas()['slug'],pc['slug']}
    assert all(r['reasons']==['published_product_theme'] for r in rejected)

def test_distinct_intents_are_not_collapsed():
    for t in (
        {**home_nas(),'query':'業務用ラックマウントNASを探している','intent_key':'法人用NAS'},
        {**home_nas(),'query':'NASを探している','intent_key':'NAS購入'},
        {**home_nas(),'product_theme':'NAS用HDD'},
        {**home_nas(),'product_theme':'KVM用切替ケーブル'},
    ):
        assert p.planning_purchase_key(t,t['product_theme']) not in {'家庭用nas','kvmスイッチ'}

def test_pre_resume_requires_live_published_exact_match(monkeypatch,tmp_path):
    path=tmp_path/'articles.json';path.write_text(json.dumps([prior_nas()],ensure_ascii=False))
    monkeypatch.setattr(p,'ARTICLES',path)
    with patch.object(g,'load_job',return_value={'current_stage':'PUBLISHED','published_commit':'verified'}):
        assert p.confirmed_published_purchase_conflict(home_nas())=={'slug':'home-network-attached-storage','purchase_key':'家庭用nas'}
    with patch.object(g,'load_job',return_value={'current_stage':'STATE_HOLD'}):
        assert p.confirmed_published_purchase_conflict(home_nas()) is None

def test_pre_resume_stops_exact_unreviewed_duplicate(monkeypatch):
    s=home_nas()['slug'];state={'source':'runtime','status':'ACTIVE','current_stage':'WRITER_PENDING'}
    with patch.object(g,'load_job',return_value=state),patch.object(g,'read_artifact',return_value=home_nas()),          patch.object(p,'confirmed_published_purchase_conflict',return_value={'slug':'home-network-attached-storage','purchase_key':'家庭用nas'}),          patch.object(g,'discard') as discard:
        r=rs._inspect(s,cache_only=False)
        assert r['action']=='duplicate_discarded'
        discard.assert_called_once_with(s,r['reason'])

def test_coordinator_never_counts_duplicate_as_publication():
    result={}
    with patch.object(rt,'load_job',return_value={}),patch.object(rt,'execute_role',return_value={'action':'duplicate_discarded','reason':'confirmed'}):
        assert rt._execute_job('duplicate-topic',result,lane='production') is None
    assert result['status']=='confirmed_duplicate_discarded_before_product'
    assert result['published'] is False

def test_already_approved_is_preserved():
    state={'source':'runtime','status':'ACTIVE','current_stage':'EYECATCH_PENDING','review_id':'existing'}
    with patch.object(g,'load_job',return_value=state),patch.object(p,'confirmed_published_purchase_conflict') as conflict,patch.object(g,'discard') as discard:
        assert rs._inspect(home_nas()['slug'],cache_only=False)['action']=='designer'
        conflict.assert_not_called();discard.assert_not_called()

def test_prior_exact_discard_is_read_back_without_mutation():
    reason='confirmed_published_purchase_conflict:home-network-attached-storage:家庭用nas'
    with patch.object(g,'load_job',return_value={'current_stage':'DISCARDED','discard_reason':reason}),patch.object(g,'discard') as discard:
        assert rs._inspect(home_nas()['slug'],cache_only=False)=={'slug':home_nas()['slug'],'action':'duplicate_discarded','reason':reason}
        discard.assert_not_called()
