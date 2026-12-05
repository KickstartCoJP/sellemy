from pathlib import Path
from unittest.mock import patch
import json, subprocess, sys, tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'pipeline'))
import codex_provider as cp


def _fixture_account(root: Path, *threads: str) -> Path:
    desktop = root / 'desktop'
    desktop.mkdir()
    (desktop / 'auth.json').write_text('fixture-existing-account')
    (desktop / 'config.toml').write_text('[mcp_servers.broken]\ncommand="/does/not/exist"\n')
    folder = desktop / 'sessions' / '2026' / '12' / '05'
    folder.mkdir(parents=True)
    for thread in threads:
        (folder / f'rollout-{thread}.jsonl.zst').write_bytes(b'fixture-compressed-rollout')
    return desktop


def test_short_role_homes_ignore_desktop_and_other_business_config():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        thread = '00000000-0000-4000-8000-000000000021'
        desktop = _fixture_account(root, thread)
        other = root / 'bu001'
        other.mkdir()
        (other / 'config.toml').write_text('[mcp_servers.unrelated]\ncommand="false"\n')
        creative = cp._short_codex_home(
            root, 'bu-codex-sellemy-short-creative', thread, account_home=desktop)
        qa = cp._short_codex_home(
            root, 'bu-codex-sellemy-short-qa', thread, account_home=desktop)
        assert creative != qa
        for home in (creative, qa):
            config = (home / 'config.toml').read_text()
            assert 'broken' not in config and 'unrelated' not in config
            assert 'apps = false' in config and 'plugins = false' in config
            assert (home / 'auth.json').is_symlink()
            assert (home / 'auth.json').resolve() == (desktop / 'auth.json').resolve()
            assert list((home / 'sessions').rglob(f'*{thread}*.jsonl*'))
        (other / 'config.toml').write_text('invalid = [')
        assert 'invalid' not in (creative / 'config.toml').read_text()


def test_short_active_home_controls_subprocess_and_session_lookup():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        thread = '00000000-0000-4000-8000-000000000022'
        desktop = _fixture_account(root, thread)
        home = cp._short_codex_home(
            root, 'bu-codex-sellemy-short-creative', thread, account_home=desktop)
        token = cp._SHORT_ISOLATION_HOME.set(home)
        try:
            with patch.object(cp.subprocess, 'run',
                              return_value=subprocess.CompletedProcess([], 0, stdout='{}', stderr='')) as run:
                cp._run(['/bin/echo'], prompt='fixture', timeout=1, cwd=root)
            assert run.call_args.kwargs['env']['CODEX_HOME'] == str(home)
            assert list((home / 'sessions').rglob(f'*{thread}*.jsonl*'))
            assert cp._session_file(thread) is None
        finally:
            cp._SHORT_ISOLATION_HOME.reset(token)
        assert cp._SHORT_ISOLATION_HOME.get() is None


def test_short_existing_previous_thread_model_and_effort_survive_isolation():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        old = '00000000-0000-4000-8000-000000000023'
        current = '00000000-0000-4000-8000-000000000024'
        desktop = _fixture_account(root, old, current)
        state, _ = cp._runtime_paths(root, 'bu-codex-sellemy-short-creative')
        cp._write_state(state, {'session_id': old, 'turns': 3})
        home = cp._short_codex_home(
            root, 'bu-codex-sellemy-short-creative', current, account_home=desktop)
        assert len(list((home / 'sessions').rglob('*.jsonl*'))) == 2
        output = json.dumps({
            'type': 'item.completed',
            'item': {'type': 'agent_message', 'text': '{"ok":true}'},
        })
        with patch.object(cp.subprocess, 'run',
                          return_value=subprocess.CompletedProcess([], 0, stdout=output, stderr='')) as run:
            with patch.object(cp, '_latest_completed_turn_usage', return_value={'input_tokens': 5}):
                token = cp._SHORT_ISOLATION_HOME.set(home)
                try:
                    args = ('codex',)
                    cp._queue_turn(args, 'gpt-6-astra', current, root, 'fixture',
                                   timeout=3, effort='low')
                finally:
                    cp._SHORT_ISOLATION_HOME.reset(token)
        argv = run.call_args.args[0]
        assert argv[:3] == ['codex', 'exec', 'resume']
        assert ['--model', 'gpt-6-astra', '--config', 'model_reasoning_effort=low'] ==             argv[argv.index('--model'):argv.index('--model') + 4]
        assert current in argv
        assert run.call_args.kwargs['env']['CODEX_HOME'] == str(home)


def test_short_fail_closed_on_missing_rollout_and_non_short_rejected():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        desktop = _fixture_account(root)
        with patch.object(cp, '_runtime_paths', wraps=cp._runtime_paths):
            try:
                cp._short_codex_home(
                    root, 'bu-codex-sellemy-short-creative',
                    '00000000-0000-4000-8000-000000000025', account_home=desktop)
            except cp.CodexProviderError as exc:
                assert 'canonical rollout unavailable' in str(exc)
            else:
                raise AssertionError('missing canonical rollout accepted')
        try:
            cp._short_codex_home(root, 'bu-codex-sellemy-writer', 'thread', account_home=desktop)
        except cp.CodexProviderError:
            pass
        else:
            raise AssertionError('non-Short surface accepted')
