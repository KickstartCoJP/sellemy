"""Core stateless Codex execution; no persistent-session migration."""
from __future__ import annotations

import os
from pathlib import Path
import stat

ROLES = {
    'bu-codex-sellemy-planning': 'core',
    'bu-codex-sellemy-writer': 'core',
    'bu-codex-sellemy-reviewer': 'core',
}
WRITER = 'bu-codex-sellemy-writer'
REVIEWER = 'bu-codex-sellemy-reviewer'
DISABLED = (
    'shell_tool', 'unified_exec', 'unified_exec_tty', 'browser_use',
    'browser_use_external', 'browser_use_full_cdp_access', 'computer_use',
    'apps', 'plugins', 'remote_plugin', 'plugin_sharing', 'hooks',
    'multi_agent', 'multi_agent_v2', 'goals', 'memories', 'skill_search',
    'skill_mcp_dependency_install', 'remote_control', 'daemon_auto_start',
    'artifact', 'auth_elicitation', 'sleep_tool', 'request_permissions_tool',
    'tool_suggest',
)
DENIED_ENV = {
    'OPENAI_API_KEY', 'OPENAI_BASE_URL', 'OPENAI_API_BASE', 'CHATGPT_BASE_URL',
    'OPENAI_ORGANIZATION', 'OPENAI_PROJECT', 'OPENAI_PROJECT_ID',
}

class CodexEnvironmentError(RuntimeError):
    pass

def role_home(role: str) -> Path:
    unit = ROLES.get(role)
    if not unit:
        raise CodexEnvironmentError('Unknown BU-002 Codex role')
    return Path.home() / '.local/share/kickstart-codex/BU-002' / unit / role

def _private(path: Path) -> Path:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    s = path.lstat()
    if not stat.S_ISDIR(s.st_mode) or s.st_uid != os.getuid() or s.st_mode & 0o077:
        raise CodexEnvironmentError('BU-002 Codex home must be an owned private directory')
    return path

def _source_home() -> Path:
    return Path.home() / '.codex'

def _auth_source() -> Path:
    path = _source_home() / 'auth.json'
    if not path.is_file() or path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077:
        raise CodexEnvironmentError('Existing chatgpt-pro credential unavailable')
    return path

def _auth_link(home: Path, source: Path) -> None:
    p = home / 'auth.json'
    try:
        p.symlink_to(source)
    except FileExistsError:
        pass
    if not p.is_symlink() or p.resolve(strict=True) != source.resolve(strict=True):
        raise CodexEnvironmentError('BU-002 credential binding mismatch')

def flags(role: str) -> list[str]:
    role_home(role)
    args = ['--ignore-user-config', '--ignore-rules',
            '-c', 'cli_auth_credentials_store="file"',
            '-c', 'web_search="disabled"', '-c', 'mcp_servers={}',
            '-c', 'sandbox_mode="read-only"', '-c', 'approval_policy="never"']
    for feature in DISABLED:
        args.extend(('--disable', feature))
    args.extend(('--enable', 'skip_host_skill_discovery'))
    for feature in ('code_mode_host', 'image_generation'):
        args.extend(('--disable', feature))
    return args

def environment(role: str, home: Path, *, env=None) -> dict:
    if home != role_home(role):
        raise CodexEnvironmentError('Unexpected BU-002 Codex home')
    values = {k:v for k,v in (os.environ if env is None else env).items()
              if not k.startswith('CODEX_') and k not in DENIED_ENV}
    values.update(CODEX_HOME=str(home), CODEX_SQLITE_HOME=str(home))
    return values

def prepare(role: str, *, env=None):
    home = role_home(role)
    source = _auth_source()
    _private(home.parent)
    _private(home)
    _auth_link(home, source)
    return home, environment(role,home,env=env), flags(role)

def command_with_policy(command: list[str], options: list[str]) -> list[str]:
    # Both exec and exec resume accept the same explicit config/feature flags.
    try:
        index = command.index('exec') + 1
    except ValueError:
        raise CodexEnvironmentError('Only local Codex exec is permitted') from None
    if index < len(command) and command[index] == 'resume':
        index += 1
    return command[:index] + options + command[index:]
