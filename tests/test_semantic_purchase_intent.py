import json
import pytest
import planning_runtime as p
import role_stage_exec as rs
import semantic_purchase_intent as s
import growth_recovery as gr
from test_planner_admission_refill_20261208 import setup,topic
from test_production_independent_acceptance_20261207 import isolated


def _inventory():
    articles=[{'slug':f'old-unrelated-{n}','category':'dailygoods','title':f'別商品{n}の比較','product_theme':f'別商品{n}'} for n in range(90)]
    articles.insert(0,{'slug':'legacy-acoustic-recorders','category':'gadget','title':'携帯型IC録音機の比較','product_theme':'ICレコーダー','summary':'会議音声を録音する携帯型のIC録音機を選びます'})
    active=[{'slug':'active-coffee-bean-grinders','category':'dailygoods','product_theme':'コーヒーミル','query':'コーヒー豆を挽く器具','discovery_queries':['コーヒーミル']}]
    return s.build_inventory(articles,active)


def _rows():
    a=topic('voice-capture-devices','ボイスレコーダー')
    a['query']='会議を記録する音声録音機を購入したい'
    b=topic('microphone-floor-stands','マイク用フロアスタンド')
    return [a,b]


def _fixture_call(*,confirmation='same',quote='IC録音機',invalid_ref=False):
    def call(prompt,schema):
        data=json.loads(prompt.split('\n',1)[1])
        if '同義語だけ' in prompt:
            return {'results':[{'id':x['id'],'aliases':['ICレコーダー','audio recorder'] if x['theme']=='ボイスレコーダー' else ['マイクスタンド','microphone stand'],'parent_classes':[]} for x in data]}, {'model':'fixture'}
        if '独立した再判定' in prompt:
            return {'results':[{'id':x['id'],'verdict':confirmation,'reason':'録音対象と携帯型音声録音の同一機能を再確認'} for x in data]}, {'model':'fixture'}
        out=[]
        for x in data:
            if x['theme']=='ボイスレコーダー':
                ref=next(n['ref'] for n in x['nearby'] if n['slug']=='legacy-acoustic-recorders')
                out.append({'id':x['id'],'verdict':'same','match_ref':999 if invalid_ref else ref,'quote':quote,'reason':'同じ会議音声を記録する携帯型録音機'})
            else:
                out.append({'id':x['id'],'verdict':'distinct','match_ref':0,'quote':'','reason':'保持用器具で録音機本体と異なる'})
        return {'results':out},{'model':'fixture'}
    return call


def test_all_catalog_retrieval_cross_category_and_no_literal_alias():
    inv=_inventory()
    a,b=_rows()
    assert len(inv)==92
    near=s.Retrieval(inv).rank(a,['ICレコーダー','audio recorder'])
    assert any(x['slug']=='legacy-acoustic-recorders' for x in near)
    passed,holds=s.screen([a,b],inv,call=_fixture_call())
    assert [r['slug'] for r in passed]==[b['slug']]
    r=holds[0]['purchase_intent_receipt']
    assert holds[0]['reasons']==['semantic_same_purchase_intent'] and r['incumbent_slug']=='legacy-acoustic-recorders'
    assert r['catalog_count']==92 and r['searched_count']==92 and r['confirmation']['verdict']=='same'
    s.validate_receipt(passed[0],inv)
    with pytest.raises(s.IntentScreenError,match='inventory changed'):
        s.validate_receipt(passed[0],inv[:-1])
    with pytest.raises(s.IntentScreenError,match='exact semantic'):
        s.validate_receipt({**passed[0],'query':'改変'},inv)


@pytest.mark.parametrize('kwargs',[{'confirmation':'distinct'},{'confirmation':'uncertain'},{'quote':'存在しない証拠'}])
def test_partial_or_unproven_comparison_is_uncertain_not_denial(kwargs):
    passed,holds=s.screen([_rows()[0]],_inventory(),call=_fixture_call(**kwargs))
    assert not passed and holds[0]['reasons']==['semantic_uncertain']


def test_invalid_reference_is_provider_error_not_quality_denial():
    with pytest.raises(s.IntentScreenError,match='reference'):
        s.screen([_rows()[0]],_inventory(),call=_fixture_call(invalid_ref=True))


def test_source_failure_not_duplicate():
    def fail(*args):raise s.IntentScreenError('semantic planning provider unavailable')
    with pytest.raises(s.IntentScreenError,match='unavailable'):
        s.screen([_rows()[0]],_inventory(),call=fail)


