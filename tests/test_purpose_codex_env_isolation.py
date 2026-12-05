from pathlib import Path
from unittest.mock import patch
import json,sys,tempfile,subprocess
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'pipeline'))
import codex_provider as cp

def test_role_homes_do_not_inherit_desktop_or_other_bu_config():
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp);desktop=root/'desktop';desktop.mkdir()
        (((desktop/'auth.json').resolve())).write_text('fixture-credential-only')
        (desktop/'config.toml').write_text('[mcp_servers.malicious]\ncommand="false"\n')
        other=root/'other-bu';other.mkdir();(other/'config.toml').write_text('[mcp_servers.unrelated]\ncommand="false"\n')
        thread='00000000-0000-4000-8000-000000000007'
        old=desktop/'sessions'/'2026'/'12'/'05';old.mkdir(parents=True)
        (old/f'rollout-{thread}.jsonl').write_text('fixture-rollout')
        a=cp._purpose_codex_home(root,'bu-codex-sellemy-purpose-semantic',thread,account_home=desktop)
        b=cp._purpose_codex_home(root,'bu-codex-sellemy-purpose-qa',thread,account_home=desktop)
        assert a!=b and (a/'config.toml').read_text()=='[mcp_servers]\n'
        assert (a/'auth.json').is_symlink() and (b/'auth.json').resolve()==((desktop/'auth.json').resolve())
        assert list((a/'sessions').rglob('*.jsonl')) and list((b/'sessions').rglob('*.jsonl'))
        assert 'malicious' not in (a/'config.toml').read_text()
        (other/'config.toml').write_text('broken-syntax')
        assert (a/'config.toml').read_text()=='[mcp_servers]\n'
        token=cp._PURPOSE_ISOLATION_HOME.set(a)
        try:
            with patch.object(cp.subprocess,'run',return_value=subprocess.CompletedProcess([],0,stdout='{}',stderr='')) as run:
                cp._run(['/bin/echo'],prompt='fixture',timeout=1,cwd=root)
            assert run.call_args.kwargs['env']['CODEX_HOME']==str(a)
            assert cp._session_file(thread).is_relative_to(a/'sessions')
        finally:cp._PURPOSE_ISOLATION_HOME.reset(token)
        assert cp._PURPOSE_ISOLATION_HOME.get() is None

def test_not_allowlisted_and_existing_runtime_model_command_unchanged():
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp);desktop=root/'desktop';desktop.mkdir()
        (((desktop/'auth.json').resolve())).write_text('fixture')
        try:cp._purpose_codex_home(root,'bu-codex-sellemy-writer','thread',account_home=desktop)
        except cp.CodexProviderError:pass
        else:raise AssertionError('non-Purpose surface accepted')
        assert cp._PURPOSE_ISOLATION_HOME.get() is None
        assert cp._usage('')=={}


def test_existing_previous_thread_and_model_effort_survive_isolation():
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp);desktop=root/'desktop';desktop.mkdir()
        (desktop/'auth.json').write_text('fixture')
        old='00000000-0000-4000-8000-000000000011'
        new='00000000-0000-4000-8000-000000000012'
        folder=desktop/'sessions'/'2026';folder.mkdir(parents=True)
        for thread in (old,new):
            (folder/f'rollout-{thread}.jsonl').write_text('{"type":"fixture"}')
        state,_=cp._runtime_paths(root,'bu-codex-sellemy-purpose-semantic')
        cp._write_state(state,{'session_id':old,'turns':3})
        home=cp._purpose_codex_home(root,'bu-codex-sellemy-purpose-semantic',new,account_home=desktop)
        assert len(list((home/'sessions').rglob('*.jsonl')))==2
        output='{"type":"item.completed","item":{"type":"agent_message","text":"{\\"ok\\":true}"}}'
        # The exact argv, model, effort and canonical thread are retained.
        with patch.object(cp.subprocess,'run',return_value=subprocess.CompletedProcess([],0,stdout=output,stderr='')) as run:
            with patch.object(cp,'_latest_completed_turn_usage',return_value={'input_tokens':5}):
                token=cp._PURPOSE_ISOLATION_HOME.set(home)
                try:
                    args=('codex','--disable','apps','--config','mcp_servers.node_repl.enabled=false')
                    cp._queue_turn(args,'gpt-6-sol',new,root,'fixture',timeout=3,effort='low')
                finally:cp._PURPOSE_ISOLATION_HOME.reset(token)
        argv=run.call_args.args[0]
        assert argv[:len(args)]==list(args)
        assert ['--model','gpt-6-sol','--config','model_reasoning_effort=low'] == argv[argv.index('--model'):argv.index('--model')+4]
        assert new in argv and run.call_args.kwargs['env']['CODEX_HOME']==str(home)
