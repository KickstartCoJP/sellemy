from __future__ import annotations

import fcntl
from contextvars import ContextVar
from core_codex_environment import (CodexEnvironmentError, ROLES as CORE_STATELESS_ROLES, WRITER, prepare as prepare_core, command_with_policy)
from designer_codex_environment import (designer_home, designer_lock, prepare_designer, designer_env, designer_command)
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path


# Scope is active only for BU-002 Purpose inference; Core/Short continue their
# existing invocation until their respective independently approved cutovers.
_PURPOSE_ISOLATION_HOME: ContextVar[Path | None] = ContextVar('purpose_codex_home', default=None)
_SHORT_ISOLATION_HOME: ContextVar[Path | None] = ContextVar('short_codex_home', default=None)
_DESIGNER_ISOLATION_HOME: ContextVar[Path | None] = ContextVar('designer_codex_home', default=None)
_PURPOSE_SURFACES = frozenset({
    'bu-codex-sellemy-purpose-semantic',
    'bu-codex-sellemy-purpose-qa',
})
_PURPOSE_CONFIG = "[mcp_servers]\n"  # Explicit empty MCP set: never inherit desktop config.


_SHORT_SURFACES = frozenset({
    'bu-codex-sellemy-short-creative',
    'bu-codex-sellemy-short-qa',
})


def _short_codex_home(root: Path, surface_key: str, thread_id: str, *,
                      account_home: Path | None = None) -> Path:
    if surface_key not in _SHORT_SURFACES:
        raise CodexProviderError('Short Codex surface is not allowlisted')
    account_home = Path(account_home or (Path.home() / '.codex')).resolve()
    auth = account_home / 'auth.json'
    if not auth.is_file():
        raise CodexProviderError('existing Codex account authentication is unavailable')
    profile = Path(__file__).resolve().parents[1] / 'config' / 'codex-env' / f'{surface_key}.toml'
    if not profile.is_file():
        raise CodexProviderError(f'Short Codex role profile missing: {surface_key}')
    home = root / '.runtime' / 'short-codex-homes' / surface_key
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    config = home / 'config.toml'
    expected = profile.read_text(encoding='utf-8')
    if config.exists() and config.read_text(encoding='utf-8') != expected:
        raise CodexProviderError(f'Short Codex isolated config drift: {surface_key}')
    if not config.exists():
        config.write_text(expected, encoding='utf-8')
        config.chmod(0o600)
    link = home / 'auth.json'
    if link.is_symlink():
        if link.resolve() != auth:
            raise CodexProviderError('Short Codex account binding differs from existing account')
    elif link.exists():
        raise CodexProviderError('unexpected local Short Codex credential file')
    else:
        link.symlink_to(auth)
    state_path, _ = _runtime_paths(root, surface_key)
    previous = _read_state(state_path).get('session_id')
    sessions_to_keep = {thread_id}
    if isinstance(previous, str) and previous:
        sessions_to_keep.add(previous)
    for session_id in sessions_to_keep:
        existing = list((home / 'sessions').glob('**/*' + session_id + '*.jsonl*'))
        if existing:
            continue
        legacy = list((account_home / 'sessions').glob('**/*' + session_id + '*.jsonl*'))
        if not legacy and session_id == thread_id:
            raise CodexProviderError(f'Short Codex canonical rollout unavailable: {surface_key}')
        for file in legacy:
            rel = file.relative_to(account_home / 'sessions')
            target = home / 'sessions' / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(file, target)
    return home


def _purpose_codex_home(root: Path, surface_key: str, thread_id: str, *,
                        account_home: Path | None = None) -> Path:
    if surface_key not in _PURPOSE_SURFACES:
        raise CodexProviderError('Purpose Codex surface is not allowlisted')
    account_home = Path(account_home or (Path.home() / '.codex')).resolve()
    auth = account_home / 'auth.json'
    if not auth.is_file():
        raise CodexProviderError('existing Codex account authentication is unavailable')
    home = _purpose_state_root(root) / '.runtime' / 'purpose-codex-homes' / surface_key
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    config = home / 'config.toml'
    if config.exists() and config.read_text() != _PURPOSE_CONFIG:
        raise CodexProviderError('Purpose Codex configuration drift detected')
    if not config.exists():
        config.write_text(_PURPOSE_CONFIG)
        config.chmod(0o600)
    link = home / 'auth.json'
    if link.is_symlink():
        if link.resolve() != auth:
            raise CodexProviderError('Purpose Codex account binding differs from existing account')
    elif link.exists():
        raise CodexProviderError('unexpected local Purpose Codex credential file')
    else:
        link.symlink_to(auth)  # Credential remains owned by the existing account.
    # Preserve the exact canonical thread without inheriting the global session
    # directory. Existing rollout is copied once; new turns stay role-local.
    state_path, _ = _runtime_paths(root, surface_key)
    previous = _read_state(state_path).get('session_id')
    sessions_to_keep = {thread_id}
    if isinstance(previous, str) and previous:
        sessions_to_keep.add(previous)
    for session_id in sessions_to_keep:
        existing = list((home / 'sessions').glob('**/*' + session_id + '*.jsonl'))
        if existing:
            continue
        legacy = list((account_home / 'sessions').glob('**/*' + session_id + '*.jsonl'))
        for file in legacy:
            rel = file.relative_to(account_home / 'sessions')
            target = home / 'sessions' / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(file, target)
    return home


def _active_codex_home() -> Path | None:
    return _DESIGNER_ISOLATION_HOME.get() or _SHORT_ISOLATION_HOME.get() or _PURPOSE_ISOLATION_HOME.get()


def _codex_env() -> dict[str, str]:
    if _DESIGNER_ISOLATION_HOME.get() is not None:
        return designer_env(_DESIGNER_ISOLATION_HOME.get())
    env = dict(os.environ)
    home = _active_codex_home()
    if home is not None:
        env['CODEX_HOME'] = str(home)
    return env


class CodexProviderError(RuntimeError):
    pass


class CodexCompactionBootstrapError(CodexProviderError):
    """Failed before the compact role thread could run its task."""
    pass



MEMBER_CANON_DB = Path(os.environ.get(
    'SELLEMY_MEMBER_CANON_DB',
    str(Path.home() / 'Library/Application Support/AIManagementOS/canonical/ai_management_os.db'),
))


def _member_binding(role_id: str, *, db_path: Path | None = None) -> dict:
    path = Path(db_path or MEMBER_CANON_DB).expanduser().resolve()
    if not path.is_file():
        raise CodexProviderError(f'Member canon unavailable: {path}')
    try:
        conn = sqlite3.connect(f'file:{path}?mode=ro', uri=True, timeout=2)
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            'SELECT role_id,surface_type,project_id,execution_account,create_status,current_url,active,binding_revision '
            'FROM members WHERE role_id=?', (role_id,),
        ).fetchone()
    except sqlite3.Error as exc:
        raise CodexProviderError(f'Member canon read failed: {exc}') from exc
    finally:
        try:
            conn.close()
        except UnboundLocalError:
            pass
    if row is None:
        raise CodexProviderError(f'Codex Member not found: {role_id}')
    value = dict(row)
    if (value['surface_type'] != 'Codex' or value['project_id'] != 'BU-002'
            or value['create_status'] != 'Created' or int(value['active'] or 0) != 1):
        raise CodexProviderError(f'Codex Member is not production-ready: {role_id}')
    if value['execution_account'] != 'chatgpt-pro':
        raise CodexProviderError(f'Unexpected Codex execution account: {role_id}')
    try:
        thread_id = str(uuid.UUID(value['current_url']))
    except (ValueError, TypeError, AttributeError) as exc:
        raise CodexProviderError(f'Codex Member has no canonical thread binding: {role_id}') from exc
    if thread_id != value['current_url']:
        raise CodexProviderError(f'Codex Member thread is not canonical UUID: {role_id}')
    return value

