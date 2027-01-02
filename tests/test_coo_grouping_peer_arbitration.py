import grouping_recovery_peer_arbitration as a

def pair():
    def candidate(s,peer,n):
        marker={'status':'not_admitted','intent':{'verdict':'uncertain','incumbent_slug':peer}}
        return {'state':{'slug':s,'source':'runtime','status':'ACTIVE','current_stage':'PRODUCT_HOLD'},'topic':{'product_theme':'網戸ブラシ','category':'dailygoods'},
                'restoration':{'schema':'grouping-full-restoration/v1'},'progress':{'prior':s},'hold':{'original':s},'blocked_marker':marker,
                'selected':[{'asin':str(i)} for i in range(n)],'retained_count':n,'mode':'full'}
    x,y=candidate('a','b',5),candidate('b','a',4)
    return [x,y],[{'slug':s,'source':'active','theme':'網戸ブラシ'} for s in ('a','b')]

def test_one_representative_only():
    jobs,inv=pair()
    rows=a.reciprocal_pairs(jobs,inv)
    assert len(rows)==1 and rows[0]['state']['slug']=='a'
    assert rows[0]['arbitration']['peer_slug']=='b'
    assert rows[0]['arbitration']['shared_verified_asins']==['0','1','2','3']

def test_no_outside_or_unconfirmed_candidate():
    jobs,inv=pair()
    inv[1]['source']='catalog'
    assert a.reciprocal_pairs(jobs,inv)==[]
    inv[1]['source']='active'
    jobs[1]['topic']['product_theme']='別購入目的'
    assert a.reciprocal_pairs(jobs,inv)==[]
    jobs[1]['topic']['product_theme']='網戸ブラシ'
    jobs[1]['blocked_marker']['intent']['incumbent_slug']='third'
    assert a.reciprocal_pairs(jobs,inv)==[]

def test_same_name_not_enough():
    jobs,inv=pair()
    jobs[1]['selected']=[{'asin':'100'},{'asin':'0'}]
    assert a.reciprocal_pairs(jobs,inv)==[]

def test_reviewed_and_ready_peers_are_never_coalesced():
    jobs,inv=pair()
    jobs[1]['state']['review_id']='unified:protected'
    assert a.reciprocal_pairs(jobs,inv)==[]
    jobs[1]['state'].pop('review_id')
    jobs[1]['state']['current_stage']='WRITER_PENDING'
    assert a.reciprocal_pairs(jobs,inv)==[]

import json
import pytest
from test_coo_full_grouping_restoration import setup, make
import grouping_full_restoration as f
import grouping_snapshot_recovery as r
import growth_recovery as g
import semantic_purchase_intent as sem

@pytest.fixture
def mutual_fixture(setup,monkeypatch):
    make('winner',5);make('peer',4)
    assert f.restore_all()['restored']==2
    topics=[g.read_artifact(slug,'topic.json') for slug in ('winner','peer')]
    published={'slug':'published-example','category':topics[0]['category'],'product_theme':'別の商品','title':'別の商品比較','status':'published'}
    inventory=sem.build_inventory([published],topics)
    monkeypatch.setattr(sem,'snapshot',lambda:inventory)
    monkeypatch.setattr(r,'provider_wait_roles',lambda _:set())
    real=sem.screen
    def initial(candidates,inv,**kw):
        slug=candidates[0]['slug']
        assert not kw
        return [],[{'purchase_intent_receipt':{'verdict':'uncertain','incumbent_slug':{'winner':'peer','peer':'winner'}[slug]}}]
    monkeypatch.setattr(sem,'screen',initial)
    assert r.recover_one()['status']=='not_admitted'
    assert r.recover_one()['status']=='not_admitted'
    return real,inventory

def fixture_call(proof,*,same=False):
    def call(prompt,schema):
        data=json.loads(prompt.split('\n',1)[1])
        if '同義語だけ' in prompt:
            return {'results':[{'id':x['id'],'aliases':['テスト商品'],'parent_classes':[]} for x in data]},{'model':'fixture'}
        if '独立した再判定' in prompt:
            return {'results':[{'id':x['id'],'verdict':'same','reason':'実物同一'} for x in data]},{'model':'fixture'}
        near=data[0]['nearby']
        assert proof['peer_slug'] not in [n['slug'] for n in near]
        assert 'published-example' in [n['slug'] for n in near]
        published=next(n for n in near if n['slug']=='published-example')
        verdict='same' if same else 'distinct'
        return {'results':[{'id':1,'verdict':verdict,'match_ref':published['ref'] if same else 0,'quote':published['theme'] if same else '', 'reason':'fixture full inventory evidence'}]},{'model':'fixture'}
    return call

def test_real_recovery_entry_admits_only_one_and_preserves_peer(mutual_fixture,monkeypatch):
    real,inv=mutual_fixture
    prior=g.load_job('peer')
    saved=g.read_artifact('peer','product-search-progress.json')
    def wrapped(cs,inventory,**kw):
        proof=kw['arbitration']
        assert proof['peer_slug']=='peer'
        return real(cs,inventory,call=fixture_call(proof),**kw)
    monkeypatch.setattr(sem,'screen',wrapped)
    assert r.recover_one()=={'status':'admitted','slug':'winner','verified':5}
    assert g.load_job('winner')['current_stage']=='WRITER_PENDING'
    assert g.load_job('peer')==prior and g.read_artifact('peer','product-search-progress.json')==saved
    receipt=g.read_artifact('winner','topic.json')['purchase_intent_receipt']
    assert receipt['verdict']=='distinct' and receipt['catalog_count']==receipt['searched_count']==len(inv)
    assert receipt['coalesced_active_peer']['peer_slug']=='peer'
    assert r.recover_one()['status']=='ready_work_priority'

def test_published_blocker_still_preserved(mutual_fixture,monkeypatch):
    real,inv=mutual_fixture
    before=[g.load_job(s) for s in ('winner','peer')]
    monkeypatch.setattr(sem,'screen',lambda cs,inventory,**kw:real(cs,inventory,call=fixture_call(kw['arbitration'],same=True),**kw))
    assert r.recover_one()['status']=='not_admitted'
    assert [g.load_job(s) for s in ('winner','peer')]==before
    assert r.recover_one()['status']=='no_candidate'
    marker=g.read_artifact('winner','product-search-progress.json')[f.ADMISSION]
    assert marker['intent']['incumbent_slug']=='peer'
    assert marker['arbitration_attempt']['result']['incumbent_slug']=='published-example'

def test_stale_peer_aborts_before_any_admission(mutual_fixture,monkeypatch):
    real,inv=mutual_fixture
    before=g.load_job('winner')
    def wrapped(cs,inventory,**kw):
        out=real(cs,inventory,call=fixture_call(kw['arbitration']),**kw)
        p=g.read_artifact('peer','topic.json')
        g.write_artifact('peer','topic.json',{**p,'query':'changed'})
        return out
    monkeypatch.setattr(sem,'screen',wrapped)
    assert r.recover_one()['status']=='stale'
    assert g.load_job('winner')==before

def test_semantic_arbitration_rejects_catalog_peer(mutual_fixture):
    real,inv=mutual_fixture
    c=g.read_artifact('winner','topic.json')
    peer=next(x for x in inv if x['source']=='catalog')
    with pytest.raises(sem.IntentScreenError,match='invalid exact'):
        real([c],inv,arbitration={'peer_slug':peer['slug']})
