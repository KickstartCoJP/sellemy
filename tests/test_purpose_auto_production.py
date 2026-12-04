"""BU-002 Purpose autonomous pipeline contract: staging only, immutable CEO gate."""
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


def test_ceo_review_cannot_be_bypassed(monkeypatch,tmp_path):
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
    monkeypatch.setattr(auto,'_stage',advance('stage','staged'))
    monkeypatch.setattr(auto,'_qa_staged',advance('qa','qa_passed'))
    monkeypatch.setattr(auto,'_submit',advance('submit','submitted'))
    result=auto.tick()
    assert result['step']=='submitted'
    assert steps==['relations','editorial','stage','qa','submit']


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
    monkeypatch.setattr(production,'tick',lambda:{'feature_id':'PH-SLEEP','step':'submitted'})
    result=regular.run('TASK-BU002-PURPOSE-PRODUCTION-IMPLEMENT-20261007-001')
    assert result['status']=='submitted'
    assert result['publish_tick']['status']=='unified_ceo_github_promotion_only'
    assert result['job']['feature_id']=='PH-SLEEP'


def test_production_tick_uses_exclusive_lock(monkeypatch,tmp_path):
    setup(tmp_path,monkeypatch)
    sequence=[]
    monkeypatch.setattr(auto.fcntl,'flock',lambda fileno,operation:sequence.append(operation))
    monkeypatch.setattr(auto,'_tick_locked',lambda:{'status':'tested'})
    assert auto.tick()=={'status':'tested'}
    assert sequence==[auto.fcntl.LOCK_EX,auto.fcntl.LOCK_UN]


def test_authenticated_release_readback_is_required_for_completion(monkeypatch,tmp_path):
    import hashlib,types,urllib.request
    setup(tmp_path,monkeypatch)
    html=b'<h1>Example</h1>'
    state={'feature_id':'PH-TEST','step':'submitted','editorial':{'slug':'example','title':'Example'},
           'pr_number':1,'review_id':'unified:review','commit_sha':'a'*40,'page_sha256':hashlib.sha256(html).hexdigest()}
    auto._save('PH-TEST',state)
    monkeypatch.setattr(auto,'published_features',lambda:{'PH-TEST'})
    record={'decision':None,'reviewer_role':None,'reviewer_identity':None,'archived':False}
    item={'scope':'BU-002','producer_kind':'staging-release','pr_number':1,'commit_sha':'a'*40}
    monkeypatch.setitem(sys.modules,'ai_management_os.local.store',types.SimpleNamespace(DEFAULT_DB_PATH=tmp_path/'db'))
    monkeypatch.setitem(sys.modules,'ai_management_os.local.unified_ceo_review',types.SimpleNamespace(status=lambda *a:record,read_one=lambda *a:item))
    monkeypatch.setattr(auto,'_call',lambda *a,**kw:json.dumps({'state':'MERGED','headRefOid':'a'*40,'mergeCommit':{'oid':'b'*40}}))
    class Response:
        status=200
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def read(self):return html
    monkeypatch.setattr(urllib.request,'urlopen',lambda *a,**kw:Response())
    with pytest.raises(ValueError,match='approval absent'):auto.verify_published('PH-TEST',state)
    record.update(decision='承認',reviewer_role='ceo',reviewer_identity='test')
    result=auto.verify_published('PH-TEST',state)
    assert result['step']=='published_and_verified' and result['published_commit']=='b'*40
    assert result['live_url']=='https://www.sellemy.jp/themes/example.html'


def test_another_feature_cannot_stage_against_unapproved_binary_db(monkeypatch,tmp_path):
    setup(tmp_path,monkeypatch)
    auto._save('PH-MAKEUP',{'feature_id':'PH-MAKEUP','step':'submitted','pr_number':306})
    monkeypatch.setattr(auto,'_articles',lambda: (_ for _ in ()).throw(AssertionError('must wait before other production')))
    result=auto.tick()
    assert result['status']=='awaiting_prior_ceo_feature_release'
    assert result['pending_reviews']==[{'feature_id':'PH-MAKEUP','pr_number':306}]