DESIGNER_SURFACE = 'bu-codex-sellemy-designer'
PLANNING_SURFACE = 'bu-codex-sellemy-planning'
CONTEXT_ROTATION_DEFAULTS = {
    PLANNING_SURFACE: {'enabled': True, 'input_threshold': 120000, 'hard_threshold': 180000, 'streak': 3},
    'bu-codex-sellemy-writer': {'enabled': True, 'input_threshold': 140000, 'hard_threshold': 200000, 'streak': 3},
    DESIGNER_SURFACE: {'enabled': True, 'input_threshold': 120000, 'hard_threshold': 180000, 'streak': 3},
    'bu-codex-sellemy-short-creative': {'enabled': True, 'input_threshold': 120000, 'hard_threshold': 180000, 'streak': 3},
    'bu-codex-sellemy-short-qa': {'enabled': True, 'input_threshold': 120000, 'hard_threshold': 180000, 'streak': 3},
    'bu-codex-sellemy-purpose-semantic': {'enabled': True, 'input_threshold': 120000, 'hard_threshold': 180000, 'streak': 3},
    'bu-codex-sellemy-purpose-qa': {'enabled': True, 'input_threshold': 120000, 'hard_threshold': 180000, 'streak': 3},
}

BRIEF_FIXED = """# Sellemy Codex Brief

## Purpose
SellemyのPlanning / Writerを、Evidenceと現行Gateに従って高品質かつ省トークンで実行する。

## Fixed rules
- Planning: 既存記事との重複を避け、購入意図・商品成立性・Evidence成立性を優先する。
- Writer: 渡されたEvidence以外を事実根拠にしない。slug/category/refは変更しない。
- 6商品の構成・切り口・割当は現行の工程入力に従う。Plannerが商品収集後に確定した構成をWriterは維持する。
- Amazon listing titleの丸写し、ASIN、内部運用語、固定価格帯構造、根拠のない断定は禁止。
- Writer本文は自然な日本語で、商品ごとの差を具体化する。scriptによる水増しは禁止。
- 後段Review / Machine QA / Publish Gateは緩和しない。情報不足はfail-closed。
- Planning / Writerはアイキャッチ生成を担当しない。production画像はbu-codex-sellemy-designerがCodex CLI上のbuilt-in image_genで生成する。

## Learned
"""


def _strict_schema(value: object) -> object:
    """Normalize objects for strict structured output while preserving array cardinality gates."""
    if isinstance(value, list):
        return [_strict_schema(item) for item in value]
    if not isinstance(value, dict):
        return value
    result = {key: _strict_schema(item) for key, item in value.items()}
    if result.get('type') == 'object':
        properties = result.get('properties', {})
        result['additionalProperties'] = False
        result['required'] = list(properties)
    return result


def _thread_id(stdout: str) -> str | None:
    def walk(value: object) -> str | None:
        if isinstance(value, dict):
            for key in ('thread_id', 'threadId'):
                candidate = value.get(key)
                if isinstance(candidate, str) and candidate:
                    return candidate
            if value.get('type') in ('thread.started', 'thread_started'):
                candidate = value.get('thread_id') or value.get('id')
                if isinstance(candidate, str) and candidate:
                    return candidate
            for item in value.values():
                found = walk(item)
                if found:
                    return found
        elif isinstance(value, list):
            for item in value:
                found = walk(item)
                if found:
                    return found
        return None
    for line in stdout.splitlines():
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        found = walk(value)
        if found:
            return found
    return None



def _usage(stdout: str) -> dict:
    latest: dict = {}
    for line in stdout.splitlines():
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        usage = value.get('usage') if isinstance(value, dict) else None
        if not isinstance(usage, dict):
            continue
        latest = {}
        for key in ('input_tokens', 'cached_input_tokens', 'cache_write_input_tokens',
                    'output_tokens', 'reasoning_output_tokens'):
            raw = usage.get(key)
            latest[key] = int(raw) if raw is not None else None
        if latest['input_tokens'] is not None and latest['cached_input_tokens'] is not None:
            latest['uncached_input_tokens'] = max(0, latest['input_tokens'] - latest['cached_input_tokens'])
        else:
            latest['uncached_input_tokens'] = None
        raw_total = usage.get('total_tokens')
        if raw_total is not None:
            latest['total_tokens'] = int(raw_total)
        elif latest['input_tokens'] is not None and latest['output_tokens'] is not None:
            latest['total_tokens'] = latest['input_tokens'] + latest['output_tokens']
        else:
            latest['total_tokens'] = None
    return latest


def _purpose_state_root(root: Path) -> Path:
    # Preserve the existing Purpose role homes and receipts on common-source cutover.
    configured = os.environ.get('SELLEMY_CODEX_STATE_ROOT')
    return Path(configured).resolve() if configured else root


def _codex_runtime_dir(root: Path) -> Path:
    # The shared Designer has exactly one current context controller and brief.
    # Core and Purpose text roles continue to keep their own state.
    state = root if _DESIGNER_ISOLATION_HOME.get() is not None else _purpose_state_root(root)
    return state / '.runtime' / 'sellemy-codex'


def _append_usage(root: Path, surface_key: str, *, stage: str, model: str, session_id: str,
                  session_turn: int, usage: dict, operation_key: str = '') -> None:
    if not usage:
        return
    directory = _purpose_state_root(root) / '.runtime' / 'sellemy-codex'
    directory.mkdir(parents=True, exist_ok=True)
    row = {
        'recorded_at': datetime.now(timezone.utc).isoformat(),
        'surface': surface_key, 'stage': stage, 'operation_key': operation_key or None, 'model': model,
        'session_id': session_id, 'session_turn': session_turn,
        'usage_source': 'codex_rollout.turn_token_usage', **usage,
    }
    with (directory / 'usage.jsonl').open('a', encoding='utf-8') as stream:
        stream.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + '\n')

def _runtime_paths(root: Path, surface_key: str) -> tuple[Path, Path]:
    safe = ''.join(ch if ch.isalnum() or ch in '-_' else '-' for ch in surface_key)
    directory = _codex_runtime_dir(root)
    directory.mkdir(parents=True, exist_ok=True)
    if surface_key == DESIGNER_SURFACE:
        brief_name = 'designer-brief.md'
    elif surface_key in {PLANNING_SURFACE, 'bu-codex-sellemy-writer'}:
        brief_name = 'brief.md'
    else:
        brief_name = f'{safe}-brief.md'
    return directory / f'{safe}.json', directory / brief_name


def _context_control_path(root: Path) -> Path:
    return _codex_runtime_dir(root) / 'context-controller.json'


