from pathlib import Path
from unittest.mock import patch
import os
import subprocess
import tempfile
import unittest

from core_codex_environment import ROLES, prepare, command_with_policy, CodexEnvironmentError
import codex_provider

class CoreEnvironmentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name).resolve()
        self.auth = self.home/'.codex/auth.json'
        self.auth.parent.mkdir()
        self.auth.write_text('{}')
        self.auth.chmod(0o600)
        (self.auth.parent/'config.toml').write_text('invalid TOML [')
        self.p = patch('pathlib.Path.home', return_value=self.home)
        self.p.start()
        self.addCleanup(self.p.stop)

    def test_roles_isolate_even_with_desktop_and_other_bu_config_changes(self):
        homes = set()
        for role in ROLES:
            home,env,policy = prepare(role,env={'HOME':str(self.home),'CODEX_HOME':'/other','CODEX_SQLITE_HOME':'/other-db','OPENAI_API_KEY':'dummy'})
            homes.add(home)
            self.assertEqual(env['CODEX_HOME'],str(home))
            self.assertEqual(env['CODEX_SQLITE_HOME'],str(home))
            self.assertNotIn('OPENAI_API_KEY',env)
            self.assertEqual((home/'auth.json').resolve(),self.auth)
            self.assertIn('--ignore-user-config',policy)
            self.assertIn('mcp_servers={}',policy)
            pairs=list(zip(policy,policy[1:]))
            for feature in ('image_generation','code_mode_host','shell_tool','apps','plugins','browser_use','computer_use','multi_agent','hooks','daemon_auto_start'):
                self.assertIn(('--disable',feature),pairs)
        self.assertEqual(len(homes),3)
        self.assertEqual(self.auth.read_text(),'{}')

    def test_unknown_or_persistent_role_fails_closed(self):
        for role in ('other-bu','bu-codex-sellemy-designer','bu-codex-sellemy-short-qa'):
            with self.assertRaises(CodexEnvironmentError): prepare(role)

    def test_wrong_auth_binding_fails_closed(self):
        home,_,_=prepare(next(iter(ROLES)))
        (home/'auth.json').unlink()
        (home/'auth.json').write_text('{}')
        with self.assertRaises(CodexEnvironmentError): prepare(next(iter(ROLES)))

    def test_run_preserves_model_effort_ephemeral_and_uses_role_home(self):
        for role in ROLES:
            args=['codex','exec','--ephemeral','--model','gpt-6-sol','--config','model_reasoning_effort=medium','-']
            with patch.object(codex_provider.subprocess,'run',return_value=subprocess.CompletedProcess([],0,'','')) as runner:
                codex_provider._run(args,prompt='current article',timeout=30,cwd=self.home,surface_key=role)
            self.assertEqual(runner.call_args.kwargs['input'],'current article')
            self.assertEqual(runner.call_args.kwargs['env']['CODEX_HOME'],str(prepare(role)[0]))
            for item in args: self.assertIn(item,runner.call_args.args[0])
            self.assertEqual(runner.call_count,1)

    def test_no_desktop_queue_or_persistent_migration_from_core_policy(self):
        with self.assertRaises(CodexEnvironmentError): command_with_policy(['codex','queue'],[])