def test_postpublish_sampling_one_per_ten_only_after_verified(monkeypatch,tmp_path):
    import hashlib,types,urllib.request
    setup(tmp_path,monkeypatch)
    monkeypatch.setattr(auto,'PROD',ROOT)
    calls=[]
    monkeypatch.setitem(sys.modules,'ai_management_os.local.ceo_review_producer',
        types.SimpleNamespace(publish=lambda ident,**meta:(calls.append((ident,meta)) or {'review_id':'unified:'+ident})))
    class Response:
        status=200
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def read(self):return b'exact published HTML'
    monkeypatch.setattr(urllib.request,'urlopen',lambda *a,**kw:Response())
    auto._save('PH-WAIT',{'feature_id':'PH-WAIT','step':'submitted'})
    for i in range(1,22):
        slug=f'feature-{i}'
        auto._save(f'PH-{i}',{'feature_id':f'PH-{i}','step':'published_and_verified','published_commit':f'{i:040x}',
                    'published_verified_at':f'2026-12-01T00:{i:02d}:00Z','editorial':{'slug':slug,'title':slug},
                    'live_url':f'https://www.sellemy.jp/themes/{slug}.html','page_sha256':hashlib.sha256(b'exact published HTML').hexdigest()})
        auto._dispatch_samples()
        assert len(calls)==i//10
        assert all(m['links'][0]['url'].startswith('https://www.sellemy.jp/themes/') for _,m in calls)
    auto._dispatch_samples()
    assert len(calls)==2

def test_no_automatic_publish_route():
    source=(ROOT/'pipeline/purpose_auto_production.py').read_text()
    assert 'ceo-staging-approval' not in source
    assert "'merge_method=squash'" not in source
    assert 'def _release(' not in source
    assert 'def _submit(' in source

def test_archived_closed_submission_is_rebuilt_never_approved(monkeypatch,tmp_path):
    import types
    setup(tmp_path,monkeypatch)
    state={'feature_id':'PH-TEST','step':'submitted','pr_number':306,
           'review_id':'unified:archived','commit_sha':'a'*40,'editorial':{'slug':'example'}}
    record={'archived':True,'decision':None}
    item={'scope':'BU-002','producer_kind':'staging-release','pr_number':306,'commit_sha':'a'*40}
    monkeypatch.setitem(sys.modules,'ai_management_os.local.store',types.SimpleNamespace(DEFAULT_DB_PATH=tmp_path/'db'))
    monkeypatch.setitem(sys.modules,'ai_management_os.local.unified_ceo_review',types.SimpleNamespace(status=lambda *a:record,read_one=lambda *a:item))
    monkeypatch.setattr(auto,'_call',lambda *a,**kw:json.dumps({'state':'CLOSED','headRefOid':'a'*40}))
    assert auto._closed_unapproved_submission(state)
    record['decision']='否認'
    assert not auto._closed_unapproved_submission(state)
    record['decision']=None;record['archived']=False
    assert not auto._closed_unapproved_submission(state)
    record['archived']=True
    monkeypatch.setattr(auto,'_call',lambda *a,**kw:json.dumps({'state':'MERGED','headRefOid':'a'*40}))
    assert not auto._closed_unapproved_submission(state)
    auto._save('PH-TEST',state)
    (auto.STATES/'PH-TEST-qa.json').write_text('{}')
    restored=auto._fresh_stage('PH-TEST',state)
    assert restored['step']=='editorial_ready' and 'review_id' not in restored
    assert restored['superseded_releases'][0]['review_id']=='unified:archived'
    assert not (auto.STATES/'PH-TEST-qa.json').exists()
    assert list(auto.STATES.glob('PH-TEST-*-qa.json'))

def test_shared_source_separate_state_paths(monkeypatch,tmp_path):
    import os,subprocess,plistlib
    launcher=plistlib.loads((ROOT/'ops/com.kickstart.sellemy-purpose-discovery.plist').read_bytes())
    growth=plistlib.loads((ROOT/'ops/com.kickstart.sellemy-growth.plist').read_bytes())
    assert launcher['WorkingDirectory']==growth['WorkingDirectory']
    assert launcher['ProgramArguments'][1]==launcher['WorkingDirectory']+'/pipeline/purpose_regular_ops_tick.py'
    assert launcher['EnvironmentVariables']['SELLEMY_PURPOSE_STATE_ROOT']!=launcher['WorkingDirectory']
    assert launcher['EnvironmentVariables']['SELLEMY_PURPOSE_STATE_ROOT']==launcher['EnvironmentVariables']['SELLEMY_CODEX_STATE_ROOT']
    env={**os.environ,'PYTHONPATH':str(ROOT/'pipeline'),'SELLEMY_PURPOSE_STATE_ROOT':str(tmp_path),'SELLEMY_CODEX_STATE_ROOT':str(tmp_path)}
    out=subprocess.check_output([sys.executable,'-c',
        'import json,purpose_auto_production as a,purpose_regular_ops_tick as r,codex_provider as c; print(json.dumps([str(a.ROOT),str(a.STATES),str(r.LOCK),str(c._codex_runtime_dir(a.ROOT)),str(a.SEED)]))'],
        env=env,cwd=ROOT,text=True)
    code,states,lock,model,seed=json.loads(out)
    assert Path(code)==ROOT and Path(seed).is_relative_to(ROOT)
    assert all(Path(path).is_relative_to(tmp_path) for path in (states,lock,model))