def _context_policy(surface_key: str) -> dict:
    base = dict(CONTEXT_ROTATION_DEFAULTS.get(surface_key) or {
        'enabled': False, 'input_threshold': 140000, 'streak': 3,
    })
    enabled = {
        item.strip() for item in os.environ.get(
            'SELLEMY_CODEX_CONTEXT_ROTATION_SURFACES',
            ','.join(CONTEXT_ROTATION_DEFAULTS)
        ).split(',') if item.strip()
    }
    base['enabled'] = surface_key in enabled
    threshold_key = 'SELLEMY_CODEX_CONTEXT_THRESHOLD_' + re.sub(r'[^A-Za-z0-9]', '_', surface_key).upper()
    if os.environ.get(threshold_key):
        base['input_threshold'] = int(os.environ[threshold_key])
    hard_key = 'SELLEMY_CODEX_CONTEXT_HARD_THRESHOLD_' + re.sub(r'[^A-Za-z0-9]', '_', surface_key).upper()
    if os.environ.get(hard_key):
        base['hard_threshold'] = int(os.environ[hard_key])
    if os.environ.get('SELLEMY_CODEX_CONTEXT_STREAK'):
        base['streak'] = int(os.environ['SELLEMY_CODEX_CONTEXT_STREAK'])
    return base


def _read_context_control(root: Path) -> dict:
    return _read_state(_context_control_path(root))


def _write_context_control(root: Path, value: dict) -> None:
    path = _context_control_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_state(path, value)


def _observe_context_usage(root: Path, surface_key: str, session_id: str, usage: dict) -> dict:
    control = _read_context_control(root)
    rows = control.setdefault('surfaces', {})
    row = dict(rows.get(surface_key) or {})
    policy = _context_policy(surface_key)
    input_tokens = int(usage.get('input_tokens') or 0)
    same_session = row.get('session_id') == session_id
    streak = int(row.get('oversize_streak') or 0) if same_session else 0
    streak = streak + 1 if input_tokens >= int(policy['input_threshold']) else 0
    hard_threshold = int(policy.get('hard_threshold') or (int(policy['input_threshold']) * 2))
    hard_exceeded = input_tokens >= hard_threshold
    row.update({
        'session_id': session_id,
        'last_input_tokens': input_tokens,
        'last_cached_input_tokens': int(usage.get('cached_input_tokens') or 0),
        'last_uncached_input_tokens': int(usage.get('uncached_input_tokens') or 0),
        'oversize_streak': streak,
        'hard_threshold_exceeded': hard_exceeded,
        'rotation_due': bool(policy['enabled'] and (
            hard_exceeded or (
                not row.get('rotation_blocked') and streak >= int(policy['streak'])
            )
        )),
        'policy': policy,
        'observed_at': datetime.now(timezone.utc).isoformat(),
    })
    rows[surface_key] = row
    _write_context_control(root, control)
    return row


def _context_rotation_due(root: Path, surface_key: str, session_id: str) -> bool:
    row = (_read_context_control(root).get('surfaces') or {}).get(surface_key) or {}
    return bool(
        row.get('session_id') == session_id
        and _context_policy(surface_key).get('enabled')
        and (row.get('rotation_due') or row.get('hard_threshold_exceeded'))
    )


def context_session_id(surface_key: str) -> str:
    return str(_member_binding(surface_key)['current_url'])


def record_context_quality(root: Path, surface_key: str, passed: bool, *, session_id: str | None = None, reason: str = '') -> dict:
    root = Path(root).resolve()
    control = _read_context_control(root)
    rows = control.setdefault('surfaces', {})
    row = dict(rows.get(surface_key) or {})
    if not session_id or row.get('session_id') != session_id:
        return row
    if int(row.get('probation_remaining') or 0) <= 0:
        return row
    row['probation_quality_checks'] = int(row.get('probation_quality_checks') or 0) + 1
    if passed:
        row['probation_quality_passes'] = int(row.get('probation_quality_passes') or 0) + 1
        row['probation_consecutive_failures'] = 0
    else:
        row['probation_quality_failures'] = int(row.get('probation_quality_failures') or 0) + 1
        row['probation_consecutive_failures'] = int(row.get('probation_consecutive_failures') or 0) + 1
        row['probation_last_failure_reason'] = reason[:300]
        if row['probation_consecutive_failures'] >= 2:
            row['rollback_due'] = True
    row['probation_quality_observed_at'] = datetime.now(timezone.utc).isoformat()
    rows[surface_key] = row
    _write_context_control(root, control)
    return row


def _context_rollback_due(root: Path, surface_key: str, session_id: str) -> bool:
    row = (_read_context_control(root).get('surfaces') or {}).get(surface_key) or {}
    return bool(row.get('rollback_due') and row.get('session_id') == session_id)


def _binding_rotator_path() -> Path:
    return Path(os.environ.get(
        'SELLEMY_CODEX_BINDING_ROTATOR',
        str(Path.home() / 'ai-management-os' / 'scripts' / 'rotate_sellemy_codex_binding.py'),
    ))


def _run_binding_rotation(surface_key: str, old_thread: str, new_thread: str, archive_ref: str) -> dict:
    helper = _binding_rotator_path()
    if not helper.is_file():
        raise CodexProviderError(f'Codex binding rotator unavailable: {helper}')
    args = [
        str(Path.home() / 'ai-management-os' / '.venv' / 'bin' / 'python'), str(helper),
        '--role-id', surface_key, '--expected-old-thread', old_thread,
        '--new-thread', new_thread, '--archive-ref', archive_ref,
    ]
    completed = subprocess.run(args, text=True, capture_output=True, timeout=30, check=False)
    if completed.returncode:
        diagnostic = (completed.stderr or completed.stdout or '').strip()[-1000:]
        raise CodexProviderError(f'Canonical Codex binding rotation failed: {diagnostic}')
    return _json_object(completed.stdout)


def _rollback_context(command: tuple[str, ...], model: str, root: Path, surface_key: str, state_path: Path, brief_path: Path, *, timeout: int) -> dict:
    lock_path = _codex_runtime_dir(root) / 'context-rotation.lock'
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open('a+', encoding='utf-8') as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        control = _read_context_control(root)
        row = dict((control.get('surfaces') or {}).get(surface_key) or {})
        current = _member_binding(surface_key)
        if not row.get('rollback_due') or row.get('session_id') != current['current_url']:
            return {}
        failed_thread = current['current_url']
        failed_archive = _archive_context(
            root, surface_key, failed_thread, current, state_path, brief_path
        )
        replacement_thread, seed_usage = _start_compacted_thread(
            command, model, root, surface_key, brief_path, timeout=timeout
        )
        rotated = _run_binding_rotation(
            surface_key, failed_thread, replacement_thread,
            'quality-reseed:' + str(failed_archive),
        )
        readback = _member_binding(surface_key)
        if readback['current_url'] != replacement_thread:
            raise CodexProviderError('Context quality reseed canonical read-back mismatch')
        _append_usage(
            root, surface_key, stage='context_quality_reseed', model=model,
            session_id=replacement_thread, session_turn=0, usage=seed_usage,
        )
        _write_state(state_path, {
            'surface_key': surface_key,
            'session_id': replacement_thread,
            'turns': 0,
            'model': model,
            'brief_path': str(brief_path),
            'member_binding_revision': readback['binding_revision'],
        })
        row.update({
            'session_id': replacement_thread,
            'rollback_due': False,
            'rotation_due': False,
            'rotation_blocked': False,
            'hard_threshold_exceeded': False,
            'oversize_streak': 0,
            'probation_remaining': 10,
            'probation_quality_checks': 0,
            'probation_quality_passes': 0,
            'probation_quality_failures': 0,
            'probation_consecutive_failures': 0,
            'last_reseed_at': datetime.now(timezone.utc).isoformat(),
            'last_reseed_from_thread': failed_thread,
            'last_reseed_to_thread': replacement_thread,
            'last_reseed_archive': str(failed_archive),
        })
        control.setdefault('surfaces', {})[surface_key] = row
        _write_context_control(root, control)
        return {
            **rotated,
            'rollback': False,
            'quality_reseed': True,
            'reseed_archive': str(failed_archive),
            'seed_usage': seed_usage,
        }


