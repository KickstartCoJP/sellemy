"""One shared Designer environment for Core and Purpose, preserving the bound thread.

The shared Designer is retained across independent runtime launchers. This module
does not mutate desktop configuration, existing account tokens, Member binding,
source session/history, generated images, or any business Job. The first use
copies only the current, quiescent Designer thread to a private Role home.
"""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import plistlib
import shutil
import sqlite3
import tempfile
import uuid

from core_codex_environment import (_private, _auth_source, _auth_link,
    DISABLED, DENIED_ENV, command_with_policy, CodexEnvironmentError)

DESIGNER = 'bu-codex-sellemy-designer'


class DesignerEnvironmentError(CodexEnvironmentError):
    pass


def designer_home() -> Path:
    return Path.home() / '.local/share/kickstart-codex/BU-002/designer' / DESIGNER


def require_shared_source():
    """The only Designer executor is approved Core code; both callers use it."""
    production = Path('/Users/kickstart/sellemy-prod-growth-20261016')
    independent = Path('/Users/kickstart/sellemy-purpose-runtime')
    purpose = Path.home()/'Library/LaunchAgents/com.kickstart.sellemy-purpose-discovery.plist'
    if Path(__file__).resolve().parents[1] != production:
        raise DesignerEnvironmentError('Designer isolation requires approved shared production source')
    try:
        cfg = plistlib.loads(purpose.read_bytes())
    except (OSError, ValueError) as exc:
        raise DesignerEnvironmentError('Purpose launch configuration unavailable') from exc
    shared = (cfg.get('WorkingDirectory') == str(production) and
        cfg.get('ProgramArguments', [])[:2] == [str(production/'.venv/bin/python'),
                    str(production/'pipeline/purpose_regular_ops_tick.py')])
    legacy = (cfg.get('WorkingDirectory') == str(independent) and
        cfg.get('ProgramArguments', [])[:2] == ['/Users/kickstart/sellemy-growth-runtime/.venv/bin/python',
                    str(independent/'pipeline/purpose_regular_ops_tick.py')])
    if shared:
        return
    if legacy:
        import hashlib, json
        try:
            spec=json.loads((production/'ops/purpose-independent-designer-rollback.json').read_text())
            actual=hashlib.sha256((independent/'pipeline/purpose_auto_production.py').read_bytes()).hexdigest()
            if spec['target'] == 'pipeline/purpose_auto_production.py' and actual == spec['after_sha256']:
                return
            # A reviewed successor pins both existing Purpose entry files. The
            # original rollback digest remains accepted; neither branch relies
            # on a mutable local digest, a caller override, or relaxed matching.
            if _reviewed_independent_source_matches(production, independent, actual):
                return
        except (OSError,ValueError,KeyError,TypeError):
            pass
    raise DesignerEnvironmentError('Independent Purpose Designer bridge not installed at approved hash')


def _reviewed_independent_source_matches(production: Path, independent: Path, actual: str) -> bool:
    import hashlib
    import json

    # This manifest is part of the exact CEO-reviewed Core release, not the
    # writable independent Purpose runtime. Fail closed for missing/drifted bytes.
    expected_paths = {
        'pipeline/purpose_auto_production.py',
        'pipeline/purpose_regular_ops_tick.py',
    }
    try:
        manifest_path = production/'ops/purpose-designer-reviewed-independent-source.json'
        spec = json.loads(manifest_path.read_bytes())
        files = spec['files']
        if (spec.get('schema') != 'sellemy-purpose-designer-approved-source/v1'
                or set(files) != expected_paths
                or actual != files['pipeline/purpose_auto_production.py']):
            return False
        return all(
            isinstance(files[name], str)
            and len(files[name]) == 64
            and not (independent/name).is_symlink()
            and hashlib.sha256((independent/name).read_bytes()).hexdigest() == files[name]
            for name in sorted(expected_paths)
        )
    except (OSError, ValueError, KeyError, TypeError):
        return False


@contextmanager
def designer_lock():
    parent = _private(designer_home().parent)
    with (parent/'designer.lock').open('a+') as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield


