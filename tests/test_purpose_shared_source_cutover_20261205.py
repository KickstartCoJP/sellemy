"""One approved code checkout, existing state, isolated feature artifact writes."""
from pathlib import Path
from unittest.mock import patch
import importlib, json, os, plistlib, subprocess, sys
import pytest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'pipeline'))
import purpose_auto_production as auto
import purpose_feature_runtime as feature
import article_feature_relations as relations_store
import purpose_ui
import eyecatch_router as router
import codex_provider as cp
import designer_codex_environment as designer

def test_exact_three_daily_launcher_and_old_state_root():
    cfg=plistlib.loads((ROOT/'ops/com.kickstart.sellemy-purpose-discovery.plist').read_bytes())
    prod=Path('/Users/kickstart/sellemy-prod-growth-20261016')
    old='/Users/kickstart/sellemy-purpose-runtime'
    assert cfg['WorkingDirectory']==str(prod)
    assert cfg['ProgramArguments']==[str(prod/'.venv/bin/python'),str(prod/'pipeline/purpose_regular_ops_tick.py'),'--task-id','TASK-BU002-PURPOSE-PRODUCTION-IMPLEMENT-20261007-001']
    assert cfg['StartCalendarInterval']==[{'Hour':5,'Minute':30},{'Hour':13,'Minute':30},{'Hour':21,'Minute':30}]
    assert cfg['RunAtLoad'] is True
    assert cfg['EnvironmentVariables']['SELLEMY_PURPOSE_STATE_ROOT']==old
    assert cfg['EnvironmentVariables']['SELLEMY_CODEX_STATE_ROOT']==old

def test_purpose_state_and_existing_role_home_not_recreated(monkeypatch,tmp_path):
    source=tmp_path/'source';source.mkdir()
    old=tmp_path/'existing';old.mkdir()
    monkeypatch.setenv('SELLEMY_PURPOSE_STATE_ROOT',str(old))
    monkeypatch.setenv('SELLEMY_CODEX_STATE_ROOT',str(old))
    import purpose_regular_ops_tick as tick
    # Import in an isolated process so global fixture paths never leak.
    code='import purpose_regular_ops_tick as t,purpose_auto_production as a;print(t.STATE);print(t.LOCK);print(t.NEGATIVE);print(t.PENDING);print(a.STATES)'
    run=subprocess.check_output([sys.executable,'-c',code],env={**os.environ,'PYTHONPATH':str(ROOT/'pipeline')},text=True)
    assert all(Path(x).is_relative_to(old/'data/purpose-regular-ops') for x in run.splitlines())
    desktop=tmp_path/'desktop';desktop.mkdir();(desktop/'auth.json').write_text('fixture')
    tid='00000000-0000-4000-8000-000000000007';role='bu-codex-sellemy-purpose-semantic'
    home=old/'.runtime/purpose-codex-homes'/role
    home.mkdir(parents=True)
    (home/'config.toml').write_text('[mcp_servers]\n');(home/'auth.json').symlink_to(desktop/'auth.json')
    (home/'sessions').mkdir();roll=home/'sessions'/f'rollout-{tid}.jsonl';roll.write_text('existing history')
    assert cp._purpose_codex_home(source,role,tid,account_home=desktop)==home
    assert roll.read_text()=='existing history'
    assert not (source/'.runtime').exists()
    assert cp._runtime_paths(source,role)[0].is_relative_to(old)
    # Designer uses one shared context controller, Purpose usage stays in its old log.
    token=cp._DESIGNER_ISOLATION_HOME.set(tmp_path/'isolated')
    try:
        assert cp._context_control_path(source)==source/'.runtime/sellemy-codex/context-controller.json'
        cp._append_usage(source,designer.DESIGNER,stage='eyecatch',model='fixture',session_id=tid,session_turn=2,usage={'input_tokens':1})
    finally:cp._DESIGNER_ISOLATION_HOME.reset(token)
    assert json.loads((old/'.runtime/sellemy-codex/usage.jsonl').read_text())['session_id']==tid
    assert not (source/'.runtime/sellemy-codex/usage.jsonl').exists()