def test_context_contains_more_than_24_and_active(setup):
    p.ARTICLES.write_text(json.dumps([{'slug':f'old-theme-{n}','category':'dailygoods','product_theme':f'旧商品{n}'} for n in range(60)],ensure_ascii=False))
    data=p._context()
    assert '旧商品0' in data['existing_article_themes']
    assert '旧商品59' in data['existing_article_themes']
    assert '既存案件の商品' in data['existing_article_themes']


def test_actual_planning_entry_records_uncertainty_without_terminal_denial(setup,monkeypatch):
    a,b=_rows()
    calls=[]
    def gate(candidates):
        calls.append([r['slug'] for r in candidates])
        if len(calls)==1:
            return [],[{'slug':a['slug'],'product_theme':a['product_theme'],'reasons':['semantic_uncertain'],'purchase_intent_receipt':{'verdict':'uncertain'}}]
        return [b],[]
    monkeypatch.setattr(s,'screen',gate)
    source=iter([[a],[b]])
    monkeypatch.setattr(p,'discover_candidates',lambda **_:p.CandidateBatch(next(source),{}))
    out=rs._plan(provided=None,exclude=[],semantic_screen=True)
    assert out['candidate_slugs']==[b['slug']] and len(calls)==2
    records=[json.loads(line) for line in (gr.STATE_ROOT/'fresh-topic-attempts.jsonl').read_text().splitlines()]
    assert len([r for r in records if r.get('status')=='PLANNING_SEMANTIC_UNCERTAIN'])==1
    assert all(r.get('status')!='PLANNING_REJECTED' for r in records)
    assert {r['slug'] for r in gr.all_jobs()}=={'existing-job'}


def test_production_fresh_create_checks_receipt_before_checkpoint(setup,monkeypatch):
    monkeypatch.setattr('growth_role_business._git',lambda *a:'fixture')
    with pytest.raises(p.PlanningError,match='exact semantic'):
        rs._create_job(cache_only=False,candidates=[_rows()[0]],provider=None,admission=None,intent_screen_required=True)
    assert {r['slug'] for r in gr.all_jobs()}=={'existing-job'}


def test_old_unreviewed_requires_actual_published_overlap_and_replays(setup,monkeypatch):
    a=_rows()[0]
    products=[{'asin':f'B00000000{i}','amazon_title':f'録音機{i}'} for i in range(6)]
    evidence={'slug':a['slug'],'products':products}
    gr.create_job(topic=a,evidence=evidence,selection={},planning_provider={},viability_probes=[])
    st=gr.load_job(a['slug'])
    inv=_inventory()
    peer=next(x for x in inv if x['slug']=='legacy-acoustic-recorders')
    peer['catalog_status']='published'
    monkeypatch.setattr(s,'snapshot',lambda:inv)
    monkeypatch.setattr(s,'_shared_catalog_peers',lambda *_:[])
    orig=gr.load_job
    monkeypatch.setattr(gr,'load_job',lambda slug:{'current_stage':'PUBLISHED','published_commit':'fixed-peer'} if slug==peer['slug'] else orig(slug))
    # The existing public HTML is a separate source, not an old evidence file.
    monkeypatch.setattr(s,'_published_bytes',lambda p:b'<i data-asin="B000000000"></i><a href="/dp/B000000001">x</a>')
    reason=s.screen_unreviewed_ready(a['slug'],st,a,evidence,call=_fixture_call())
    assert reason=='confirmed_published_purchase_conflict:legacy-acoustic-recorders:semantic+shared_asins'
    proof=gr.read_artifact(a['slug'],'purchase-intent-resume-screen.json')
    assert proof['shared_asins']==['B000000000','B000000001'] and proof['incumbent_published_commit']=='fixed-peer'
    assert s.screen_unreviewed_ready(a['slug'],st,a,evidence,call=lambda *x:pytest.fail('must not repeat model'))==reason
    assert s.screen_unreviewed_ready(a['slug'],{**st,'review_id':'existing-review'},a,evidence)==None
    assert s.screen_unreviewed_ready(a['slug'],{**st,'published_commit':'existing-published'},a,evidence)==None
    assert s.screen_unreviewed_ready(a['slug'],st,{**a,'purchase_intent_receipt':{'verdict':'distinct'}},evidence)==None
    assert gr.load_job(a['slug'])['current_stage']=='WRITER_PENDING'