def _archive_context(root: Path, surface_key: str, session_id: str, binding: dict,
                     state_path: Path, brief_path: Path) -> Path:
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    archive = _codex_runtime_dir(root) / 'context-archive' / surface_key / f'{stamp}-{session_id}'
    archive.mkdir(parents=True, exist_ok=False)
    if state_path.exists():
        shutil.copy2(state_path, archive / state_path.name)
    if brief_path.exists():
        shutil.copy2(brief_path, archive / brief_path.name)
    active_home = _active_codex_home()
    pattern = f'**/*{session_id}.jsonl*' if _SHORT_ISOLATION_HOME.get() is not None else f'**/*{session_id}.jsonl'
    sessions = sorted(((active_home or (Path.home() / '.codex')) / 'sessions').glob(pattern))
    copied = []
    for index, path in enumerate(sessions, 1):
        target = archive / f'session-{index:02d}-{path.name}'
        shutil.copy2(path, target)
        copied.append(str(target))
    metadata = {
        'archived_at': datetime.now(timezone.utc).isoformat(),
        'surface_key': surface_key,
        'old_thread': session_id,
        'binding_revision': binding.get('binding_revision'),
        'session_files': copied,
    }
    (archive / 'metadata.json').write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2) + '\n', encoding='utf-8'
    )
    return archive


def _start_compacted_thread(command: tuple[str, ...], model: str, root: Path,
                            surface_key: str, brief_path: Path, *, timeout: int) -> tuple[str, dict]:
    canon_bridge = root / 'config' / 'sellemy-codex-canon-bootstrap.md'
    effort = os.environ.get('SELLEMY_CODEX_REASONING_EFFORT', 'low').strip() or 'low'
    prompt = (
        'Initialize a fresh compact Sellemy Codex session for canonical role ' + surface_key + '. '
        'Read only ' + str(canon_bridge) + ' and ' + str(brief_path) + '. '
        'Do not inspect prior session history or unrelated files. Preserve all current quality gates. '
        'Reply exactly READY.'
    )
    args = [*command, 'exec', '--json', '--skip-git-repo-check', '--model', model,
            '--config', f'model_reasoning_effort={effort}', '--cd', str(root), '-']
    if _DESIGNER_ISOLATION_HOME.get() is not None:
        args = designer_command(args)
        prompt = ('Initialize the existing Designer role compact context from the supplied guidance. '
                  'Do not edit files or inspect unrelated data. Reply exactly READY.\nCANON_BRIDGE:\n' +
                  canon_bridge.read_text(encoding='utf-8') + '\nBRIEF:\n' + brief_path.read_text(encoding='utf-8'))
    try:
        completed = subprocess.run(
            args, input=prompt, text=True, capture_output=True, timeout=timeout,
            check=False, cwd=str(root), env=_codex_env(),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CodexCompactionBootstrapError(f'Codex compact thread creation failed: {type(exc).__name__}') from exc
    if completed.returncode:
        # A transport advisory may be printed on stderr even when the actual
        # failure is a structured turn event. Report signals without dumping
        # prompts, account data, OAuth headers, or raw provider output.
        terminal = set()
        for line in (completed.stdout or '').splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict) and event.get('type') in {'error', 'turn.failed', 'thread.started', 'turn.completed'}:
                terminal.add(event['type'])
        auth_hint = 'mcp-auth-required' if 'AuthRequired' in (completed.stderr or '') else 'none'
        raise CodexCompactionBootstrapError(
            f'Codex compact thread creation failed: exit={completed.returncode}; '
            f'events={",".join(sorted(terminal)) or "none"}; stderr_hint={auth_hint}')
    thread_id = _thread_id(completed.stdout)
    try:
        thread_id = str(uuid.UUID(str(thread_id)))
    except (ValueError, TypeError, AttributeError) as exc:
        raise CodexCompactionBootstrapError('Codex compact thread creation returned no canonical thread UUID') from exc
    return thread_id, _latest_completed_turn_usage(thread_id) or _usage(completed.stdout)


def _rotate_context(command: tuple[str, ...], model: str, root: Path, surface_key: str,
                    binding: dict, state_path: Path, brief_path: Path, *, timeout: int) -> dict:
    if not _context_policy(surface_key).get('enabled'):
        return {}
    lock_path = _codex_runtime_dir(root) / 'context-rotation.lock'
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open('a+', encoding='utf-8') as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        fresh = _member_binding(surface_key)
        if fresh['current_url'] != binding['current_url']:
            return {'skipped': 'binding_already_changed', 'session_id': fresh['current_url']}
        if not _context_rotation_due(root, surface_key, fresh['current_url']):
            return {}

        archive = _archive_context(
            root, surface_key, fresh['current_url'], fresh, state_path, brief_path
        )
        new_thread, seed_usage = _start_compacted_thread(
            command, model, root, surface_key, brief_path, timeout=timeout
        )
        rotated = _run_binding_rotation(
            surface_key, fresh['current_url'], new_thread, str(archive)
        )
        readback = _member_binding(surface_key)
        if readback['current_url'] != new_thread:
            raise CodexProviderError('Canonical Codex binding rotation read-back mismatch')
        _append_usage(
            root, surface_key, stage='context_seed', model=model,
            session_id=new_thread, session_turn=0, usage=seed_usage,
        )
        control = _read_context_control(root)
        row = dict((control.get('surfaces') or {}).get(surface_key) or {})
        row.update({
            'session_id': new_thread,
            'oversize_streak': 0,
            'rotation_due': False,
            'rotation_blocked': False,
            'hard_threshold_exceeded': False,
            'rollback_due': False,
            'last_rotation_at': datetime.now(timezone.utc).isoformat(),
            'last_rotation_old_thread': fresh['current_url'],
            'last_rotation_new_thread': new_thread,
            'last_archive': str(archive),
            'probation_remaining': 10,
            'probation_quality_checks': 0,
            'probation_quality_passes': 0,
            'probation_quality_failures': 0,
            'probation_consecutive_failures': 0,
        })
        control.setdefault('surfaces', {})[surface_key] = row
        _write_context_control(root, control)
        _write_state(state_path, {
            'surface_key': surface_key, 'session_id': new_thread, 'turns': 0,
            'model': model, 'brief_path': str(brief_path),
            'member_binding_revision': readback['binding_revision'],
        })
        return {
            **rotated,
            'archive_path': str(archive),
            'seed_usage': seed_usage,
        }


