"""Rollback only the common-source migration; preserve the isolated Designer."""
from pathlib import Path
import hashlib,json,plistlib,subprocess,sys
from unittest.mock import patch
import pytest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'pipeline'))
import designer_codex_environment as designer
import eyecatch_router as router
import codex_provider as cp

def test_independent_launcher_exact_task_schedule_state():
    cfg=plistlib.loads((ROOT/'ops/com.kickstart.sellemy-purpose-discovery.plist').read_bytes())
    legacy='/Users/kickstart/sellemy-purpose-runtime'
    assert cfg['WorkingDirectory']==legacy
    assert cfg['ProgramArguments']==['/Users/kickstart/sellemy-growth-runtime/.venv/bin/python',legacy+'/pipeline/purpose_regular_ops_tick.py','--task-id','TASK-BU002-PURPOSE-PRODUCTION-IMPLEMENT-20261007-001']
    assert cfg['StartCalendarInterval']==[{'Hour':5,'Minute':30},{'Hour':13,'Minute':30},{'Hour':21,'Minute':30}]
    assert cfg['RunAtLoad'] is True
    assert cfg['EnvironmentVariables']['SELLEMY_PURPOSE_STATE_ROOT']==legacy
    assert cfg['EnvironmentVariables']['SELLEMY_CODEX_STATE_ROOT']==legacy

def test_approved_patch_only_three_existing_calls_and_no_state_mutation():
    p=json.loads((ROOT/'ops/purpose-independent-designer-rollback.json').read_text())
    assert p['schema']=='sellemy-purpose-exact-file-patch/v1'
    assert p['target']=='pipeline/purpose_auto_production.py'
    assert [x['count'] for x in p['replacements']]==[1,2]
    build,gate=p['replacements']
    assert "PROD/'pipeline/eyecatch_router.py'" in build['new']
    assert build['old'] in build['new']
    assert "'pipeline/purpose_feature_runtime.py'" in build['new']
    assert gate['new']=="str(PROD/'ops/change_contract_gate.py')"
    assert all(len(p[k])==64 for k in ('before_sha256','after_sha256'))

def test_existing_verified_receipt_reused_without_new_generation(tmp_path):
    import struct
    image=tmp_path/'img/themes/example.png';image.parent.mkdir(parents=True)
    raw=b'\x89PNG\r\n\x1a\n'+b'\x00\x00\x00\x0dIHDR'+struct.pack('>II',1536,1024)
    image.write_bytes(raw)
    receipt=tmp_path/'data/feature-eyecatch-receipts/example.json';receipt.parent.mkdir(parents=True)
    expected={'image_sha256':hashlib.sha256(raw).hexdigest(),'width':1536,'height':1024,'thread_id':'existing'}
    receipt.write_text(json.dumps(expected))
    before=receipt.read_bytes()
    with patch.object(router,'_load_config',side_effect=AssertionError('no generation for existing image')):
        assert router.ensure_routed_feature_eyecatch(feature_slug='example',title='example',summary='x',cues=[],artifact_root=tmp_path)==expected
    assert receipt.read_bytes()==before and image.read_bytes()==raw

def test_designer_cli_uses_only_existing_linked_feature_worktree(monkeypatch,tmp_path):
    src=tmp_path/'source';src.mkdir();out=tmp_path/'sellemy-purpose-auto-ph-test-20261205'
    subprocess.run(['git','init','-q',str(src)],check=True)
    subprocess.run(['git','-C',str(src),'-c','user.name=Fixture','-c','user.email=fixture@example.invalid','commit','--allow-empty','-qm','fixture'],check=True)
    subprocess.run(['git','-C',str(src),'worktree','add','--detach',str(out)],check=True,capture_output=True)
    (out/'config').mkdir()
    (out/'config/purpose_features_seed.json').write_text(json.dumps({'features':[{'feature_id':'PH-TEST','slug':'example','title':'Example','purpose_statement':'example'}]}))
    monkeypatch.setattr(router,'ROOT',src)
    monkeypatch.setattr(sys,'argv',['eyecatch_router.py','--artifact-root',str(out),'--feature-id','PH-TEST'])
    with patch.object(router,'ensure_routed_feature_eyecatch',return_value={'ok':True}) as call:
        router._independent_feature_cli()
    assert call.call_args.kwargs['artifact_root']==out
    assert call.call_args.kwargs['feature_slug']=='example'
    monkeypatch.setattr(sys,'argv',['eyecatch_router.py','--artifact-root',str(src),'--feature-id','PH-TEST'])
    with pytest.raises(ValueError):router._independent_feature_cli()
    assert not (src/'img').exists()

def test_designer_role_environment_and_purpose_usage_root_are_preserved(monkeypatch,tmp_path):
    source=tmp_path/'core';legacy=tmp_path/'purpose';source.mkdir();legacy.mkdir()
    monkeypatch.setenv('SELLEMY_CODEX_STATE_ROOT',str(legacy))
    token=cp._DESIGNER_ISOLATION_HOME.set(tmp_path/'isolated')
    try:
        assert cp._context_control_path(source)==source/'.runtime/sellemy-codex/context-controller.json'
        cp._append_usage(source,designer.DESIGNER,stage='eyecatch',model='fixture',session_id='existing',session_turn=2,usage={'input_tokens':1})
    finally:cp._DESIGNER_ISOLATION_HOME.reset(token)
    assert json.loads((legacy/'.runtime/sellemy-codex/usage.jsonl').read_text())['session_id']=='existing'