def designer_env(home: Path, *, env=None) -> dict:
    if home != designer_home():
        raise DesignerEnvironmentError('Unexpected Designer Codex home')
    values = {k:v for k,v in (os.environ if env is None else env).items()
              if not k.startswith('CODEX_') and k not in DENIED_ENV}
    values.update(CODEX_HOME=str(home), CODEX_SQLITE_HOME=str(home))
    return values


def designer_command(command):
    # Preserve the built-in image tool; do not load desktop MCP/plugins/rules.
    flags=['--ignore-user-config','--ignore-rules',
           '-c','cli_auth_credentials_store="file"',
           '-c','web_search="disabled"','-c','mcp_servers={}',
           '-c','sandbox_mode="read-only"','-c','approval_policy="never"']
    for feature in DISABLED:
        flags.extend(('--disable',feature))
    for feature in ('skip_host_skill_discovery','code_mode_host','image_generation'):
        flags.extend(('--enable',feature))
    return command_with_policy(list(command),flags)


def _ro(path: Path):
    if not path.is_file():
        raise DesignerEnvironmentError('Required Codex session store unavailable')
    return sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=3)

def _thread_exists(home: Path, tid: str) -> bool:
    if not (home/'state_5.sqlite').is_file():
        return False
    with _ro(home/'state_5.sqlite') as conn:
        return bool(conn.execute('SELECT 1 FROM threads WHERE id=?', (tid,)).fetchone())

def _schema_copy(src, dst):
    # Copy schema and installed migration metadata, never unrelated data.
    for kind in ('table', 'index', 'trigger', 'view'):
        for (sql,) in src.execute(
            "SELECT sql FROM sqlite_master WHERE type=? AND sql IS NOT NULL AND name NOT LIKE 'sqlite_%' ORDER BY rowid", (kind,)
        ):
            dst.execute(sql)
    _copy_rows(src, dst, '_sqlx_migrations')
    for key in ('user_version', 'application_id'):
        dst.execute(f'PRAGMA {key}={int(src.execute(f"PRAGMA {key}").fetchone()[0])}')

def _copy_rows(src, dst, table: str, *, where='', values=(), transform=None):
    if not table.replace('_', '').isalnum():
        raise DesignerEnvironmentError('Invalid Codex session table')
    rows = src.execute(f'SELECT * FROM "{table}"' + (' WHERE ' + where if where else ''), values)
    names = [d[0] for d in rows.description]
    sql = f'INSERT INTO "{table}" (' + ','.join('"'+n+'"' for n in names) + ') VALUES (' + ','.join('?' for _ in names) + ')'
    count = 0
    for raw in rows:
        row = dict(zip(names, raw))
        if transform:
            transform(row)
        dst.execute(sql, tuple(row[n] for n in names))
        count += 1
    return count

def _table_names(conn):
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}

def _history_snapshot(conn, tid):
    return tuple(conn.execute(
        'SELECT count(*), coalesce(max(rollout_ordinal),-1) FROM thread_turns WHERE thread_id=?', (tid,)
    ).fetchone()) + tuple(conn.execute(
        'SELECT count(*), coalesce(max(updated_at_ordinal),-1) FROM thread_items WHERE thread_id=?', (tid,)
    ).fetchone())