def test_existing_feature_stage_uses_approved_program_not_old_worktree(monkeypatch,tmp_path):
    fid='PH-TEST';tag='20261205';slug='test-feature'
    w=tmp_path/f'sellemy-purpose-auto-{fid.lower()}-{tag}';w.mkdir()
    (w/'config').mkdir();(w/'config/purpose_features_seed.json').write_text('{"features":[]}')
    (w/'config/purpose_relation_seed.json').write_text('{"relations":[]}')
    (w/'pipeline').mkdir();old=w/'pipeline/purpose_feature_runtime.py';old.write_text('raise RuntimeError("legacy code must not run")')
    monkeypatch.setattr(Path,'home',lambda:tmp_path)
    # _stage deliberately retains its existing machine path convention; use a
    # Path constructor shim only for the exact home directory in this fixture.
    real=Path
    monkeypatch.setattr(auto,'Path',lambda *a: tmp_path if a==('/Users/kickstart',) else real(*a))
    monkeypatch.setattr(auto,'STATES',tmp_path/'state')
    calls=[]
    def call(*args,**kw):
        calls.append((args,kw))
        if args[:2]==('git','branch'):return f'fix/purpose-auto-{fid.lower()}-{tag}'
        return json.dumps({'production_push':False,'relation_readback':{'total':6}})
    monkeypatch.setattr(auto,'_call',call)
    state={'feature_id':fid,'step':'editorial_ready','stage_tag':tag,'editorial':{'feature_id':fid,'slug':slug},'accepted_relations':[{'feature_id':fid,'slug':f'a{i}'} for i in range(6)]}
    result=auto._stage(fid,state)
    args,kw=next((a,k) for a,k in calls if '--apply' in a)
    assert args[1]==str(auto.PROD/'pipeline/purpose_feature_runtime.py')
    assert args[args.index('--artifact-root')+1]==str(w)
    assert kw['cwd']==w and result['stage_tag']==tag and result['step']=='staged'
    assert old.read_text()=='raise RuntimeError("legacy code must not run")'
    assert json.loads((w/'config/purpose_features_seed.json').read_text())['features']==[state['editorial']]
    before=len(calls);auto._stage(fid,result)
    assert not any('--apply' in a for a,k in calls[before:])

def test_artifact_root_routes_all_writes_to_registered_worktree(monkeypatch,tmp_path):
    # Actual Git identity verification, with a real registered linked worktree.
    src=tmp_path/'source';src.mkdir();out=tmp_path/'artifact'
    subprocess.run(['git','init','-q',str(src)],check=True)
    subprocess.run(['git','-C',str(src),'-c','user.name=Fixture','-c','user.email=fixture@example.invalid','commit','--allow-empty','-qm','fixture'],check=True)
    subprocess.run(['git','-C',str(src),'worktree','add','--detach',str(out)],check=True,capture_output=True)
    for key in ('ROOT','DB','ARTICLES','RELATION_SEED','FEATURE_SEED','SITEMAP','TOP','THEMES'):
        monkeypatch.setattr(feature,key,getattr(feature,key))
    monkeypatch.setattr(feature,'SOURCE_ROOT',src)
    monkeypatch.setattr(purpose_ui,'FEATURES',purpose_ui.FEATURES)
    with pytest.raises(ValueError):feature.configure_artifact_root(src)
    unrelated=tmp_path/'unrelated';subprocess.run(['git','init','-q',str(unrelated)],check=True)
    with pytest.raises(ValueError):feature.configure_artifact_root(unrelated)
    feature.configure_artifact_root(out)
    for key in ('DB','ARTICLES','RELATION_SEED','FEATURE_SEED','SITEMAP','TOP','THEMES'):
        assert getattr(feature,key).is_relative_to(out)
    assert purpose_ui.FEATURES==out/'config/purpose_features_seed.json'
    assert relations_store.article_related_features('missing',db_path=feature.DB)==[]
    with patch.object(router,'ensure_routed_eyecatch',return_value={'ok':True}) as gen:
        assert router.ensure_routed_feature_eyecatch(feature_slug='example',title='example',summary='x',cues=[],artifact_root=out)=={'ok':True}
    assert gen.call_args.kwargs['output']==out/'img/themes/example.png'
    assert gen.call_args.kwargs['receipt_path']==out/'data/feature-eyecatch-receipts/example.json'
    assert not (src/'img').exists()