def test_old_unreviewed_without_shared_products_not_discarded(setup,monkeypatch):
    a=_rows()[0]
    products=[{'asin':f'B00000000{i}','amazon_title':f'録音機{i}'} for i in range(6)]
    evidence={'slug':a['slug'],'products':products}
    gr.create_job(topic=a,evidence=evidence,selection={},planning_provider={},viability_probes=[])
    st=gr.load_job(a['slug'])
    inv=_inventory()
    peer=next(x for x in inv if x['slug']=='legacy-acoustic-recorders')
    peer['catalog_status']='published'
    monkeypatch.setattr(s,'snapshot',lambda:inv)
    monkeypatch.setattr(s,'_shared_catalog_peers',lambda *_:[])
    orig=gr.load_job
    monkeypatch.setattr(gr,'load_job',lambda slug:{'current_stage':'PUBLISHED','published_commit':'fixed-peer'} if slug==peer['slug'] else orig(slug))
    monkeypatch.setattr(s,'_published_bytes',lambda p:b'<i data-asin="B000000000"></i>')
    assert s.screen_unreviewed_ready(a['slug'],st,a,evidence,call=_fixture_call()) is None
    proof=gr.read_artifact(a['slug'],'purchase-intent-resume-screen.json')
    assert proof['verdict']=='uncertain' and proof['shared_asins']==['B000000000']
    assert s.screen_unreviewed_ready(a['slug'],st,a,evidence,call=lambda *x:pytest.fail('must not repeat model')) is None


def test_parent_class_used_for_retrieval_not_rejection():
    inv=s.build_inventory([{'slug':f'unrelated-{i}','category':'beauty','product_theme':f'化粧品{i}'} for i in range(100)]+[
        {'slug':'daily-fragrances','category':'beauty','product_theme':'香水','title':'日常用香水の比較','summary':'香水の香りと濃度を確認'}],[])
    candidate=topic('eau-style','オードトワレ')
    candidate['query']='オードトワレを選ぶ'
    def call(prompt,schema):
        data=json.loads(prompt.split('\n',1)[1])
        if '同義語だけ' in prompt:
            return {'results':[{'id':1,'aliases':['EDT'],'parent_classes':['香水','fragrance']}]},{'model':'fixture'}
        peer=next(r for r in data[0]['nearby'] if r['slug']=='daily-fragrances')
        # Parent membership alone is not proof of same purchase intent.
        return {'results':[{'id':1,'verdict':'distinct','match_ref':0,'quote':'','reason':'上位分類だけでは濃度限定の同一購入目的を証明できない'}]},{'model':'fixture'}
    passed,disp=s.screen([candidate],inv,call=call)
    assert not disp and passed[0]['purchase_intent_receipt']['verdict']=='distinct'
    assert passed[0]['purchase_intent_receipt']['searched_count']==101


def test_production_inspect_uses_existing_discard_route_for_unreviewed_only(setup,monkeypatch):
    a=topic('old-duplicate-fixture','録音機')
    e={'slug':a['slug'],'products':[{'asin':f'B00000000{i}'} for i in range(6)]}
    gr.create_job(topic=a,evidence=e,selection={},planning_provider={},viability_probes=[])
    gr.write_artifact(a['slug'],'product-search-progress.json',{'complete':True})
    monkeypatch.setattr(p,'confirmed_published_purchase_conflict',lambda _:None)
    monkeypatch.setattr(s,'screen_unreviewed_ready',lambda *args:'confirmed_published_purchase_conflict:legacy-peer:semantic+shared_asins')
    result=rs._inspect(a['slug'],cache_only=False,semantic_screen=True)
    assert result['action']=='duplicate_discarded'
    state=gr.load_job(a['slug'])
    assert state['current_stage']=='DISCARDED' and not state.get('review_id') and not state.get('published_commit')


def test_priority_peer_not_lost_and_fresh_overlap_rechecked(setup,monkeypatch):
    a=_rows()[0]
    a['purchase_intent_receipt']={'verdict':'distinct'}
    products=[{'asin':f'B00000000{i}','amazon_title':f'録音機{i}'} for i in range(6)]
    evidence={'slug':a['slug'],'products':products}
    gr.create_job(topic=a,evidence=evidence,selection={},planning_provider={},viability_probes=[])
    st=gr.load_job(a['slug'])
    inv=_inventory()
    peer=next(x for x in inv if x['slug']=='legacy-acoustic-recorders')
    peer['catalog_status']='published'
    monkeypatch.setattr(s,'snapshot',lambda:inv)
    monkeypatch.setattr(s,'_shared_catalog_peers',lambda *_:[peer['slug']])
    orig=gr.load_job
    monkeypatch.setattr(gr,'load_job',lambda slug:{'current_stage':'PUBLISHED','published_commit':'fixed-peer'} if slug==peer['slug'] else orig(slug))
    monkeypatch.setattr(s,'_published_bytes',lambda p:b'<i data-asin="B000000000"></i><a href="/dp/B000000001">x</a>')
    assert s.screen_unreviewed_ready(a['slug'],st,a,evidence,call=_fixture_call())=='confirmed_published_purchase_conflict:legacy-acoustic-recorders:semantic+shared_asins'