def _import_thread(source: Path, temp: Path, final: Path, tid: str):
    """Read-only migration of one exact bound, quiescent, paginated thread."""
    try:
        if str(uuid.UUID(tid)) != tid:
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise DesignerEnvironmentError('Invalid canonical Codex thread ID') from None
    def active_writer():
        return any((source/'thread-writer-locks').glob(f'*{tid}*'))
    if active_writer():
        raise DesignerEnvironmentError('Existing bound Codex thread still has an active writer')
    with _ro(source/'state_5.sqlite') as st, _ro(source/'thread_history_1.sqlite') as hi:
        st.execute('BEGIN')
        hi.execute('BEGIN')
        row = st.execute('SELECT rollout_path, history_mode, archived, project_id, thread_section_id, attached_thread_parent_id, updated_at_ms FROM threads WHERE id=?',(tid,)).fetchone()
        if not row or row[1] != 'paginated' or row[2] or any(row[i] for i in (3,4,5)):
            raise DesignerEnvironmentError('Bound session cannot be safely transferred')
        for table in ('thread_dynamic_tools','thread_attachments'):
            if st.execute(f'SELECT 1 FROM {table} WHERE thread_id=? LIMIT 1',(tid,)).fetchone():
                raise DesignerEnvironmentError('Bound session has external tool or attachment dependencies')
        if st.execute('SELECT 1 FROM thread_spawn_edges WHERE parent_thread_id=? OR child_thread_id=? LIMIT 1',(tid,tid)).fetchone():
            raise DesignerEnvironmentError('Bound session has child or parent dependencies')
        if hi.execute("SELECT 1 FROM thread_turns WHERE thread_id=? AND status NOT IN ('completed','failed','interrupted','cancelled','canceled') LIMIT 1",(tid,)).fetchone():
            raise DesignerEnvironmentError('Existing bound Codex thread has an unfinished turn')
        old_rollout = Path(row[0])
        try:
            relative = old_rollout.relative_to(source/'sessions')
        except ValueError:
            raise DesignerEnvironmentError('Bound rollout is outside expected session store') from None
        if '..' in relative.parts or old_rollout.is_symlink():
            raise DesignerEnvironmentError('Unsafe bound rollout path')
        if not old_rollout.is_file():
            raise DesignerEnvironmentError('Existing Designer raw rollout is unavailable')
        stamp = old_rollout.stat()
        before_history = _history_snapshot(hi, tid)
        if not before_history[0]:
            raise DesignerEnvironmentError('Bound session history is empty')
        for src, name in ((st,'state_5.sqlite'), (hi,'thread_history_1.sqlite')):
            with sqlite3.connect(temp/name) as dst:
                _schema_copy(src,dst)
                if name == 'state_5.sqlite':
                    count = _copy_rows(src,dst,'threads',where='id=?',values=(tid,),
                        transform=lambda r:r.update(rollout_path=str(final/'sessions'/relative)))
                    if count != 1:
                        raise DesignerEnvironmentError('Bound session identity changed')
                    if 'thread_read_receipts' in _table_names(src):
                        _copy_rows(src,dst,'thread_read_receipts',where='thread_id=?',values=(tid,))
                else:
                    for table in ('thread_turns','thread_items','thread_history_projection_state','thread_realtime_items'):
                        if table in _table_names(src):
                            _copy_rows(src,dst,table,where='thread_id=?',values=(tid,))
                    if _history_snapshot(dst,tid) != before_history:
                        raise DesignerEnvironmentError('Bound session history transfer mismatch')
                if dst.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                    raise DesignerEnvironmentError('Isolated session database integrity failure')
                if dst.execute('PRAGMA foreign_key_check').fetchone():
                    raise DesignerEnvironmentError('Isolated session dependencies missing')
        target = temp/'sessions'/relative
        target.parent.mkdir(parents=True,exist_ok=True)
        shutil.copy2(old_rollout,target)
        target.chmod(0o600)
        after = old_rollout.stat()
        if (stamp.st_size,stamp.st_mtime_ns)!=(after.st_size,after.st_mtime_ns):
            raise DesignerEnvironmentError('Bound rollout changed during transfer')
        st.rollback()
        hi.rollback()
    with _ro(source/'state_5.sqlite') as st, _ro(source/'thread_history_1.sqlite') as hi:
        latest = st.execute('SELECT updated_at_ms FROM threads WHERE id=?',(tid,)).fetchone()
        if active_writer() or not latest or latest[0]!=row[6] or _history_snapshot(hi,tid)!=before_history:
            raise DesignerEnvironmentError('Bound session changed during transfer')


def prepare_designer(thread_id: str) -> Path:
    """Called only under the shared Designer role lock."""
    require_shared_source()
    home=designer_home()
    source_auth=_auth_source()
    parent=_private(home.parent)
    if not home.exists():
        temp=Path(tempfile.mkdtemp(prefix='.designer-home-',dir=parent))
        try:
            _auth_link(temp,source_auth)
            _import_thread(Path.home()/'.codex',temp,home,thread_id)
            temp.rename(home)
        finally:
            if temp.exists():
                shutil.rmtree(temp)
    _private(home)
    _auth_link(home,source_auth)
    if not _thread_exists(home,thread_id):
        # Never bring a second desktop session into an already cut-over home.
        raise DesignerEnvironmentError('Canonical Designer thread missing from isolated home')
    return home
