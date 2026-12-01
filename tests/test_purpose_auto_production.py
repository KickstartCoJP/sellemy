"""BU-002 Purpose autonomous QA, content release and postpublication sampling."""
import json
import sys
from pathlib import Path
from unittest.mock import patch
import pytest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'pipeline'))
import purpose_auto_production as auto


def sample_articles():
    return {f'a{i}':{'slug':f'a{i}','title':f'Useful item {i}', 'summary':f'Use case {i}',
                    'status':'published','category':'dailygoods'} for i in range(1,11)}


def sample_seed(fid='PH-TEST'):
    return [{'feature_id':fid,'feature_title':'毎日の生活を整える','slug':f'a{i}',
             'article_id':f'a{i}','relation_type':'core' if i<7 else 'supporting',
             'article_title':f'Useful item {i}', 'confidence':0.92,'rationale':'reviewed'}
            for i in range(1,11)]


def setup(tmp_path,monkeypatch):
    monkeypatch.setattr(auto,'STATES',tmp_path/'states')
    monkeypatch.setattr(auto,'published_features',lambda:set())
    monkeypatch.setattr(auto,'HIGH_RISK',set())
    monkeypatch.setattr(auto,'rejected_pairs',lambda:{})
    monkeypatch.setattr(auto,'pending_pairs',lambda:{})
    monkeypatch.setattr(auto,'article_fingerprints',lambda:{k:'current' for k in sample_articles()})


def test_readiness_selection_not_fixed_backlog(monkeypatch,tmp_path):
    setup(tmp_path,monkeypatch)
    rows=sample_seed('PH-SLOW')[:6]+sample_seed('PH-RICH')
    fid,chosen=auto.choose_feature(sample_articles(),rows)
    assert fid=='PH-RICH' and len(chosen)==10


def test_existing_published_and_high_risk_never_selected(monkeypatch,tmp_path):
    setup(tmp_path,monkeypatch)
    monkeypatch.setattr(auto,'published_features',lambda:{'PH-PUBLISHED'})
    monkeypatch.setattr(auto,'HIGH_RISK',{'PH-RISK'})
    assert auto.choose_feature(sample_articles(),sample_seed('PH-PUBLISHED')+sample_seed('PH-RISK'))==(None,[])


def test_relation_review_is_batch_checkpointed(monkeypatch,tmp_path):
    setup(tmp_path,monkeypatch)
    calls=[]
    def reviewer(fid,title,items,catalog):
        calls.append(tuple(row['slug'] for row in items))
        return {'decisions':[{'slug':row['slug'],'relation_type':'core' if int(row['slug'][1:])<7 else 'supporting',
                              'confidence':0.9,'rationale':'actual intent','search_intent':'specific use'} for row in items]}, {'surface':'semantic'}
    monkeypatch.setattr(auto,'review_feature_relation_batch',reviewer)
    monkeypatch.setattr(auto,'_feature_catalog',lambda:[])
    monkeypatch.setattr(auto,'independent_qa',lambda evidence:({'pass':True,**{k:True for k in ('search_intent_pass','relation_quality_pass','overlap_cannibalization_pass','seo_gate_pass')}},{'surface':'qa'}))
    monkeypatch.setattr(auto,'ARTICLE_SOURCE',tmp_path/'source.json')
    auto.ARTICLE_SOURCE.write_text('{}')
    result=auto._review_relations('PH-TEST',sample_seed(),{'feature_id':'PH-TEST','step':'selected','reason':'old failure','qa':{'pass':False}},sample_articles())
    assert 'reason' not in result and 'qa' not in result
    assert result['step']=='relations_reviewed' and len(result['accepted_relations'])==10
    assert [len(c) for c in calls]==[8,2]
    second=auto._review_relations('PH-TEST',sample_seed(),result,sample_articles())
    assert second['step']=='relations_reviewed' and [len(c) for c in calls]==[8,2]


def test_relation_quality_fail_closed(monkeypatch,tmp_path):
    setup(tmp_path,monkeypatch)
    monkeypatch.setattr(auto,'review_feature_relation_batch',lambda fid,title,items,catalog:({'decisions':[{'slug':row['slug'],'relation_type':'not_related','confidence':.8,'rationale':'unrelated'} for row in items]},{'surface':'semantic'}))
    monkeypatch.setattr(auto,'_feature_catalog',lambda:[])
    monkeypatch.setattr(auto,'ARTICLE_SOURCE',tmp_path/'source.json');auto.ARTICLE_SOURCE.write_text('{}')
    result=auto._review_relations('PH-TEST',sample_seed(),{'feature_id':'PH-TEST','step':'selected'},sample_articles())
    assert result['step']=='needs_revision' and result['accepted_count']==0