def test_external_provider_not_permitted(monkeypatch):
    monkeypatch.setenv('SELLEMY_LOCAL_LLM_ENDPOINT','https://example.com/api/chat')
    with pytest.raises(s.IntentScreenError,match='local provider'):
        s._call('test',{})


@pytest.mark.parametrize("candidate_theme,prior_theme,product_names,expect_hold",[
    ("布製収納ポーチ","収納ポーチ",["布製収納ポーチ A","布製収納ポーチ B","透明ケース C","金属箱 D","収納袋 E","箱 F"],True),
    ("布製収納ポーチ","収納ポーチ",["布製収納ポーチ A","透明ケース B","透明ケース C","金属箱 D","収納袋 E","箱 F"],False),
    ("電動掃除用ブラシ","掃除用ブラシ",["手動掃除ブラシ A","手動掃除ブラシ B","手動ブラシ C","手動ブラシ D","手動ブラシ E","手動ブラシ F"],False),
    ("洗濯機","洗濯機用排水ホース",["洗濯機排水ホース A","洗濯機排水ホース B","洗濯機排水ホース C","洗濯機排水ホース D","洗濯機排水ホース E","洗濯機排水ホース F"],False),
    ("オーディオ用光伝送機","オーディオ機器",["光伝送機 A","光伝送機 B","アナログ機器 C","機器 D","機器 E","機器 F"],False),
    ("卓上電気加熱容器","調理器具",["卓上電気加熱容器 A","卓上電気加熱容器 B","鍋 C","鍋 D","容器 E","容器 F"],True),
])
def test_concrete_scope_evidence_only_withholds_initial_distinct(monkeypatch,candidate_theme,prior_theme,product_names,expect_hold):
    a=topic('fixture-shape',candidate_theme)
    a['query']=candidate_theme+'を購入したい'
    peer={'slug':'fixture-legacy','source':'catalog','catalog_status':'published','category':'dailygoods',
          'theme':prior_theme,'title':prior_theme+'の比較','summary':'商品例','query':'','axes':[],'discovery':[]}
    html=('<html>'+''.join(f'<h3>{name}</h3><p>商品説明</p>' for name in product_names)+'</html>').encode()
    monkeypatch.setattr(s,'_published_bytes',lambda r: html)
    monkeypatch.setattr(s.Retrieval,'published_evidence_peers',lambda *args:[peer])
    calls=[]
    def call(prompt,schema):
        calls.append(prompt.split('\n',1)[0])
        if '同義語だけ' in prompt:
            return {'results':[{'id':1,'aliases':[candidate_theme],'parent_classes':[]}]},{'model':'fixture'}
        assert '独立企画QA' in prompt
        return {'results':[{'id':1,'verdict':'distinct','match_ref':0,'quote':'','reason':'initial distinct'}]},{'model':'fixture'}
    passed,held=s.screen([a],[peer],call=call)
    if expect_hold:
        assert not passed and held[0]['reasons']==['semantic_uncertain']
        receipt=held[0]['purchase_intent_receipt']
        assert receipt['incumbent_slug']==peer['slug'] and receipt['scope_guard']['artifact_sha256']
        assert len(receipt['scope_guard']['matches'])>=2
        assert receipt['quote'] in product_names
    else:
        assert len(passed)==1 and not held
    assert len(calls)==2


def test_scope_guard_does_not_reclassify_old_selected_products(monkeypatch):
    subject={'id':1,'selected_products':[{'asin':'B000000001'}],'nearby':[]}
    class NoLookup:
        def published_evidence_peers(self,*a):pytest.fail('old selected product route changed')
    assert s._scope_guard([subject],{1:('distinct',{},None)},NoLookup())=={}

def test_scope_evidence_changed_during_readback_is_not_a_decision(monkeypatch):
    subject={'theme':'布製収納ポーチ'}
    peer={'slug':'fixture-legacy','source':'catalog','catalog_status':'published','category':'dailygoods','theme':'収納ポーチ','title':'収納ポーチの比較'}
    raw=('<html>'+''.join(f'<h3>布製収納ポーチ {i}</h3><p>商品説明</p>' for i in range(6))+'</html>').encode()
    reads=iter([raw,raw+b'changed'])
    monkeypatch.setattr(s,'_published_bytes',lambda r:next(reads))
    rt=s.Retrieval([peer])
    with pytest.raises(s.IntentSnapshotChanged,match='scope incumbent changed'):
        s._concrete_scope_risk(subject,peer,rt)