def _required_effort(surface_key: str, stage: str, model: str) -> str:
    from api_role_binding import require_codex_settings
    _, effort = require_codex_settings(surface_key, stage, model=model)
    return effort


def _stage_brief_text(path: Path, stage: str) -> str:
    content = path.read_text(encoding='utf-8')
    # Historical runtime briefs were persisted outside Git. Drop superseded
    # production directives at read time, including on pre-existing machines.
    obsolete = ('P0 436記事Recovery中はResponses APIのみ',
                '6商品を必ず3グループ×2商品へ一意に分割する',
                'in the current three editorial groups',
                'テーマに自然な3つを作る',
                '商品固有の魅力と推薦理由', '具体的な推薦理由を伝える',
                '具体的なおすすめと理由を先に示す',
                '6独立製品・根拠あるtopic固有比較',
                'Evidence不足はBLOCKED',
                '具体的な推薦と読みやすさを優先')
    content = '\n'.join(line for line in content.splitlines()
                        if not any(term in line for term in obsolete))
    current_policy = (
        '\nCURRENT BU-002 AFFILIATE POLICY: SEO/AEO affiliate discovery, '
        '10,000-article production objective; keep all named/brand-specific '
        'product claims and references inside item cassettes only. General '
        'sections are topic knowledge, not product referral paragraphs. '
        'Product descriptions should be concise with no word/character floor, '
        'forced unique sales pitch or mandatory specs. Incorrect variant specs, '
        'unsupported concrete claims, unsafe use and product mismatch remain NG.\n')
    content = current_policy + content
    if stage != 'writer':
        return content
    # Preserve approved reusable editorial knowledge. Filter research workflow
    # instructions rather than replacing the complete learned brief.
    lines = content.splitlines()
    audit_terms = ('source anchor', 'Evidence不足はBLOCKED', 'Marketplace listing',
                   '調査は公式一覧', '名称・型番・選択仕様', '数値は対象・単位',
                   '調整可能をカット可能', '端子・通信規格', '成分・対象素材')
    return '\n'.join(line for line in lines if not any(term in line for term in audit_terms))


def _ensure_brief(path: Path, surface_key: str) -> None:
    if path.exists():
        if path.name == 'brief.md':
            content = path.read_text(encoding='utf-8')
            updated = content.replace(
                '6商品を必ず3グループ×2商品へ一意に分割する。比較軸はtopic固有の軸を使う。',
                '6商品の構成・切り口・割当は現行の工程入力に従う。Plannerが商品収集後に確定した構成をWriterは維持する。').replace(
                'in the current three editorial groups', 'in the grouping supplied by Planner').replace(
                'テーマに自然な3つを作る', '商品収集後の候補と現行の工程入力に沿って決める')
            if updated != content:
                with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=path.parent,
                                                 prefix='.brief-', delete=False) as handle:
                    handle.write(updated)
                    temporary = Path(handle.name)
                temporary.chmod(path.stat().st_mode & 0o777)
                os.replace(temporary, path)
        return
    safe = ''.join(ch if ch.isalnum() or ch in '-_' else '-' for ch in surface_key)
    configured = Path(__file__).resolve().parents[1] / 'config' / f'codex-brief-{safe}.md'
    if surface_key == DESIGNER_SURFACE and not configured.is_file():
        raise CodexProviderError('Designer brief is missing')
    if configured.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(configured, path)
        return
    path.write_text(BRIEF_FIXED + '- まだ蓄積知見なし。\n', encoding='utf-8')


def _update_standard_brief(path: Path, learned: str) -> None:
    current = path.read_text(encoding='utf-8')
    marker = '## Learned\n'
    if marker not in current:
        raise CodexProviderError('Codex brief has no Learned section')
    prefix = current.split(marker, 1)[0] + marker
    path.write_text(prefix + (learned or '- 追加の恒久知見なし。') + '\n', encoding='utf-8')


def _canon_bridge(root: Path, surface_key: str) -> Path:
    safe = ''.join(ch if ch.isalnum() or ch in '-_' else '-' for ch in surface_key)
    specific = root / 'config' / f'codex-canon-{safe}.md'
    if specific.is_file():
        return specific
    return Path(__file__).resolve().parents[1] / 'config' / 'sellemy-codex-canon-bootstrap.md'


def _designer_brief_version(text: str) -> int:
    match = re.search(r'^Version:\s*(\d+)\s*$', text, re.MULTILINE)
    if not match:
        raise CodexProviderError('Designer brief has no Version')
    return int(match.group(1))


def _update_designer_brief(path: Path, learned: str) -> bool:
    current = path.read_text(encoding='utf-8')
    marker = '## Learned\n'
    maintenance = '\n## Brief maintenance\n'
    if marker not in current or maintenance not in current:
        raise CodexProviderError('Designer brief structure is invalid')
    prefix, remainder = current.split(marker, 1)
    current_learned, suffix = remainder.split(maintenance, 1)
    learned = learned.strip() or '- 追加の恒久知見なし。'
    if current_learned.strip() == learned:
        return False
    version = _designer_brief_version(current)
    archive = path.parent / 'archive'
    archive.mkdir(parents=True, exist_ok=True)
    archived = archive / f'designer-brief-v{version:03d}.md'
    if archived.exists():
        if archived.read_bytes() != path.read_bytes():
            raise CodexProviderError(f'Designer brief archive conflict: {archived}')
    else:
        shutil.copy2(path, archived)
    updated = prefix + marker + learned + maintenance + suffix
    updated = re.sub(r'^Version:\s*\d+\s*$', f'Version: {version + 1}', updated, count=1, flags=re.MULTILINE)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(updated, encoding='utf-8')
    temporary.replace(path)
    return True