def test_editorial_must_cover_exact_articles(monkeypatch,tmp_path):
    setup(tmp_path,monkeypatch)
    monkeypatch.setattr(auto,'_feature_catalog',lambda:[])
    monkeypatch.setattr(auto,'generate_feature_editorial',lambda *args:({'title':'生活が便利になる特集','slug':'convenient-life',
        'purpose_statement':'生活の手間が減って便利になる','scope_include':'普段の家事で使う商品','scope_exclude':'家事と関係の薄い商品',
        'intro':'毎日の暮らしを整える商品を掲載します','seo_title':'便利な生活用品の特集 - Sellemy',
        'meta_description':'生活の手間を少し減らすための便利な生活用品特集です',
        'ui_sections':[{'heading':'日常を整える','article_ids':['a1']},{'heading':'もっと便利になる','article_ids':['a2']}]},{'surface':'semantic'}))
    state={'accepted_relations':sample_seed(),'title':'便利な生活'}
    with pytest.raises(ValueError,match='cover every'):
        auto._editorial('PH-TEST',state,sample_articles())


def test_unpublished_feature_cannot_be_marked_published(monkeypatch,tmp_path):
    setup(tmp_path,monkeypatch)
    f=tmp_path/'work'; (f/'themes').mkdir(parents=True)
    (f/'themes'/'example.html').write_text('valid')
    state={'worktree':str(f),'editorial':{'slug':'example','title':'Example'},
           'page_sha256':auto._hash(f/'themes'/'example.html'),'step':'qa_passed'}
    # No deployment or CEO decision function is ever called by this stage.
    assert auto.verify_published('PH-TEST',state) is state


def test_failed_qa_never_submits(monkeypatch,tmp_path):
    setup(tmp_path,monkeypatch)
    root=tmp_path/'work'; (root/'themes').mkdir(parents=True);(root/'img/themes').mkdir(parents=True)
    (root/'themes'/'demo.html').write_text('<h1>Demo</h1>')
    (root/'sitemap.xml').write_text('')
    (root/'themes/index.html').write_text('')
    (root/'img/themes/demo.png').write_bytes(b'x'*20000)
    state={'worktree':str(root),'editorial':{'slug':'demo','title':'Demo'},
           'accepted_relations':sample_seed()}
    with pytest.raises(ValueError,match='deterministic'):
        auto._qa_staged('PH-TEST',state)


def test_single_tick_runs_all_non_ceo_stages(monkeypatch,tmp_path):
    setup(tmp_path,monkeypatch)
    monkeypatch.setattr(auto,'_articles',sample_articles)
    monkeypatch.setattr(auto,'choose_feature',lambda articles:('PH-TEST',sample_seed()))
    steps=[]
    def advance(name,next_stage):
        def go(fid,*args):
            steps.append(name)
            state=next((x for x in args if isinstance(x,dict) and x.get('step')),None)
            return {**state,'feature_id':fid,'step':next_stage}
        return go
    monkeypatch.setattr(auto,'_review_relations',advance('relations','relations_reviewed'))
    monkeypatch.setattr(auto,'_editorial',advance('editorial','editorial_ready'))
    monkeypatch.setattr(auto,'_publish_tick',advance('publish','published_and_verified'))
    result=auto.tick()
    assert result['step']=='published_and_verified'
    assert steps==['relations','editorial','publish']


def test_no_ready_feature_does_not_publish(monkeypatch,tmp_path):
    setup(tmp_path,monkeypatch)
    monkeypatch.setattr(auto,'_articles',lambda:sample_articles())
    monkeypatch.setattr(auto,'choose_feature',lambda articles:(None,[]))
    assert auto.tick()['status']=='no_ready_feature'


def test_submitted_review_does_not_block_other_features(monkeypatch,tmp_path):
    setup(tmp_path,monkeypatch)
    auto._save('PH-WAIT',{'feature_id':'PH-WAIT','step':'submitted','pr_number':123})
    fid,rows=auto.choose_feature(sample_articles(),sample_seed('PH-WAIT')+sample_seed('PH-NEXT')[:8])
    assert fid=='PH-NEXT' and len(rows)==8


def test_scheduler_runs_production_without_legacy_task_bridge(monkeypatch,tmp_path):
    import purpose_regular_ops_tick as regular
    import purpose_auto_production as production
    monkeypatch.setattr(regular,'LOCK',tmp_path/'lock')
    monkeypatch.setattr(regular,'STATE',tmp_path/'state.json')
    monkeypatch.setattr(regular,'DISCOVERY',tmp_path/'discovery.json')
    regular.DISCOVERY.write_text(json.dumps({'global':{'candidate_feature_count':3}}))
    monkeypatch.setattr(regular,'refresh_actuals',lambda:{'state':'updated'})
    monkeypatch.setattr(production,'tick',lambda:{'feature_id':'PH-SLEEP','step':'published_and_verified'})
    result=regular.run('TASK-BU002-PURPOSE-PRODUCTION-IMPLEMENT-20261007-001')
    assert result['status']=='published_and_verified'
    assert result['publish_tick']['status']=='automatic_qa_publication_postpublish_sample_1_in_10'
    assert result['job']['feature_id']=='PH-SLEEP'


def test_production_tick_uses_exclusive_lock(monkeypatch,tmp_path):
    setup(tmp_path,monkeypatch)
    sequence=[]
    monkeypatch.setattr(auto.fcntl,'flock',lambda fileno,operation:sequence.append(operation))
    monkeypatch.setattr(auto,'_tick_locked',lambda:{'status':'tested'})
    assert auto.tick()=={'status':'tested'}
    assert sequence==[auto.fcntl.LOCK_EX,auto.fcntl.LOCK_UN]


def test_authenticated_release_readback_is_required_for_completion(monkeypatch,tmp_path):
    setup(tmp_path,monkeypatch)
    state={'feature_id':'PH-MAKEUP','step':'submitted',
           'editorial':{'slug':'enjoy-makeup','title':'メイクを楽しむ'},'pr_number':306}
    import hashlib
    state['page_sha256']=hashlib.sha256('<h1>メイクを楽しむ</h1>'.encode()).hexdigest()
    auto._save('PH-MAKEUP',state)
    monkeypatch.setattr(auto,'published_features',lambda:{'PH-MAKEUP'})
    class Response:
        status=200
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def read(self):return b'<h1>'+('メイクを楽しむ'.encode())+b'</h1>'
    import urllib.request
    monkeypatch.setattr(urllib.request,'urlopen',lambda url,timeout:Response())
    result=auto.verify_published('PH-MAKEUP',state)
    assert result['step']=='published_and_verified'
    assert result['live_url']=='https://www.sellemy.jp/themes/enjoy-makeup.html'
    assert auto._load('PH-MAKEUP')['step']=='published_and_verified'


def test_legacy_submitted_feature_resumes_without_waiting_for_ceo(monkeypatch,tmp_path):
    setup(tmp_path,monkeypatch)
    auto._save('PH-MAKEUP',{'feature_id':'PH-MAKEUP','step':'submitted','pr_number':306})
    monkeypatch.setattr(auto,'_articles',lambda: (_ for _ in ()).throw(AssertionError('resume existing feature first')))
    monkeypatch.setattr(auto,'_publish_tick',lambda fid,state:{**state,'step':'release_pending','resumed':True})
    result=auto.tick()
    assert result['step']=='release_pending' and result['resumed'] is True


def test_postpublish_sampling_only_one_per_complete_ten(monkeypatch,tmp_path):
    import hashlib,types
    import urllib.request
    setup(tmp_path,monkeypatch)
    calls=[]
    monkeypatch.setitem(sys.modules,'ai_management_os.local.ceo_review_producer',
        types.SimpleNamespace(publish=lambda ident,**meta:(calls.append((ident,meta)) or {'review_id':'unified:'+ident})))
    class Response:
        status=200
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def read(self):return b'exact published HTML'
    monkeypatch.setattr(urllib.request,'urlopen',lambda url,timeout:Response())
    for i in range(1,22):
        slug=f'feature-{i}';fid=f'PH-{i}'
        auto._save(fid,{'feature_id':fid,'step':'published_and_verified','published_commit':f'{i:040x}',
                        'published_verified_at':f'2026-12-01T00:{i:02d}:00Z',
                        'editorial':{'slug':slug,'title':slug},'live_url':f'https://www.sellemy.jp/themes/{slug}.html',
                        'page_sha256':hashlib.sha256(b'exact published HTML').hexdigest()})
        auto._dispatch_samples()
        assert len(calls)==i//10
        assert all(meta['producer_kind']=='sellemy-purpose-postpublish' and meta['links'][0]['url'].startswith('https://www.sellemy.jp/themes/') for _,meta in calls)
    auto._dispatch_samples()
    assert len(calls)==2
    assert 'prepublish' not in str(calls)


def test_unverified_page_never_sampled(monkeypatch,tmp_path):
    setup(tmp_path,monkeypatch)
    for i in range(20):
        auto._save(f'PH-{i}',{'feature_id':f'PH-{i}','step':'release_pending','published_commit':f'{i:040x}'})
    auto._dispatch_samples()


def test_publication_receipt_requires_independent_QA(monkeypatch,tmp_path):
    setup(tmp_path,monkeypatch)
    path=tmp_path/'qa.json'
    path.write_text(json.dumps({'feature_id':'PH-TEST','passed':False}))
    with pytest.raises(ValueError,match='independent QA'):
        auto._prepare_release('PH-TEST',{'worktree':str(tmp_path),'rendered_qa':str(path),'editorial':{'slug':'test'}})


def test_automatic_release_never_accepts_development_contract(monkeypatch,tmp_path):
    import types
    gate=types.SimpleNamespace(changed_paths=lambda *args:{'pipeline/code.py'},
                              is_purpose_publication_only=lambda *args:False,
                              check=lambda *args,**kwargs:[])
    monkeypatch.setattr(auto,'_approved_helper',lambda *a:gate)
    with pytest.raises(ValueError,match='only one Purpose content'):
        auto._verify_content_unit(tmp_path,'base','head')