def _read_state(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _write_state(path: Path, value: dict) -> None:
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    tmp.replace(path)


def _run(command: list[str], *, prompt: str, timeout: int, cwd: Path, surface_key: str | None = None) -> subprocess.CompletedProcess:
    try:
        env = _codex_env()
        if surface_key in CORE_STATELESS_ROLES:
            _, env, policy = prepare_core(surface_key)
            command = command_with_policy(command, policy)
        return subprocess.run(command, input=prompt, text=True, capture_output=True,
                              timeout=timeout, check=False, cwd=str(cwd), env=env)
    except (OSError, subprocess.TimeoutExpired, CodexEnvironmentError) as exc:
        raise CodexProviderError(f'Codex invocation failed: {type(exc).__name__}') from exc


def _session_file(thread_id: str) -> Path | None:
    root = (_active_codex_home() or (Path.home() / '.codex')) / 'sessions'
    files = list(root.glob(f'**/*{thread_id}*.jsonl'))
    return max(files, key=lambda path: path.stat().st_mtime) if files else None


def _latest_completed_turn_usage(thread_id: str) -> dict:
    path = _session_file(thread_id)
    if not path or not path.is_file():
        return {}
    previous = {key: 0 for key in (
        'input_tokens', 'cached_input_tokens', 'cache_write_input_tokens',
        'output_tokens', 'reasoning_output_tokens', 'total_tokens',
    )}
    active = None
    accumulated = None
    latest = {}
    try:
        lines = path.read_text(encoding='utf-8', errors='ignore').splitlines()
    except OSError:
        return {}
    for line in lines:
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        payload = row.get('payload') if isinstance(row, dict) else None
        payload = payload if isinstance(payload, dict) else {}
        if row.get('type') == 'event_msg' and payload.get('type') == 'task_started':
            active = payload.get('turn_id')
            accumulated = {key: 0 for key in previous}
        elif row.get('type') == 'event_msg' and payload.get('type') == 'token_count':
            info = payload.get('info') or {}
            raw = info.get('total_token_usage') if isinstance(info, dict) else None
            if not isinstance(raw, dict):
                continue
            current = {key: int(raw.get(key) or 0) for key in previous}
            if active:
                baseline = previous
                if any(current[key] < baseline[key] for key in previous):
                    baseline = {key: 0 for key in previous}
                if accumulated is None:
                    accumulated = {key: 0 for key in previous}
                accumulated = {
                    key: accumulated[key] + current[key] - baseline[key] for key in previous
                }
            previous = current
        elif row.get('type') == 'event_msg' and payload.get('type') in ('task_complete', 'turn_aborted'):
            if active and payload.get('turn_id') == active:
                if payload.get('type') == 'task_complete' and accumulated is not None:
                    latest = dict(accumulated)
                    latest['uncached_input_tokens'] = max(
                        0, latest['input_tokens'] - latest['cached_input_tokens']
                    )
                active = None
                accumulated = None
    return latest


def _turn_usage(payload: dict) -> dict:
    raw = payload.get('turn_token_usage') if isinstance(payload, dict) else None
    if not isinstance(raw, dict):
        return {}
    value = {key: int(raw.get(key) or 0) for key in (
        'input_tokens', 'cached_input_tokens', 'cache_write_input_tokens',
        'output_tokens', 'reasoning_output_tokens', 'total_tokens',
    )}
    value['uncached_input_tokens'] = max(0, value['input_tokens'] - value['cached_input_tokens'])
    return value


def _collect_queued_turn(thread_id: str, marker: str, *, timeout: int) -> tuple[str, dict]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        path = _session_file(thread_id)
        if path and path.is_file():
            active = False
            usage: dict = {}
            try:
                lines = path.read_text(encoding='utf-8', errors='ignore').splitlines()
            except OSError:
                lines = []
            for line in lines:
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                payload = row.get('payload') if isinstance(row, dict) else None
                payload = payload if isinstance(payload, dict) else {}
                if row.get('type') == 'response_item' and payload.get('type') == 'message' and payload.get('role') == 'user':
                    text = ''.join(item.get('text', '') for item in payload.get('content', []) if isinstance(item, dict))
                    active = marker in text
                    usage = {} if active else usage
                elif active and row.get('type') == 'token_usage_record':
                    current = _turn_usage(payload)
                    if current:
                        usage = current
                elif active and row.get('type') == 'event_msg' and payload.get('type') == 'task_complete':
                    final = payload.get('last_agent_message')
                    if not isinstance(final, str) or not final.strip():
                        raise CodexProviderError('queued Codex turn completed without final message')
                    return final.strip(), _latest_completed_turn_usage(thread_id) or usage
        time.sleep(0.5)
    raise CodexProviderError(f'queued Codex turn timed out after {timeout}s')


def _queue_turn(command: tuple[str, ...], model: str, thread_id: str, root: Path, prompt: str, *, timeout: int, effort: str) -> tuple[str, dict]:
    args = [*command, 'exec', 'resume', '--json', '--skip-git-repo-check',
            '--model', model, '--config', f'model_reasoning_effort={effort}', thread_id, '-']
    if _DESIGNER_ISOLATION_HOME.get() is not None:
        args = designer_command(args)
    try:
        completed = subprocess.run(args, input=prompt, text=True, capture_output=True,
                                   timeout=timeout, check=False, cwd=str(root), env=_codex_env())
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CodexProviderError(f'Codex resume invocation failed: {type(exc).__name__}') from exc
    if completed.returncode:
        diagnostic = (completed.stderr or completed.stdout or '').strip()[-1000:]
        if _DESIGNER_ISOLATION_HOME.get() is not None:
            # A desktop daemon queue is not an isolated Designer route.
            raise CodexProviderError('Isolated Designer resume failed: ' + (diagnostic or str(completed.returncode)))
        if 'already has an active writer' in diagnostic:
            marker = f'[SELLEMY-RUNTIME-{uuid.uuid4()}]'
            message = marker + '\n' + prompt
            queue_args = [*command, 'queue', '--remote', 'unix://', '--thread', thread_id, '--message', message,
                          '--model', model, '--config', f'model_reasoning_effort={effort}', '--cd', str(root)]
            try:
                queued = subprocess.run(queue_args, text=True, capture_output=True, timeout=30,
                                        check=False, cwd=str(root), env=_codex_env())
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise CodexProviderError(f'Codex queue invocation failed: {type(exc).__name__}') from exc
            if queued.returncode:
                queue_diagnostic = (queued.stderr or queued.stdout or '').strip()[-1000:]
                raise CodexProviderError(f'Codex queue failed: {queue_diagnostic or queued.returncode}')
            return _collect_queued_turn(thread_id, marker, timeout=timeout)
        raise CodexProviderError(f'Codex resume failed: {diagnostic or completed.returncode}')
    final = ''
    for line in completed.stdout.splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        item = row.get('item') if isinstance(row, dict) else None
        if row.get('type') == 'item.completed' and isinstance(item, dict) and item.get('type') == 'agent_message':
            text = item.get('text')
            if isinstance(text, str) and text.strip():
                final = text.strip()
    if not final:
        raise CodexProviderError('Codex resume completed without final agent message')
    return final, _latest_completed_turn_usage(thread_id) or _usage(completed.stdout)


def _json_object(text: str) -> dict:
    raw = text.strip()
    if raw.startswith('```') and raw.endswith('```'):
        raw = raw.split('\n', 1)[1].rsplit('```', 1)[0].strip()
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise CodexProviderError('Codex final response was not a JSON object') from exc
    if not isinstance(value, dict):
        raise CodexProviderError('Codex response must be an object')
    return value


def _validate_required_shape(value: object, schema: object, path: str = '$') -> None:
    if not isinstance(schema, dict):
        return
    expected = schema.get('type')
    if expected == 'object':
        if not isinstance(value, dict):
            raise CodexProviderError(f'Codex schema mismatch at {path}: object required')
        for key in schema.get('required', []):
            if key not in value:
                raise CodexProviderError(f'Codex schema mismatch at {path}: missing {key}')
        properties = schema.get('properties', {})
        for key, child in properties.items():
            if key in value:
                _validate_required_shape(value[key], child, path + '.' + key)
    elif expected == 'array':
        if not isinstance(value, list):
            raise CodexProviderError(f'Codex schema mismatch at {path}: array required')
        if isinstance(schema.get('minItems'), int) and len(value) < schema['minItems']:
            raise CodexProviderError(f'Codex schema mismatch at {path}: too few items')
        if isinstance(schema.get('maxItems'), int) and len(value) > schema['maxItems']:
            raise CodexProviderError(f'Codex schema mismatch at {path}: too many items')
        child = schema.get('items')
        for index, item in enumerate(value):
            _validate_required_shape(item, child, f'{path}[{index}]')
    elif expected == 'string' and not isinstance(value, str):
        raise CodexProviderError(f'Codex schema mismatch at {path}: string required')
    elif expected == 'boolean' and not isinstance(value, bool):
        raise CodexProviderError(f'Codex schema mismatch at {path}: boolean required')
    elif expected == 'integer' and (not isinstance(value, int) or isinstance(value, bool)):
        raise CodexProviderError(f'Codex schema mismatch at {path}: integer required')
    elif expected == 'number' and (not isinstance(value, (int, float)) or isinstance(value, bool)):
        raise CodexProviderError(f'Codex schema mismatch at {path}: number required')


def _parse_output(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError) as exc:
        raise CodexProviderError('Codex returned no valid JSON response') from exc
    if not isinstance(value, dict):
        raise CodexProviderError('Codex response must be an object')
    return value


def generate_isolated(command: tuple[str, ...], model: str, schema: dict, prompt: str, *,
                      timeout: int, root: Path, surface_key: str, stage: str = '',
                      usage_key: str = '') -> tuple[dict, dict]:
    """LINE-style stage execution: fresh, ephemeral thread with only the current Brief/task."""
    root = Path(root).resolve()
    from api_role_binding import require_codex_route
    require_codex_route(surface_key, stage)
    # The persistent Member binding identifies the authorized role, not the
    # transcript to resume. Every article/image still gets its own new session.
    binding = _member_binding(surface_key)
    _, brief_path = _runtime_paths(root, surface_key)
    _ensure_brief(brief_path, surface_key)
    bridge = _canon_bridge(root, surface_key)
    if not bridge.is_file():
        raise CodexProviderError('Sellemy Codex canon bootstrap is missing')
    from owner_brief_learning import load_brief_rules
    learned_stage = 'planning' if stage == 'planning' else 'writer'
    learned = load_brief_rules(learned_stage, root=root) if stage in ('planning', 'writer') else ''
    editorial_role = (root / 'config' / 'writer-editorial-role.md').read_text(encoding='utf-8') if stage == 'writer' else ''
    task = (('WRITER_ROLE:\n' + editorial_role + '\n\n') if editorial_role else '') + ('Execute independently. Do not inspect old sessions, past output, or unrelated files. '
            'Use only the supplied canonical bridge, stage Brief, accepted rules and current task. '
            'Do not call an API. Return exactly one JSON object.\nCANON_BRIDGE:\n' +
            bridge.read_text(encoding='utf-8') + '\nBRIEF:\n' + _stage_brief_text(brief_path, stage) +
            '\nACCEPTED_RULES:\n' + learned + '\nTASK:\n' + prompt +
            '\nOUTPUT_SCHEMA:\n' + json.dumps(_strict_schema(schema), ensure_ascii=False))
    effort = _required_effort(surface_key, 'planning' if surface_key == PLANNING_SURFACE else 'writer' if surface_key == 'bu-codex-sellemy-writer' else 'independent_review' if surface_key == 'bu-codex-sellemy-reviewer' else 'eyecatch', model)
    # Designer rollout is persisted only as an image generation audit receipt; it is
    # never resumed by a subsequent task, so previous images cannot accumulate.
    keep_rollout = surface_key == DESIGNER_SURFACE
    # Text-role jobs must not inherit user-wide MCP plugins. A failed Notion
    # OAuth initialization otherwise blocks Planning before generation starts.
    # Preserve Designer's image_gen availability by leaving its tool route alone.
    args = [*command, 'exec']
    if not keep_rollout:
        args += ['--ephemeral']
        if surface_key not in CORE_STATELESS_ROLES:
            args += ['--ignore-user-config', '--disable', 'plugins']
    args += ['--json', '--skip-git-repo-check', '--sandbox', 'read-only',
             '--model', model, '--config', f'model_reasoning_effort={effort}', '-']
    # The Planner's final response must be constrained at the CLI, not only
    # requested in prose. Keep other role invocations and provider policy exact.
    if surface_key == PLANNING_SURFACE and stage == 'planning':
        with tempfile.TemporaryDirectory(prefix='sellemy-planning-schema-') as directory:
            schema_path = Path(directory) / 'schema.json'
            schema_path.write_text(json.dumps(_strict_schema(schema),ensure_ascii=False),encoding='utf-8')
            args[-1:-1] = ['--output-schema',str(schema_path)]
            completed = _run(args, prompt=task, timeout=timeout, cwd=root, surface_key=surface_key)
    else:
        completed = _run(args, prompt=task, timeout=timeout, cwd=root, surface_key=surface_key)
    if completed.returncode:
        raise CodexProviderError('Isolated Codex execution failed: ' + (completed.stderr or completed.stdout)[-700:])
    final = ''
    usage = {}
    thread_id = None
    for line in completed.stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get('type') == 'thread.started':
            thread_id = event.get('thread_id')
        if event.get('type') == 'item.completed' and (event.get('item') or {}).get('type') == 'agent_message':
            final = (event['item'].get('text') or '')
        if event.get('type') == 'turn.completed':
            usage = event.get('usage') or {}
    if not final:
        raise CodexProviderError('Isolated Codex returned no final output')
    value = _json_object(final)
    _validate_required_shape(value, _strict_schema(schema))
    _append_usage(root, surface_key, stage=stage or 'generation', model=model,
                  session_id='', session_turn=1, usage=usage, operation_key=usage_key)
    if keep_rollout and not thread_id:
        raise CodexProviderError('Designer rollout lacks thread ID for image generation attestation')
    return value, {'surface': surface_key, 'session_id': thread_id,
                   'member_binding_revision': binding['binding_revision'],
                   'session_persisted': keep_rollout,
                   'reasoning_effort': effort, 'brief_path': str(brief_path), **usage}


def _generate_persistent_inner(command: tuple[str, ...], model: str, schema: dict, prompt: str, *,
                        timeout: int, root: Path, surface_key: str = 'bu-codex-sellemy',
                        max_turns: int | None = None, stage: str = '', usage_key: str = '') -> tuple[dict, dict]:
    """Generate on the Codex thread currently bound to a canonical BU-002 Member.

    Member canon is authoritative for thread identity. Local state only remembers the
    previous binding and turn count for production usage tracking. Brief maintenance
    never triggers a Codex turn.
    """
    if not command or not model:
        raise CodexProviderError('Codex command or model is missing')
    root = Path(root).resolve()
    state_path, brief_path = _runtime_paths(root, surface_key)
    _ensure_brief(brief_path, surface_key)
    binding = _member_binding(surface_key)
    session_id = binding['current_url']
    state = _read_state(state_path)
    context_rollback = {}
    if _context_rollback_due(root, surface_key, session_id):
        context_rollback = _rollback_context(
            command, model, root, surface_key, state_path, brief_path, timeout=timeout
        )
        binding = _member_binding(surface_key)
        session_id = binding['current_url']
        state = _read_state(state_path)
    context_rotation = {}
    if _context_rotation_due(root, surface_key, session_id):
        context_rotation = _rotate_context(
            command, model, root, surface_key, binding, state_path, brief_path, timeout=timeout
        )
        binding = _member_binding(surface_key)
        session_id = binding['current_url']
        state = _read_state(state_path)
    previous_session = state.get('session_id') if isinstance(state.get('session_id'), str) else None
    turns = int(state.get('turns') or 0) if previous_session == session_id else 0
    binding_changed = bool(previous_session and previous_session != session_id)
    canon_bridge = _canon_bridge(root, surface_key)
    if not canon_bridge.is_file():
        raise CodexProviderError('Sellemy Codex canon bootstrap is missing')
    strict_schema = _strict_schema(schema)
    task_prompt = (
        'You are executing as the canonical BU-002 Codex Member ' + surface_key + '. '
        'Before executing the task, read ' + str(canon_bridge) + ' and ' + str(brief_path.relative_to(root) if brief_path.is_relative_to(root) else brief_path) + '. '
        'The canon bootstrap is a non-canonical runtime bridge; its Authority order tells you what is authoritative. ' +
        ('Treat the Designer brief as compact non-canonical operational guidance; current Visual canon and current task input win. '
         if surface_key == DESIGNER_SURFACE else
         'Treat Fixed rules in the brief as mandatory and Learned as compact operational guidance. ') +
        'Do not edit either file during normal task turns.\n\n' + prompt +
        '\n\nYour final response MUST be one raw JSON object only, with no Markdown or commentary. OUTPUT_SCHEMA:\n' +
        json.dumps(strict_schema, ensure_ascii=False)
    )
    if _DESIGNER_ISOLATION_HOME.get() is not None:
        task_prompt = ('Execute the canonical BU-002 Designer role with the supplied Visual canon and Brief. '
                       'Do not edit files or inspect unrelated data. Use built-in image_gen. Output PNG directory: ' +
                       str(designer_home()/'generated_images') + '\nCANON_BRIDGE:\n' +
                       canon_bridge.read_text(encoding='utf-8') + '\nBRIEF:\n' +
                       brief_path.read_text(encoding='utf-8') + '\nTASK:\n' + prompt +
                       '\nReturn only the JSON object. OUTPUT_SCHEMA:\n' + json.dumps(strict_schema,ensure_ascii=False))
    effort = os.environ.get('SELLEMY_CODEX_REASONING_EFFORT', 'low').strip() or 'low'
    final, usage = _queue_turn(command, model, session_id, root, task_prompt, timeout=timeout, effort=effort)
    value = _json_object(final)
    _validate_required_shape(value, strict_schema)
    turns += 1
    _append_usage(root, surface_key, stage=stage or 'generation', model=model, session_id=session_id,
                  session_turn=turns, usage=usage, operation_key=usage_key)
    context_state = _observe_context_usage(root, surface_key, session_id, usage)
    control = _read_context_control(root)
    current_control = dict((control.get('surfaces') or {}).get(surface_key) or {})
    probation = int(current_control.get('probation_remaining') or 0)
    if probation > 0:
        current_control['probation_remaining'] = probation - 1
        control.setdefault('surfaces', {})[surface_key] = current_control
        _write_context_control(root, control)
        context_state = current_control
    _write_state(state_path, {
        'surface_key': surface_key, 'session_id': session_id, 'turns': turns,
        'model': model, 'brief_path': str(brief_path),
        'member_binding_revision': binding['binding_revision'],
    })
    return value, {
        'surface': surface_key, 'session_id': session_id, 'session_turn': turns,
        'member_binding_revision': binding['binding_revision'],
        'member_binding_changed': binding_changed, 'reasoning_effort': effort,
        'brief_refreshed': False, 'brief_path': str(brief_path),
        'context_rotation': context_rotation, 'context_rollback': context_rollback,
        'context_state': context_state, **usage,
    }



def generate_persistent(command: tuple[str, ...], model: str, schema: dict, prompt: str, *,
                        timeout: int, root: Path, surface_key: str = 'bu-codex-sellemy',
                        max_turns: int | None = None, stage: str = '', usage_key: str = '') -> tuple[dict, dict]:
    """Bind approved persistent Role invocations to isolated Role homes."""
    if surface_key == DESIGNER_SURFACE:
        try:
            with designer_lock():
                binding = _member_binding(surface_key)
                home = prepare_designer(binding['current_url'])
                token = _DESIGNER_ISOLATION_HOME.set(home)
                try:
                    return _generate_persistent_inner(command, model, schema, prompt, timeout=timeout,
                        root=root, surface_key=surface_key,max_turns=max_turns,stage=stage,usage_key=usage_key)
                finally:
                    _DESIGNER_ISOLATION_HOME.reset(token)
        except CodexEnvironmentError as exc:
            raise CodexProviderError(str(exc)) from exc
    if surface_key not in _SHORT_SURFACES and surface_key not in _PURPOSE_SURFACES:
        return _generate_persistent_inner(command, model, schema, prompt, timeout=timeout,
                                          root=root, surface_key=surface_key,
                                          max_turns=max_turns, stage=stage, usage_key=usage_key)
    binding = _member_binding(surface_key)
    if surface_key in _SHORT_SURFACES:
        home = _short_codex_home(Path(root).resolve(), surface_key, binding['current_url'])
        token = _SHORT_ISOLATION_HOME.set(home)
        try:
            return _generate_persistent_inner(command, model, schema, prompt, timeout=timeout,
                                              root=root, surface_key=surface_key,
                                              max_turns=max_turns, stage=stage, usage_key=usage_key)
        finally:
            _SHORT_ISOLATION_HOME.reset(token)
    if surface_key in _PURPOSE_SURFACES:
        home = _purpose_codex_home(Path(root).resolve(), surface_key, binding['current_url'])
        token = _PURPOSE_ISOLATION_HOME.set(home)
        try:
            return _generate_persistent_inner(command, model, schema, prompt, timeout=timeout,
                                              root=root, surface_key=surface_key,
                                              max_turns=max_turns, stage=stage, usage_key=usage_key)
        finally:
            _PURPOSE_ISOLATION_HOME.reset(token)
def generate(command: tuple[str, ...], model: str, schema: dict, prompt: str, *, timeout: int) -> dict:
    """Legacy stateless helper retained for tests/other callers."""
    if not command or not model:
        raise CodexProviderError('Codex command or model is missing')
    with tempfile.TemporaryDirectory(prefix='sellemy-codex-') as directory:
        schema_path = Path(directory) / 'schema.json'
        output_path = Path(directory) / 'response.json'
        schema_path.write_text(json.dumps(_strict_schema(schema), ensure_ascii=False), encoding='utf-8')
        args = [*command, 'exec', '--ephemeral', '--ignore-user-config', '--ignore-rules',
                '--sandbox', 'read-only', '--skip-git-repo-check', '--cd', directory,
                '--model', model, '--output-schema', str(schema_path),
                '--output-last-message', str(output_path), '-']
        completed = _run(args, prompt=prompt, timeout=timeout, cwd=Path(directory), surface_key=WRITER)
        if completed.returncode:
            raise CodexProviderError(f'Codex exited {completed.returncode}')
        return _parse_output(output_path)
