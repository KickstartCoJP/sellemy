from __future__ import annotations

import json
import hashlib
import os
import re
import shutil
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
STATE_ROOT = Path(os.environ.get(
    'SELLEMY_GROWTH_RECOVERY_ROOT',
    str(Path.home() / 'Library/Application Support/Sellemy/growth-recovery'),
)).expanduser()
JOBS_ROOT = STATE_ROOT / 'jobs'
EVENTS_PATH = STATE_ROOT / 'events.jsonl'
EXECUTION_EVENTS_PATH = STATE_ROOT / 'execution-events.jsonl'

TERMINAL_STATUSES = {'PUBLISHED', 'DISCARDED', 'FAILED', 'RETIRED'}
RETRYABLE_STAGES = {'PLANNING_PENDING', 'WRITER_PENDING', 'QA_FAILED', 'EYECATCH_PENDING', 'PUBLISH_PENDING', 'CEO_EDIT_QA_PENDING'}
WRITER_MAX_ATTEMPTS = int(os.environ.get('SELLEMY_WRITER_MAX_ATTEMPTS_PER_SLUG', '10'))
_PARALLEL_PRODUCT_ATTEMPT = None


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None = None) -> str:
    return (value or utcnow()).isoformat()


def _atomic_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=path.parent, prefix='.' + path.name + '.', delete=False) as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write('\n')
        handle.flush()
        os.fsync(handle.fileno())
        temporary = Path(handle.name)
    os.replace(temporary, path)


def _append_jsonl(path: Path, value: dict) -> None:
    import fcntl
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+b') as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            # A killed process can leave only the final JSON record partly
            # written. Preserve all complete records; repair that tail before
            # appending another event under the same file lock.
            handle.seek(0,os.SEEK_END)
            end=handle.tell()
            if end:
                handle.seek(end-1)
                if handle.read(1)!=b'\n':
                    pos=end
                    boundary=0
                    while pos:
                        begin=max(0,pos-4096)
                        handle.seek(begin)
                        block=handle.read(pos-begin)
                        index=block.rfind(b'\n')
                        if index>=0:
                            boundary=begin+index+1
                            break
                        pos=begin
                    handle.seek(boundary)
                    tail=handle.read(end-boundary)
                    try:
                        valid=isinstance(json.loads(tail),dict)
                    except (ValueError,UnicodeError):
                        valid=False
                    if valid:
                        handle.write(b'\n')
                    else:
                        handle.truncate(boundary)
            handle.write((json.dumps(value, ensure_ascii=False, sort_keys=True)+'\n').encode('utf-8'))
            handle.flush()
            os.fsync(handle.fileno())
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def job_dir(slug: str) -> Path:
    return JOBS_ROOT / slug


def state_path(slug: str) -> Path:
    return job_dir(slug) / 'state.json'


def load_job(slug: str) -> dict:
    path = state_path(slug)
    if not path.is_file():
        raise FileNotFoundError(f'recovery job not found: {slug}')
    return json.loads(path.read_text(encoding='utf-8'))


def _save_state(state: dict, *, event: str, detail: dict | None = None) -> dict:
    state = dict(state)
    if state.get('parallel_product_attempt')!=_PARALLEL_PRODUCT_ATTEMPT:
        state.pop('parallel_product_attempt',None)
    state['updated_at'] = _iso()
    slug = state['slug']
    _atomic_json(state_path(slug), state)
    event_row = {
        'at': state['updated_at'], 'slug': slug, 'event': event,
        'status': state.get('status'), 'current_stage': state.get('current_stage'),
        'detail': detail or {},
    }
    _append_jsonl(job_dir(slug) / 'history.jsonl', event_row)
    _append_jsonl(EVENTS_PATH, event_row)
    return state


def write_artifact(slug: str, name: str, value: Any) -> Path:
    path = job_dir(slug) / name
    if isinstance(value, (dict, list)):
        _atomic_json(path, value)
    elif isinstance(value, bytes):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(str(value), encoding='utf-8')
    return path


def read_artifact(slug: str, name: str, default: Any = None) -> Any:
    path = job_dir(slug) / name
    if not path.is_file():
        return default
    if path.suffix == '.json':
        try:
            return json.loads(path.read_text(encoding='utf-8'))
        except json.JSONDecodeError:
            return default
    return path.read_bytes()


def product_search_progress(slug):
    # Distinguish a missing checkpoint from a present, damaged one.
    value=read_artifact(slug,'product-search-progress.json',None)
    return {} if value is None and not (job_dir(slug)/'product-search-progress.json').exists() else value


def create_job(*, topic: dict, evidence: dict, selection: dict, planning_provider: dict | None,
               viability_probes: list[dict], source: str = 'runtime',
               save_planning_provider: bool = True, admission: dict | None = None) -> dict:
    slug = str(topic['slug'])
    if state_path(slug).is_file():
        return load_job(slug)
    now = _iso()
    state = {
        'schema_version': 1,
        'slug': slug,
        'category': topic['category'],
        'status': 'ACTIVE',
        'current_stage': 'WRITER_PENDING',
        'created_at': now,
        'updated_at': now,
        'next_retry_at': now,
        'retry_count_by_stage': {'writer': 0, 'eyecatch': 0, 'publish': 0},
        'role_returns': {'planning': 0, 'writer': 0, 'designer': 0},
        'runtime_retries': {'planning': 0, 'writer': 0, 'designer': 0, 'publish': 0},
        'last_failure_class': None,
        'last_failure_code': None,
        'last_failure_reason': None,
        'discard_reason': None,
        'published_commit': None,
        'source': source,
        'writer_session_id': None,
        'designer_session_id': None,
        'writer_turn_ids': [],
        'designer_turn_ids': [],
    }
    write_artifact(slug, 'topic.json', topic)
    write_artifact(slug, 'evidence.json', evidence)
    write_artifact(slug, 'selection.json', selection)
    if save_planning_provider:
        write_artifact(slug, 'planning-provider.json', planning_provider or {})
    write_artifact(slug, 'viability-probes.json', viability_probes)
    if admission and admission.get('allowed'):
        write_artifact(slug,'scheduled-admission.json',admission.get('receipt') or {})
    return _save_state(state, event='JOB_CREATED', detail={'source': source})


def _hold_invalid_state(directory: Path, raw: bytes | None, reason: str) -> dict:
    """Preserve the unreadable checkpoint and keep the affected job non-runnable.

    Do not silently drop a damaged job or re-create it as a fresh article.
    The existing job directory remains the sole recovery authority.
    """
    backup = None
    if raw is not None:
        digest = hashlib.sha256(raw).hexdigest()
        backup = directory / f'state.invalid.{digest[:16]}.bin'
        if not backup.exists():
            _atomic_bytes(backup, raw)
    topic = read_artifact(directory.name, 'topic.json', {})
    category = topic.get('category') if isinstance(topic, dict) else None
    state = {
        'schema_version': 1, 'slug': directory.name, 'category': category,
        'status': 'ACTIVE', 'current_stage': 'STATE_HOLD',
        'created_at': _iso(), 'updated_at': _iso(), 'next_retry_at': None,
        'last_failure_class': 'runtime_infrastructure',
        'last_failure_code': 'STATE_CHECKPOINT_INVALID',
        'last_failure_reason': reason,
        'invalid_state_backup': str(backup) if backup else None,
        'invalid_state_sha256': hashlib.sha256(raw).hexdigest() if raw is not None else None,
    }
    return _save_state(state, event='STATE_CHECKPOINT_INVALID_HOLD', detail={
        'reason': reason, 'backup': str(backup) if backup else None,
    })


def _atomic_bytes(path: Path, value: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile('wb', dir=path.parent, prefix='.' + path.name + '.', delete=False) as handle:
        handle.write(value)
        handle.flush()
        os.fsync(handle.fileno())
        temporary = Path(handle.name)
    os.replace(temporary, path)


def all_jobs() -> list[dict]:
    if not JOBS_ROOT.is_dir():
        return []
    rows = []
    for directory in sorted(path for path in JOBS_ROOT.iterdir() if path.is_dir()):
        state_file = directory / 'state.json'
        if not state_file.is_file() and not any(directory.iterdir()):
            continue
        raw = state_file.read_bytes() if state_file.is_file() else None
        try:
            row = json.loads(raw) if raw is not None else None
            if (not isinstance(row, dict) or row.get('schema_version') != 1
                    or row.get('slug') != directory.name
                    or row.get('status') not in {'ACTIVE', *TERMINAL_STATUSES}
                    or not isinstance(row.get('current_stage'), str)
                    or not row['current_stage']
                    or not all(isinstance(row.get(name), str) and row[name]
                               for name in ('created_at', 'updated_at'))
                    or not isinstance(row.get('next_retry_at'), (str, type(None)))):
                raise ValueError('wrong type, identity, or state fields')
            if row['status'] == 'ACTIVE':
                due = row.get('next_retry_at')
                if due is not None and datetime.fromisoformat(due).utcoffset() is None:
                    raise ValueError('retry timestamp requires timezone')
                retry = row.get('provider_retry')
                if retry is not None and (not isinstance(retry, dict) or
                        (retry and (not isinstance(retry.get('role'), str) or not retry['role']))):
                    raise ValueError('invalid provider retry checkpoint')
        except (ValueError, UnicodeDecodeError, TypeError) as exc:
            row = _hold_invalid_state(directory, raw, f'{type(exc).__name__}: {exc}')
        rows.append(row)
    return rows



def reopen_product_failed_for_reselection(slug: str) -> dict:
    """Reopen a historical product-only failure under the new batch policy.

    Preserve original evidence, history and job identity. Discarded or published
    work must never be silently reopened.
    """
    state = load_job(slug)
    if (state.get('status'), state.get('current_stage')) != ('FAILED', 'PRODUCT_FAILED'):
        raise ValueError('only FAILED PRODUCT_FAILED jobs may be reopened')
    if not read_artifact(slug, 'topic.json') or not read_artifact(slug, 'evidence.json'):
        raise ValueError('cannot resume a job without topic and evidence')
    state['status'] = 'ACTIVE'
    state['current_stage'] = 'WRITER_PENDING'
    state['next_retry_at'] = _iso()
    ng = dict(state.get('quality_ng_by_gate') or {})
    ng['product'] = 0
    state['quality_ng_by_gate'] = ng
    state['reselection_batch_policy'] = 'initial_18_plus_9_batches'
    return _save_state(state, event='REOPENED_FOR_BATCH_RESELECTION',
                       detail={'previous_quality_ng': 3, 'policy': state['reselection_batch_policy']})


def recover_legacy_failed_jobs() -> list[str]:
    """Automatically replace pre-axis-selection work with fresh Planning.

    A legacy job cannot satisfy current 3-axis QA by rewriting alone.
    """
    recovered = []
    for row in all_jobs():
        if row.get('status') not in {'ACTIVE', 'FAILED'} or row.get('current_stage') in {'STATE_HOLD', 'CHAT_REVIEW_PENDING', 'COO_REVIEW_PENDING', 'EYECATCH_PENDING', 'PUBLISH_PENDING', 'CEO_EDIT_QA_PENDING'}:
            continue
        # Approved legacy published articles are being repaired using their
        # original evidence and current independent QA; never discard this
        # explicitly admitted repair solely for pre-axis Planning metadata.
        if row.get('provider_retry') or row.get('source') == 'legacy_repair' or row.get('published_commit'):
            # A live published article cannot be discarded by legacy schema migration.
            continue
        # A current candidate-first grouping hold deliberately has no
        # completed axis selection. It is not pre-axis legacy work. Keep the
        # exact blocked receipt and checkpoint rather than silently discarding
        # it in the legacy migration scan.
        if (row.get('source') == 'runtime' and row.get('status') == 'ACTIVE'
                and row.get('current_stage') == 'PRODUCT_HOLD'
                and row.get('last_failure_code') == 'PLANNER_GROUPING_NOT_READY'):
            # A damaged hold receipt is also not evidence of legacy
            # selection. Only the separate strict recovery gate may resume it.
            continue
        selection = read_artifact(row['slug'], 'selection.json', {}) or {}
        if row.get('source')=='runtime' and row.get('status')=='ACTIVE' and row.get('current_stage') in {'WRITER_PENDING','QA_FAILED'}:
            topic=read_artifact(row['slug'],'topic.json',{}) or {}
            progress=product_search_progress(row['slug'])
            evidence=read_artifact(row['slug'],'evidence.json',{}) or {}
            if topic.get('candidate_first') is True and (not isinstance(progress,dict) or 'commit_pending' in progress or progress.get('fresh_in_progress') or not isinstance(evidence,dict) or not evidence.get('products')):
                continue
        axes=selection.get('axes') or []
        flat=(selection.get('method')=='candidate_first_v1' and selection.get('grouping_mode')=='standard'
              and len(axes)==1 and axes[0].get('axis_id')=='popular' and len(axes[0].get('products') or [])==6)
        if len(axes) != 3 and not flat:
            write_artifact(row['slug'], 'planning-restart-required.json', {
                'reason': 'legacy selection lacks 3 axis groups',
                'previous_stage': row.get('current_stage'),
                'topic': read_artifact(row['slug'], 'topic.json', {}),
            })
            discard(row['slug'], 'Superseded by current three-axis Planning specification')
            recovered.append(row['slug'])
        elif row.get('status') == 'FAILED':
            # A terminal quality failure requires verified owner remediation;
            # never silently reopen it on the scheduler's next tick.
            continue
    return recovered


# Provider capacity/authentication failures are operational interruptions.
# Use existing job checkpoints and retry timestamps, not a second queue.
PROVIDER_RETRY_DELAY = timedelta(minutes=5)


def provider_unavailable(reason: object) -> bool:
    text = str(reason).lower()
    return any(x in text for x in (
        'your workspace is out of credits', 'out of credits', 'usage limit reached',
        'usage limit exceeded', 'you have hit your usage limit', 'you have reached your usage limit',
        'rate limit exceeded', 'rate limit reached', 'insufficient_quota',
        'selected model is at capacity', 'transport channel closed, when authrequired(authrequirederror',
        'openai api key unavailable', 'api key missing', 'authentication required',
        'authentication failed', 'invalid api key', 'token expired', 'unauthorized',
        'connection refused', 'connection reset', 'websocket closed', 'stream disconnected',
    ))


def _legacy_amazon_item_asin(reason: object) -> str | None:
    # The live state before this change has no scope field. Recognize only
    # the exact prior item-source messages, not arbitrary ASIN mentions.
    match = re.fullmatch(
        r'(?:SourceTemporarilyUnavailable: )?mandatory Amazon '
        r'(?:item redirected to unavailable source|item browser unavailable|'
        r'review-status source unavailable|item response incomplete) for ([A-Z0-9]{10})',
        str(reason))
    return match.group(1) if match else None


def _item_retry_asin(row: dict) -> str | None:
    retry = row.get('provider_retry') or {}
    if (row.get('source') != 'runtime' or row.get('published_commit')
            or retry.get('role') != 'product' or not retry.get('failed_at')):
        return None
    if retry.get('scope') == 'item':
        asin = retry.get('asin')
        return asin if isinstance(asin, str) and re.fullmatch(r'[A-Z0-9]{10}', asin) else None
    if retry.get('scope') is None:
        return _legacy_amazon_item_asin(row.get('last_failure_reason'))
    return None


def _source_error_asin(error: BaseException) -> str | None:
    from product_sources import SourceTemporarilyUnavailable
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if isinstance(error, SourceTemporarilyUnavailable):
            return error.asin or _legacy_amazon_item_asin(error)
        error = error.__cause__
    return None


def defer_provider(slug: str, *, role: str, reason: str, item_asin: str | None = None) -> dict:
    state = load_job(slug)
    if state.get('status') != 'ACTIVE':
        raise ValueError('provider interruption cannot reopen terminal job')
    now = utcnow()
    state['provider_retry'] = {'role': role, 'failed_at': _iso(now)}
    if role == 'product' and state.get('source') == 'runtime' and not state.get('published_commit'):
        asin = item_asin or _legacy_amazon_item_asin(reason)
        if isinstance(asin, str) and re.fullmatch(r'[A-Z0-9]{10}', asin):
            state['provider_retry'].update(scope='item', asin=asin)
    state['next_retry_at'] = _iso(now + PROVIDER_RETRY_DELAY)
    state['last_failure_class'] = 'runtime_infrastructure'
    state['last_failure_code'] = 'PROVIDER_TEMPORARILY_UNAVAILABLE'
    state['last_failure_reason'] = reason[:2000]
    retries = dict(state.get('runtime_retries') or {})
    retries[role] = int(retries.get(role) or 0) + 1
    state['runtime_retries'] = retries
    saved=_save_state(state,event='PROVIDER_RETRY_DEFERRED',detail={
        'role':role,'next_retry_at':state['next_retry_at'],'reason':reason[:500],
        'scope':state['provider_retry'].get('scope','role'),
        'asin':state['provider_retry'].get('asin')})
    record_execution(slug=slug,role=role,event_type='runtime_retry',stage=role,
                     failure_class='runtime_infrastructure')
    return saved


# Ordinary production has one failure owner. The stage declares a validated
# domain outcome explicitly (mark_failure / Product return / hold); every
# otherwise unhandled exception is an execution error, never an implicit NG.
class NoFreshTheme(RuntimeError):
    """No unattempted business theme exists in the selected candidate set."""


ROLE_FAILURE_ROUTES = {
    'planning':'planning', 'fresh_create':'product', 'planning_commit':'planning',
    'ceo_replan':'planning', 'product':'product', 'writer':'writer',
    'review_reset':'writer', 'reviewer':'reviewer', 'designer':'designer',
    'inspect':'product',
}


def role_job_identity(operation, slug='', request=None):
    if operation=='fresh_create' and not slug:
        candidates=(request or {}).get('candidates') or []
        if candidates and isinstance(candidates[0],dict):
            slug=candidates[0].get('slug') or ''
    if slug and (not isinstance(slug,str) or '/' in slug or slug.startswith('.')):
        raise ValueError('invalid role job identity')
    return slug


def role_failure_snapshot(slug):
    if not slug or not state_path(slug).is_file():
        return None
    state=load_job(slug)
    history=job_dir(slug)/'history.jsonl'
    state['_failure_boundary_history_bytes']=history.stat().st_size if history.is_file() else 0
    return state


def _failure_role(operation, state, error=None):
    role=ROLE_FAILURE_ROUTES[operation]
    if state and operation in {'product','fresh_create','inspect','designer'}:
        # Checkpoints, not error message strings, determine the causal stage.
        # A past retry flag must not override a newly completed stage.
        slug=state['slug']
        if operation=='designer':
            return 'reviewer' if pending_eyecatch_visual(slug) else 'designer'
        # Exact replacement planning may not use a fresh-pool checkpoint.
        cause=error
        while cause is not None:
            from planning_runtime import PlanningError
            if isinstance(cause,PlanningError):
                return 'planning'
            cause=cause.__cause__
        progress=product_search_progress(slug)
        if not isinstance(progress,dict) or 'commit_pending' in progress:
            return 'product'
        if progress.get('resume_stage')=='planner':
            return 'planning'
        if operation=='inspect':
            return _retry_role({**state,'provider_retry':None}) or role
    return role


def _unbound_role_wait(role, reason):
    # The initial Planner has no article identity yet. Use the existing
    # execution-event stream, not a synthetic article, new queue or scheduler.
    now=utcnow()
    due=provider_wait_deadlines([]).get(role)
    if due is not None and due>now:
        return {'role':role,'next_retry_at':_iso(due),'unbound':True}
    due=now+PROVIDER_RETRY_DELAY
    _append_jsonl(EXECUTION_EVENTS_PATH,{
        'at':_iso(now),'slug':'','role':role,'stage':role,'event_type':'runtime_retry',
        'failure_class':'runtime_infrastructure','unbound_role_retry':True,
        'next_retry_at':_iso(due),'reason':str(reason)[:2000]})
    return {'role':role,'next_retry_at':_iso(due),'unbound':True}


def handle_role_failure(operation, slug, error, *, before=None, process_interrupted=False):
    """Shared failure disposition for the owning process and interrupted child.

    A recorded domain result or completed transition takes precedence. An
    exception without a committed result is not evidence of defective content.
    """
    if operation not in ROLE_FAILURE_ROUTES or isinstance(error,NoFreshTheme):
        return None
    from candidate_first import GroupingBlocked
    if isinstance(error, GroupingBlocked):
        return None  # semantic no-plan: no provider throttle or identical retry
    if operation=='fresh_create':
        from product_selection import ProductSelectionError
        if isinstance(error,ProductSelectionError):
            return None
    recovered=recover_quality_transition()
    if recovered and recovered.get('slug')==slug:
        return {'recorded':True,'stage':recovered['current_stage']}
    state=role_failure_snapshot(slug)
    if state and state.get('source')!='runtime' and not (process_interrupted and operation=='product'):
        return None  # keep historical content-recovery contracts unchanged
    if state is None:
        if operation in {'planning','fresh_create'}:
            return _unbound_role_wait(ROLE_FAILURE_ROUTES[operation],str(error))
        return None
    if state.get('status')!='ACTIVE' or state.get('current_stage') not in RETRYABLE_STAGES-{'PUBLISH_PENDING','CEO_EDIT_QA_PENDING'}:
        return {'recorded':True,'stage':state.get('current_stage')}
    # Explicit quality/evidence decisions and cooldowns are already committed
    # by their owners. Never count or extend a second time in the outer layer.
    if before is not None:
        for key in ('runtime_retries','quality_ng_by_gate','retry_count_by_stage','role_returns'):
            current=state.get(key) or {}
            prior=before.get(key) or {}
            if any(int(value or 0)>int(prior.get(name) or 0) for name,value in current.items()):
                return {'recorded':True,'stage':state.get('current_stage')}
        retry=state.get('provider_retry')
        if retry and (retry!=before.get('provider_retry') or state.get('next_retry_at')!=before.get('next_retry_at')):
            return {'recorded':True,'stage':state.get('current_stage')}
    retry=state.get('provider_retry') or {}
    if retry and state.get('next_retry_at'):
        try:
            if datetime.fromisoformat(state['next_retry_at'])>utcnow():
                return {'recorded':True,'stage':state.get('current_stage')}
        except (TypeError,ValueError):
            pass
    # A completed explicit domain transition is not a technical failure.
    if before is not None:
        path=job_dir(slug)/'history.jsonl'
        if path.is_file():
            with path.open('rb') as handle:
                handle.seek(before.get('_failure_boundary_history_bytes',0))
                for line in handle:
                    try:
                        event=json.loads(line)
                    except (ValueError,UnicodeError):
                        continue
                    if event.get('event') in {
                        'PRODUCT_VERIFICATION_REQUESTED','PRODUCT_IMAGE_REPAIR_REQUIRED',
                        'PRODUCT_IMAGE_AUDIT_RETURN','PRODUCT_SAFETY_RESELECTION_REQUIRED',
                        'WRITER_PRODUCT_CHECK_REQUESTED','PRODUCT_IMAGE_RESELECTION_REQUIRED',
                    }:
                        return {'recorded':True,'stage':state.get('current_stage')}
    role=_failure_role(operation,state,error)
    item_asin = _source_error_asin(error) if role == 'product' else None
    updated=defer_provider(slug,role=role,reason=f'{type(error).__name__}: {error}',item_asin=item_asin)
    return {'role':role,'next_retry_at':updated['next_retry_at']}


def ordinary_role_boundary(operation):
    """Apply the same disposition to direct role calls and subprocess dispatch."""
    from functools import wraps
    def decorate(fn):
        @wraps(fn)
        def run(slug,*args,**kwargs):
            recovered=recover_quality_transition()
            if recovered and recovered.get('slug')==slug:
                raise RuntimeError('previous quality disposition recovered; inspect current stage')
            before=role_failure_snapshot(slug)
            try:
                return fn(slug,*args,**kwargs)
            except Exception as exc:
                if before and before.get('source')=='runtime':
                    handle_role_failure(operation,slug,exc,before=before)
                raise
        return run
    return decorate


def recover_provider_holds() -> list[str]:
    """Reopen only confirmed old provider-interrupted Planning holds."""
    recovered = []
    for state in all_jobs():
        if state.get('status') != 'ACTIVE' or state.get('current_stage') != 'PLANNING_HOLD':
            continue
        slug = state['slug']
        if state.get('source') == 'legacy_repair' and state.get('published_commit'):
            marker = read_artifact(slug, 'legacy-repair.json', {}) or {}
            blocker = read_artifact(slug, 'legacy-planning-blocker.json', {}) or {}
            reason = blocker.get('reason', '')
            if marker.get('phase') != 'planning_required' or not provider_unavailable(reason):
                continue
        elif state.get('source') == 'runtime' and not state.get('published_commit'):
            marker = read_artifact(slug, 'planning-restart-required.json', {}) or {}
            decision = read_artifact(slug, 'ceo-review-decision.json', {}) or {}
            reason = marker.get('last_error', '')
            if (marker.get('required_stage') != 'PLANNING' or marker.get('retain_slug') != slug
                or marker.get('retain_category') != state.get('category') or not marker.get('product_theme')
                or decision.get('decision') != '差戻し' or not provider_unavailable(reason)):
                continue
            write_artifact(slug, 'planning-restart-required.json', {**marker, 'attempted': False})
        else:
            continue
        # The failure record remains intact; only its incorrect permanent hold
        # is corrected. Do not clear quality counters or approvals.
        state.update(current_stage='PLANNING_PENDING', next_retry_at=_iso(),
                     last_failure_class='runtime_infrastructure',
                     last_failure_code='PROVIDER_HOLD_RECOVERED', last_failure_reason=reason[:2000])
        state.pop('provider_retry', None)
        _save_state(state, event='PROVIDER_HOLD_RECOVERED', detail={'reason': reason[:500]})
        recovered.append(slug)
    return recovered


def reviewer_resume(slug):
    from comparison_acceptance import digest,evidence_content
    feedback=read_artifact(slug,'gate-feedback.json',{}) or {}
    if not isinstance(feedback,dict) or 'writer_pending_commit' in feedback:
        return None
    marker=feedback.get('review_resume') or {}
    if not isinstance(marker,dict):
        return None
    payload=read_artifact(slug,'payload.json',{}) or {}
    evidence=read_artifact(slug,'evidence.json',{}) or {}
    return (marker if isinstance(payload,dict) and isinstance(evidence,dict) and payload and marker.get('payload_sha256')==digest(payload)
            and marker.get('evidence_sha256')==digest(evidence_content(evidence))
            and read_artifact(slug,'editorial-plan.json',{}) else None)


def pending_eyecatch_visual(slug):
    """A completed generation awaiting its existing independent image QA."""
    from comparison_acceptance import digest,evidence_content
    receipt=read_artifact(slug,'eyecatch-receipt.json',{}) or {}
    if not isinstance(receipt,dict):
        return None
    visual=receipt.get('visual_qa') or {}
    if not isinstance(visual,dict):
        return None
    if receipt.get('pending_visual_qa') is not True and not (
            visual.get('verdict')=='PASS' and visual.get('image_sha256')==receipt.get('image_sha256')):
        return None
    payload=read_artifact(slug,'payload.json',{}) or {}
    evidence=read_artifact(slug,'evidence.json',{}) or {}
    image=job_dir(slug)/'eyecatch.png'
    if not isinstance(payload,dict) or not isinstance(evidence,dict) or not payload or not evidence or not image.is_file():
        return None
    if (receipt.get('payload_sha256')!=digest(payload)
            or receipt.get('evidence_sha256')!=digest(evidence_content(evidence))
            or receipt.get('image_sha256')!=hashlib.sha256(image.read_bytes()).hexdigest()
            or (receipt.get('width'),receipt.get('height'))!=(1536,1024)):
        return None
    return receipt


def checkpoint_eyecatch_visual(slug,receipt,image_path,payload,evidence):
    from comparison_acceptance import digest,evidence_content
    from PIL import Image
    raw=image_path.read_bytes()
    if receipt.get('image_sha256')!=hashlib.sha256(raw).hexdigest():
        raise RuntimeError('generated image output receipt hash mismatch')
    with Image.open(image_path) as image:
        if image.size!=(1536,1024):
            raise RuntimeError('generated image output dimensions mismatch')
        image.verify()
    if (receipt.get('width'),receipt.get('height'))!=(1536,1024):
        raise RuntimeError('generated image output receipt dimensions mismatch')
    pending={**receipt,'pending_visual_qa':True,'payload_sha256':digest(payload),
             'evidence_sha256':digest(evidence_content(evidence))}
    _atomic_bytes(job_dir(slug)/'eyecatch.png',raw)
    write_artifact(slug,'eyecatch-receipt.json',pending)
    return pending


def _completed_writer_handoff(row):
    return (row.get('source')=='runtime'
            and row.get('current_stage') in {'WRITER_PENDING','QA_FAILED'}
            and (row.get('provider_retry') or {}).get('role')=='writer'
            and bool(reviewer_resume(row['slug'])))


def complete_writer_handoff(slug):
    state=load_job(slug)
    if _completed_writer_handoff(state):
        state.pop('provider_retry',None)
        state['next_retry_at']=_iso()
        for key in ('last_failure_class','last_failure_code','last_failure_reason'):
            state[key]=None
        return _save_state(state,event='WRITER_OUTPUT_COMMITTED')
    return state


def _retry_role(row: dict) -> str | None:
    retry = row.get('provider_retry') or {}
    if retry.get('role') and not _completed_writer_handoff(row):
        return retry['role']
    stage = row.get('current_stage')
    if stage in ('PLANNING_PENDING', 'PLANNING_HOLD'):
        return 'planning'
    if stage == 'EYECATCH_PENDING':
        if row.get('source')=='runtime' and pending_eyecatch_visual(row['slug']):
            return 'reviewer'
        return 'designer'
    if stage == 'QA_FAILED' and row.get('legacy_writer_recovery_sha256'):
        return 'reviewer'
    if stage in ('WRITER_PENDING', 'QA_FAILED'):
        if row.get('source')=='runtime':
            progress=product_search_progress(row['slug'])
            if not isinstance(progress,dict) or 'commit_pending' in progress:
                return 'product'
            if progress.get('fresh_in_progress') and progress.get('resume_stage')=='planner':
                return 'planning'
        blocker = read_artifact(row['slug'], 'product-blocker.json', {}) or {}
        if not isinstance(blocker,dict) or blocker.get('needs_product_reselection'):
            return 'product'
        if row.get('source')=='runtime' and os.environ.get('SELLEMY_REQUIRE_PRODUCT_IMAGE_AUDIT')=='1':
            from product_image_audit import valid_image_receipt
            evidence=read_artifact(row['slug'],'evidence.json',{}) or {}
            if not isinstance(evidence,dict) or not valid_image_receipt(read_artifact(row['slug'],'product-image-audit.json',{}),evidence.get('products',[])):
                return 'product'
        if row.get('source')=='runtime':
            if reviewer_resume(row['slug']):
                return 'reviewer'
            qa=read_artifact(row['slug'],'qa.json',{}) or {}
            from qa import QA_REQUIRED_FLAGS
            if isinstance(qa,dict) and qa.get('product_image_audit_pass') is False and not any(qa.get(k) is False for k in QA_REQUIRED_FLAGS) and read_artifact(row['slug'],'payload.json',{}) and read_artifact(row['slug'],'editorial-plan.json',{}):
                return 'reviewer'
        return 'writer'
    return None


def provider_wait_deadlines(rows: list[dict], *, now: datetime | None = None) -> dict[str, datetime]:
    current = now or utcnow()
    waiting = {}
    item_failures = []
    for row in rows:
        if row.get('status') != 'ACTIVE' or not row.get('provider_retry') or _completed_writer_handoff(row):
            continue
        try:
            due = datetime.fromisoformat(row['next_retry_at'])
            role = row['provider_retry']['role']
            asin = _item_retry_asin(row)
            if asin:
                # The job's own next_retry_at still gates retries. A single
                # failed ASIN (including repetitions across jobs) is not
                # evidence that the Product role cannot serve other topics.
                failed_at = datetime.fromisoformat(row['provider_retry']['failed_at'])
                if failed_at <= current and due > current-PROVIDER_RETRY_DELAY:
                    item_failures.append((row['slug'], asin, failed_at, due))
                continue
            if due > current:
                waiting[role] = max(waiting.get(role, due), due)
        except (ValueError, TypeError, KeyError):
            continue
    # Corroborate shared item-source interruption only from separate jobs
    # and different ASINs with overlapping failure windows. Retain the
    # ordinary role backoff for explicit provider/search/infrastructure faults.
    for idx, (slug, asin, failed, due) in enumerate(item_failures):
        for other_slug, other_asin, other_failed, other_due in item_failures[idx+1:]:
            if (slug != other_slug and asin != other_asin
                    and abs(failed-other_failed) < PROVIDER_RETRY_DELAY):
                deadline = max(due, other_due)
                if deadline > current:
                    waiting['product'] = max(waiting.get('product', deadline), deadline)
    if EXECUTION_EVENTS_PATH.is_file():
        # Only unbound events carry this marker; ordinary job retries already
        # have their authoritative next_retry_at in state.json.
        with EXECUTION_EVENTS_PATH.open(encoding='utf-8') as handle:
            for line in handle:
                if '"unbound_role_retry": true' not in line:
                    continue
                try:
                    event=json.loads(line)
                    due=datetime.fromisoformat(event['next_retry_at'])
                    role=event['role']
                    if event.get('unbound_role_retry') is True and role in {'planning','product'} and due>current:
                        waiting[role]=max(waiting.get(role,due),due)
                except (KeyError,TypeError,ValueError):
                    continue
    return waiting


def provider_wait_roles(rows: list[dict], *, now: datetime | None = None) -> set[str]:
    return set(provider_wait_deadlines(rows, now=now))


def defer_if_provider_waiting(slug: str, role: str) -> bool:
    """A later stage in the same tick must respect an existing role cooldown."""
    state = load_job(slug)
    if state.get('status') != 'ACTIVE':
        return False
    current = utcnow()
    retry = state.get('provider_retry') or {}
    local_item = _item_retry_asin(state) if role == 'product' else None
    if local_item:
        try:
            if datetime.fromisoformat(state['next_retry_at']) > current:
                return True
        except (KeyError, TypeError, ValueError):
            pass
    due = provider_wait_deadlines(all_jobs(), now=current).get(role)
    if due is None:
        return False
    if local_item:
        # Do not replace a real item failure with a borrowed role-wide
        # cooldown; that would erase its identity or prolong correlation.
        return True
    if retry.get('role') == role and state.get('next_retry_at') == _iso(due):
        return True
    state['provider_retry'] = {'role': role, 'failed_at': retry.get('failed_at')}
    state['next_retry_at'] = _iso(due)
    # No attempt occurred; never count this as a provider or quality failure.
    _save_state(state, event='PROVIDER_COOLDOWN_DEFERRED',
                detail={'role': role, 'next_retry_at': state['next_retry_at']})
    return True



def ordinary_source_hold(row: dict) -> bool:
    """Only an unreviewed ordinary Product interruption; never a returned article."""
    return (row.get('source') == 'runtime' and row.get('status') == 'ACTIVE'
            and row.get('current_stage') == 'WRITER_PENDING'
            and row.get('last_failure_code') == 'PROVIDER_TEMPORARILY_UNAVAILABLE'
            and (row.get('provider_retry') or {}).get('role') == 'product'
            and not row.get('review_id') and not row.get('published_commit'))


def near_complete_source_count(row: dict, *, now: datetime | None = None) -> int:
    """Scheduling signal only. It does not substitute for any Product or QA gate."""
    if not ordinary_source_hold(row):
        return 0
    now = now or utcnow()
    try:
        failed = datetime.fromisoformat(row['provider_retry']['failed_at'])
        # One promotion per cooldown: a fresh failed attempt cannot repeatedly
        # displace fresh admissions while it has made no progress.
        if failed > now - timedelta(minutes=30):
            return 0
    except (KeyError, ValueError, TypeError):
        return 0
    progress = product_search_progress(row['slug'])
    if not isinstance(progress, dict):
        return 0
    candidates = progress.get('candidates')
    excluded = progress.get('excluded_asins') or []
    if not isinstance(candidates, list) or not isinstance(excluded, list):
        return 0
    excluded = {str(value).upper() for value in excluded}
    seen = set()
    for item in candidates:
        if not isinstance(item, dict) or item.get('provisional') is True:
            continue
        asin = str(item.get('asin') or '').upper()
        if not re.fullmatch(r'[A-Z0-9]{10}', asin) or asin in excluded:
            continue
        try:
            if not 0 < float(item.get('rating') or 0) <= 5 or int(item.get('review_count') or 0) <= 0:
                continue
        except (ValueError, TypeError, OverflowError):
            continue
        sources = item.get('sources')
        if not isinstance(sources, list):
            continue
        if any(isinstance(source, dict) and source.get('verified') is True
               and str(source.get('excerpt') or '').strip()
               and re.match(r'^https://www\.amazon\.co\.jp/(?:dp|gp/product)/' + re.escape(asin) + r'(?:[/?#]|$)',
                            str(source.get('url') or ''), re.I)
               for source in sources):
            seen.add(asin)
    return min(len(seen), 6)


def eligible_job(*, now: datetime | None = None, lane: str | None = None, excluded_slugs=()) -> dict | None:
    try:
        recover_quality_transition()
    except (ValueError,TypeError,KeyError,OSError,RuntimeError) as exc:
        if lane!='publication':
            raise
        print(f'Quality journal unavailable; existing publication lane only: {exc}',file=sys.stderr)
    eligible = []
    rows = all_jobs()
    if any((row.get('status') == 'ACTIVE' and row.get('current_stage') in
           {'COO_REVIEW_PENDING', 'CEO_REVIEW_PENDING'}) or
           str(row.get('review_id') or '').startswith('unified:BU002-writer-') for row in rows):
        from unified_article_review import reconcile_pending
        try:
            recovered = reconcile_pending(rows, register_missing=False)
        except Exception as exc:
            print(f'Shared article decision recovery unavailable: {exc}', file=sys.stderr)
        else:
            for item in recovered['errors']:
                print(f"Shared article decision recovery failed for {item['slug']}: {item['error']}", file=sys.stderr)
            if recovered['applied']:
                rows = all_jobs()
    from unified_article_review import coo_returned_slugs
    excluded_slugs=set(excluded_slugs) | coo_returned_slugs(rows)
    current = now or utcnow()
    waiting = set() if lane=='publication' else provider_wait_roles(
        [row for row in rows if row['slug'] not in excluded_slugs], now=current)
    for row in rows:
        if row.get('status') in TERMINAL_STATUSES or row['slug'] in excluded_slugs:
            continue
        if lane == 'publication' and row.get('current_stage') != 'PUBLISH_PENDING':
            continue
        if lane == 'production' and row.get('current_stage') == 'PUBLISH_PENDING':
            continue
        if row.get('current_stage') != 'PUBLISH_PENDING' and _retry_role(row) in waiting:
            continue
        explicit_ceo_replan = False
        if row.get('current_stage') == 'PLANNING_HOLD' and row.get('source') == 'runtime' and not row.get('published_commit'):
            marker = read_artifact(row['slug'], 'planning-restart-required.json', {}) or {}
            decision = read_artifact(row['slug'], 'ceo-review-decision.json', {}) or {}
            explicit_ceo_replan = (marker.get('required_stage') == 'PLANNING'
                and marker.get('retain_slug') == row['slug']
                and marker.get('retain_category') == row.get('category')
                and bool(marker.get('product_theme'))
                and marker.get('attempted') is not True
                and decision.get('decision') == '差戻し')
        if row.get('current_stage') not in RETRYABLE_STAGES and not explicit_ceo_replan:
            continue
        raw = None if _completed_writer_handoff(row) else row.get('next_retry_at')
        try:
            due = datetime.fromisoformat(raw) if raw else current
        except ValueError:
            due = current
        if due <= current:
            eligible.append(row)
    # A CEO-approved article must finish its eyecatch/publication independently
    # of upstream Writer work and product-reselection holds.
    priority = {'PUBLISH_PENDING': 0, 'EYECATCH_PENDING': 1, 'CEO_EDIT_QA_PENDING': 1,
                'QA_FAILED': 2, 'WRITER_PENDING': 3, 'PLANNING_PENDING': 4, 'PLANNING_HOLD': 4}
    eligible.sort(key=lambda row: (priority.get(row.get('current_stage'), 9),
                                   row.get('updated_at') or row.get('created_at') or '',
                                   row.get('slug') or ''))
    # Preserve existing stage ordering and healthy Writer/legacy priority.
    # Only when the normal first candidate is an ordinary source hold can a
    # due near-complete ordinary peer take its place. No unreviewed hold is
    # closed or marked approved by this read-only scheduling signal.
    if lane == 'production' and eligible and ordinary_source_hold(eligible[0]):
        near = [(near_complete_source_count(row, now=current), row)
                for row in eligible if ordinary_source_hold(row)]
        near = [(count, row) for count, row in near if count >= 4]
        if near:
            return min(near, key=lambda pair: (-pair[0],
                       pair[1].get('updated_at') or pair[1].get('created_at') or '',
                       pair[1]['slug']))[1]
    return eligible[0] if eligible else None


def _backoff(stage: str, attempt: int, failure_class: str) -> timedelta:
    if failure_class == 'role_quality':
        return timedelta(0)
    if stage == 'product' and failure_class == 'missing_evidence':
        return timedelta(minutes=15)
    if stage == 'product' and failure_class == 'runtime_infrastructure':
        return timedelta(minutes=1)
    schedule = [0, 5, 15, 30, 60, 120]
    minutes = schedule[min(max(attempt, 1), len(schedule)) - 1]
    if stage == 'publish':
        minutes = min(minutes, 30)
    return timedelta(minutes=minutes)


def set_stage(slug: str, stage: str, *, event: str = 'STAGE_ADVANCED', detail: dict | None = None,
              resume_review_id: str | None = None, expected_review_stage: str | None = None) -> dict:
    state = load_job(slug)
    if resume_review_id is not None:
        if (not resume_review_id.startswith('unified:') or state.get('status')!='ACTIVE'
            or state.get('current_stage')!=expected_review_stage or state.get('review_id') not in (None,resume_review_id)):
            raise ValueError('review binding changed before stage continuation')
        state['review_id'] = resume_review_id
    state.pop('provider_retry', None)
    if stage != 'QA_FAILED':
        state.pop('legacy_writer_recovery_sha256', None)
    state['current_stage'] = stage
    state['status'] = 'ACTIVE'
    state['next_retry_at'] = _iso()
    state['last_failure_class'] = None
    state['last_failure_code'] = None
    state['last_failure_reason'] = None
    if event in {'PRODUCT_RESELECTION_ACCEPTED', 'WRITER_QA_PASSED', 'PUBLISHED'}:
        state['consecutive_quality_failures'] = 0
    return _save_state(state, event=event, detail=detail)


def save_writer_result(slug: str, *, payload: dict, qa: dict, findings: list[str], feedback: dict,
                       metadata: dict, passed: bool, persist_payload: bool = True,
                       reactivate_legacy: bool = False, quality_failure: dict | None = None,
                       coo_return_review_id: str | None = None) -> dict:
    from qa_certification import certify
    state = load_job(slug)
    if reactivate_legacy and (not passed or state.get('source') != 'legacy_repair'
                              or not state.get('published_commit')):
        raise ValueError('only QA-passed previously published legacy recovery can reactivate')
    from unified_article_review import WRITER_REVIEW_PREFIX, current_result, coo_returned_slugs
    if coo_return_review_id is not None:
        if (not passed or state.get('source')!='runtime' or state.get('review_id')!=coo_return_review_id
                or state.get('status') not in {'ACTIVE','FAILED'}
                or state.get('current_stage') in {'COO_REVIEW_PENDING','CEO_REVIEW_PENDING','PUBLISH_PENDING','EYECATCH_PENDING'}
                or current_result(slug).get('decision')!='差戻し'):
            raise ValueError('COO recovery requires the exact returned normal article')
        state['status']='ACTIVE'
    elif coo_returned_slugs([state]):
        raise ValueError('returned article belongs to COO recovery')
    if (state.get('current_stage')=='COO_REVIEW_PENDING'
            and str(state.get('review_id') or '').startswith(WRITER_REVIEW_PREFIX)):
        if (passed and read_artifact(slug,'payload.json')==payload
                and read_artifact(slug,'qa.json')==qa):
            return state  # the scheduler retries the already assigned version
        raise ValueError('writer cannot replace a version already awaiting common review')
    artifacts={'qa.json':qa,'review-findings.json':findings,'gate-feedback.json':feedback}
    if persist_payload:
        artifacts['payload.json']=payload
    # A genuine rejection commits its artifacts and counters as one result.
    # No intermediate saved FAIL may route Writer before the NG is durable.
    transactional=state.get('source')=='runtime' and (passed or quality_failure is not None)
    if not transactional:
        for name,value in artifacts.items():
            write_artifact(slug,name,value)
    state['writer_session_id'] = metadata.get('session_id') or state.get('writer_session_id')
    turn = metadata.get('session_turn')
    if turn is not None:
        turns = list(state.get('writer_turn_ids') or [])
        marker = f"{state['writer_session_id']}:{turn}"
        if marker not in turns:
            turns.append(marker)
        state['writer_turn_ids'] = turns
    state.pop('provider_retry', None)
    state.pop('legacy_writer_recovery_sha256', None)
    if passed:
        state['consecutive_quality_failures'] = 0
        from uuid import uuid4
        from unified_article_review import reconcile_pending

        if not persist_payload and read_artifact(slug, 'payload.json') != payload:
            raise ValueError('stored writer payload differs from the QA-approved version')
        approval = certify(payload, read_artifact(slug, 'evidence.json'), qa, read_artifact(slug, 'acceptance.json'))
        artifacts['qa-certification.json']=approval
        if not transactional:
            write_artifact(slug,'qa-certification.json',approval)
        if reactivate_legacy:
            state['status'] = 'ACTIVE'
        state['current_stage'] = 'COO_REVIEW_PENDING'
        state['review_id'] = WRITER_REVIEW_PREFIX + uuid4().hex
        state['next_retry_at'] = None
        state['last_failure_class'] = None
        state['last_failure_code'] = None
        state['last_failure_reason'] = None
        saved = _commit_quality_success(state,'WRITER_QA_PASSED',{'review_id':state['review_id']},artifacts if transactional else {})
        # Persist the exact job/ID before submitting. The existing scheduler can
        # resume this submission after a registry outage or interrupted call.
        try:
            result = reconcile_pending([saved], register_missing=False)
            for item in result['errors']:
                print(f"Shared article submission failed for {slug}: {item['error']}", file=sys.stderr)
        except Exception as exc:
            print(f'Shared article submission unavailable for {slug}: {exc}', file=sys.stderr)
        return saved
    if transactional and quality_failure is not None:
        with _quality_lock():
            recovered=_finish_quality_transition_locked(_quality_streak())
            if recovered and recovered['slug']==slug:
                return recovered
            if load_job(slug).get('updated_at')!=state.get('updated_at'):
                raise RuntimeError('Reviewer result conflicts with newer job revision')
            return _mark_failure_locked(slug,stage='writer',failure_class='role_quality',
                failure_code=quality_failure['failure_code'],reason=quality_failure['reason'],
                role_return=True,role='writer',state_override=state,artifacts=artifacts)
    return _save_state(state, event='WRITER_RESULT_SAVED', detail={'passed': False})


def save_eyecatch(slug: str, *, receipt: dict, image_path: Path) -> dict:
    state = load_job(slug)
    target = job_dir(slug) / 'eyecatch.png'
    if state.get('source')=='runtime':
        _atomic_bytes(target,image_path.read_bytes())
        write_artifact(slug,'eyecatch-receipt.json',receipt)
    else:
        write_artifact(slug, 'eyecatch-receipt.json', receipt)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(image_path, target)
    state['designer_session_id'] = receipt.get('thread_id') or state.get('designer_session_id')
    state['current_stage'] = 'PUBLISH_PENDING'
    state['next_retry_at'] = _iso()
    had_retry=state.pop('provider_retry',None)
    if state.get('source')=='runtime':
        state['consecutive_quality_failures']=0
    if had_retry or state.get('source')=='runtime':
        for key in ('last_failure_class','last_failure_code','last_failure_reason'):
            state[key]=None
    if state.get('source')=='runtime':
        return _commit_quality_success(state,'EYECATCH_PASSED',{}, {})
    return _save_state(state,event='EYECATCH_PASSED')


def _quality_lock():
    from contextlib import contextmanager
    import fcntl
    @contextmanager
    def locked():
        STATE_ROOT.mkdir(parents=True,exist_ok=True)
        with (STATE_ROOT/'quality-failure-streak.lock').open('a') as handle:
            fcntl.flock(handle.fileno(),fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(),fcntl.LOCK_UN)
    return locked()


def _quality_streak():
    path=STATE_ROOT/'quality-failure-streak.json'
    value=json.loads(path.read_text(encoding='utf-8')) if path.is_file() else {}
    if not isinstance(value,dict):
        raise ValueError('quality journal must be an object')
    return value


def _quality_event_once(path,event):
    # Recovery may follow a crash after appending either of the two history
    # streams. The transaction ID binds the same verdict to both.
    marker=event['quality_transition_id']
    if path.is_file():
        with path.open('rb') as handle:
            for line in handle:
                if marker.encode('ascii') not in line:
                    continue
                try:
                    if json.loads(line).get('quality_transition_id')==marker:
                        return
                except (ValueError,UnicodeError):
                    continue
    _append_jsonl(path,event)


def _finish_quality_transition_locked(streak, *, replay=True):
    pending=streak.get('pending_quality_transition')
    if not pending:
        return None
    state=pending['state']
    slug=state['slug']
    current=load_job(slug)
    if current.get('quality_transition_id')!=state['quality_transition_id']:
        if current.get('updated_at')!=pending['prior_revision']:
            raise RuntimeError('quality transition conflicts with a newer job revision: '+slug)
        for name,value in pending.get('artifacts',{}).items():
            write_artifact(slug,name,value)
        _atomic_json(state_path(slug),state)
    if pending.get('inspection') is not None:
        write_artifact(slug,'ceo-inspection-required.json',pending['inspection'])
    event=pending['event']
    append=_quality_event_once if replay else _append_jsonl
    append(job_dir(slug)/'history.jsonl',event)
    append(EVENTS_PATH,event)
    committed={k:v for k,v in streak.items() if k!='pending_quality_transition'}
    _atomic_json(STATE_ROOT/'quality-failure-streak.json',committed)
    return state


def recover_quality_transition():
    if not (STATE_ROOT/'quality-failure-streak.json').is_file():
        return None
    with _quality_lock():
        return _finish_quality_transition_locked(_quality_streak())


def _commit_quality_failure_locked(state,detail,prior_revision,*,artifacts=None,failed=True,event_name='STAGE_FAILED'):
    from uuid import uuid4
    state=dict(state)
    state['updated_at']=_iso()
    state['quality_transition_id']=uuid4().hex
    slug=state['slug']
    current=_quality_streak()
    count=int(current.get('count') or 0)+1 if failed else 0
    inspection=None
    if failed and count>=10 and count%10==0:
        inspection={'schema':'sellemy-failed-10-inspection/v1',
            'status':'REQUIRES_CEO_INSPECTION','reason':'10 consecutive quality failures',
            'slugs':[slug],'failure_count':count,'latest_failed_at':state['updated_at'],
            'publication_blocked_by_this_receipt':False}
    event={'at':state['updated_at'],'slug':slug,'event':event_name,
           'status':state['status'],'current_stage':state['current_stage'],
           'detail':detail,'quality_transition_id':state['quality_transition_id']}
    streak={'count':count,'recent_slugs':[* (current.get('recent_slugs') or []),slug][-10:] if failed else [],
            'last_slug':slug,'at':state['updated_at'],
            'pending_quality_transition':{'state':state,'prior_revision':prior_revision,
                                          'inspection':inspection,'event':event,'artifacts':artifacts or {}}}
    _atomic_json(STATE_ROOT/'quality-failure-streak.json',streak)
    return _finish_quality_transition_locked(streak,replay=False)


def _commit_quality_success(state,event,detail,artifacts):
    with _quality_lock():
        recovered=_finish_quality_transition_locked(_quality_streak())
        if recovered and recovered['slug']==state['slug']:
            return recovered
        if load_job(state['slug']).get('updated_at')!=state.get('updated_at'):
            raise RuntimeError('QA success conflicts with newer job revision')
        return _commit_quality_failure_locked(state,detail,state.get('updated_at'),
            artifacts=artifacts,failed=False,event_name=event)


def mark_failure(slug: str, *, stage: str, failure_class: str, failure_code: str,
                 reason: str, role_return: bool = False, role: str | None = None, artifacts=None) -> dict:
    with _quality_lock():
        recovered=_finish_quality_transition_locked(_quality_streak())
        if recovered and recovered.get('slug')==slug:
            # Replaying an interrupted result must not count it a second time.
            return recovered
        return _mark_failure_locked(slug,stage=stage,failure_class=failure_class,
            failure_code=failure_code,reason=reason,role_return=role_return,role=role,artifacts=artifacts)


def _mark_failure_locked(slug, *, stage, failure_class, failure_code, reason, role_return, role, state_override=None, artifacts=None):
    state = state_override if state_override is not None else load_job(slug)
    prior_revision=state.get('updated_at')
    if state.get('status') in TERMINAL_STATUSES:
        return state
    if failure_class == 'runtime_infrastructure':
        retry_role = {'writer':'writer', 'review':'reviewer', 'eyecatch':'designer'}.get(stage)
        if stage=='eyecatch' and role=='reviewer':
            retry_role='reviewer'
        if state.get('source') == 'runtime' and stage in {'product','planning'}:
            retry_role = 'planning' if stage == 'planning' or role == 'planning' else 'product'
        if retry_role:
            return defer_provider(slug,role=retry_role,reason=reason)
    if stage != 'publish' and not (state.get('source')=='runtime' and failure_class=='role_quality') and failure_code not in {'PRODUCT_QA_REJECTED','PRODUCT_IMAGE_MISMATCH','EYECATCH_VISUAL_QA_FAILED'} and provider_unavailable(reason):
        return defer_provider(slug, role={'eyecatch':'designer','review':'reviewer'}.get(stage,stage), reason=reason)
    state.pop('provider_retry', None)
    retries = dict(state.get('retry_count_by_stage') or {})
    retries[stage] = int(retries.get(stage) or 0) + 1
    state['retry_count_by_stage'] = retries
    attempt = retries[stage]
    from operating_profile import normal_profile
    normal = normal_profile()
    quality_failure = failure_class == 'role_quality' or (failure_class == 'missing_evidence' and state.get('source') != 'runtime')
    if normal and quality_failure:
        ng=dict(state.get('quality_ng_by_gate') or {})
        previous=int(ng.get(stage) or 0)
        if state.get('source')!='runtime' and stage=='product' and not ng.get(stage) and retries.get(stage,0)>1:
            history=job_dir(slug)/'history.jsonl'
            if history.exists():
                for line in history.read_text().splitlines():
                    try: row=json.loads(line)
                    except ValueError:continue
                    detail=row.get('detail') or {}
                    if row.get('event')=='STAGE_FAILED' and detail.get('stage')=='product' and detail.get('failure_class')=='missing_evidence':
                        previous+=1
        ng[stage]=previous+1
        state['quality_ng_by_gate']=ng
        state['consecutive_quality_failures'] = int(state.get('consecutive_quality_failures') or 0) + 1
    state['last_failure_class'] = failure_class
    state['last_failure_code'] = failure_code
    state['last_failure_reason'] = reason[:2000]
    if role_return and role:
        returns = dict(state.get('role_returns') or {})
        returns[role] = int(returns.get(role) or 0) + 1
        state['role_returns'] = returns
    elif failure_class == 'runtime_infrastructure':
        key = role or stage
        runtime = dict(state.get('runtime_retries') or {})
        runtime[key] = int(runtime.get(key) or 0) + 1
        state['runtime_retries'] = runtime

    if stage == 'writer':
        if failure_class in {'role_quality', 'missing_evidence'}:
            state.pop('legacy_writer_recovery_sha256', None)
        state['current_stage'] = 'QA_FAILED'
    elif stage == 'eyecatch':
        state['current_stage'] = 'EYECATCH_PENDING'
    elif stage == 'publish':
        state['current_stage'] = 'PUBLISH_PENDING'
    # The tenth consecutive quality failure is the terminal FAILED gate.
    # CEO inspection is requested separately; no publication gate is bypassed.
    terminal_quality_failure = (normal and quality_failure
                                and int(state.get('consecutive_quality_failures') or 0) >= 10)
    if terminal_quality_failure:
        state['status'] = 'FAILED'
        state['current_stage'] = 'WRITER_FAILED' if stage == 'writer' else f'{stage.upper()}_FAILED'
        state['next_retry_at'] = None
    else:
        state['next_retry_at'] = _iso(utcnow() + _backoff(stage, attempt, failure_class))
    detail={'stage':stage,'attempt':attempt,'failure_class':failure_class,
            'failure_code':failure_code,'role_return':role_return}
    if normal and quality_failure:
        return _commit_quality_failure_locked(state,detail,prior_revision,artifacts=artifacts)
    for name,value in (artifacts or {}).items():
        write_artifact(slug,name,value)
    return _save_state(state,event='STAGE_FAILED',detail=detail)


def mark_published(slug: str, commit: str) -> dict:
    state = load_job(slug)
    state['status'] = 'PUBLISHED'
    state['current_stage'] = 'PUBLISHED'
    state['published_commit'] = commit
    state['published_at'] = state.get('published_at') or _iso()
    from operating_profile import normal_profile
    if normal_profile():
        state['operating_profile'] = 'normal'
        import hashlib
        selection_hash=hashlib.sha256(f'{slug}:{commit}'.encode()).hexdigest()
        if int(selection_hash[:8],16)%10 == 0:
            write_artifact(slug,'owner-success-case.json',{
                'schema':'sellemy-owner-learning-sample/v1',
                'slug':slug,'commit':commit,'selection_sha256':selection_hash,
                'sampling_rule':'sha256(slug:commit) modulo10 = 0',
                'case_state':'AWAITING_OWNER_ANALYSIS',
                'evidence_artifacts':['topic.json','selection.json','evidence.json','payload.json','qa.json','acceptance.json']})
    state['next_retry_at'] = None
    state['last_failure_class'] = None
    state['last_failure_code'] = None
    state['last_failure_reason'] = None
    return _save_state(state, event='PUBLISHED', detail={'commit': commit})


def discard(slug: str, reason: str) -> dict:
    state = load_job(slug)
    state['status'] = 'DISCARDED'
    state['current_stage'] = 'DISCARDED'
    state['discard_reason'] = reason
    state['next_retry_at'] = None
    return _save_state(state, event='DISCARDED', detail={'reason': reason})


def retire(slug: str, reason: str) -> dict:
    state = load_job(slug)
    state['status'] = 'RETIRED'
    state['current_stage'] = 'RETIRED'
    state['discard_reason'] = reason
    state['next_retry_at'] = None
    return _save_state(state, event='RETIRED', detail={'reason': reason})


def hold_fresh_grouping(slug, detail, pool_sha256):
    """Preserve the original pre-Writer job and evidence; not a review action."""
    state = load_job(slug)
    if (state.get('source') != 'runtime' or state.get('status') != 'ACTIVE'
            or state.get('current_stage') != 'WRITER_PENDING'
            or state.get('review_id') or state.get('published_commit')):
        raise ValueError('grouping hold cannot change a review or published job')
    reason = detail['reason']
    write_artifact(slug, 'product-hold.json', {
        **detail, 'pool_sha256': pool_sha256,
        'resume_condition': 'new eligible products or reviewed grouping remediation',
    })
    state.pop('provider_retry', None)
    state.update(current_stage='PRODUCT_HOLD', next_retry_at=None,
                 last_failure_class='missing_evidence', last_failure_code='PLANNER_GROUPING_NOT_READY',
                 last_failure_reason=reason)
    return _save_state(state, event='PLANNER_GROUPING_NOT_READY', detail={**detail, 'pool_sha256': pool_sha256})


def hold_product_review_conflict(slug: str, *, reasons: list[str], pinned_asins: list[str]) -> dict:
    """Stop a contradictory six-product QA outcome without losing its evidence."""
    state = load_job(slug)
    if state.get('status') != 'ACTIVE':
        raise ValueError('only active jobs may be placed on product hold')
    write_artifact(slug, 'product-hold.json', {
        'reason': 'all six products individually pass, but whole-set QA fails',
        'issues': reasons, 'retained_asins': sorted(pinned_asins),
        'resume_condition': 'reviewer criterion conflict resolved or material evidence revision',
    })
    state['current_stage'] = 'PRODUCT_HOLD'
    state['next_retry_at'] = None
    state['last_failure_class'] = 'missing_evidence'
    state['last_failure_code'] = 'PRODUCT_REVIEW_CRITERIA_CONFLICT'
    state['last_failure_reason'] = '; '.join(reasons)[:2000]
    return _save_state(state, event='PRODUCT_REVIEW_CONFLICT_HOLD',
                       detail={'pinned_count': len(pinned_asins)})


def finalize_rechecked_product_failure(slug: str, reasons: list[str]) -> dict:
    """Terminate an existing PRODUCT_HOLD after a fresh explicit Product QA BLOCKED.

    Preserve approved artifacts, past counters and source identities. An
    invalid reviewer receipt or unavailable reviewer is not proof of failure.
    """
    state = load_job(slug)
    if (state.get('status'), state.get('current_stage')) != ('ACTIVE', 'PRODUCT_HOLD'):
        raise ValueError('only active PRODUCT_HOLD may be finalized')
    state['status'] = 'FAILED'
    state['current_stage'] = 'PRODUCT_FAILED'
    state['next_retry_at'] = None
    state['last_failure_class'] = 'role_quality'
    state['last_failure_code'] = 'PRODUCT_QA_RECHECK_REJECTED'
    state['last_failure_reason'] = '; '.join(reasons)[:2000]
    return _save_state(state, event='PRODUCT_QA_RECHECK_FAILED', detail={'issues': reasons[:10]})


def record_review_product_rejection(slug: str, evidence: dict, refs: list[str], reason: str,
                                    *, quality_failure: str | None = None):
    """Give Product exact rejected refs; commit confirmed NG with its evidence."""
    from comparison_acceptance import blocked
    rows=evidence.get('products') or []
    by_ref={row['ref']:row['asin'] for row in rows}
    if not refs or any(not by_ref.get(ref) for ref in refs):
        raise ValueError('product return must identify existing product refs')
    rejected={by_ref[ref] for ref in refs}
    current=set(by_ref.values())
    progress=read_artifact(slug,'product-search-progress.json',{}) or {}
    artifacts={
        'product-search-progress.json':{**progress,'excluded_asins':sorted(set(progress.get('excluded_asins') or [])|rejected)},
        'product-qa-remediation.json':{'retained_asins':sorted(current-rejected),'needs_remediation_asins':sorted(rejected),
            'issues':[reason],'signature':'|'.join(sorted(current)),'exact_review_return':True,
            'prior_product_acceptance':evidence.get('product_acceptance')},
        'product-blocker.json':blocked([reason]),
    }
    state=load_job(slug)
    if state.get('source')=='runtime':
        artifacts['evidence.json']={k:v for k,v in evidence.items() if k!='product_acceptance'}
        artifacts.update({name:{} for name in ('qa-certification.json','independent-quality-receipts.json','chat-publish-approval.json')})
        if quality_failure:
            with _quality_lock():
                recovered=_finish_quality_transition_locked(_quality_streak())
                if recovered and recovered['slug']==slug:
                    return recovered
                if load_job(slug).get('updated_at')!=state.get('updated_at'):
                    raise RuntimeError('Product rejection conflicts with newer job revision')
                state['current_stage']='WRITER_PENDING'
                return _mark_failure_locked(slug,stage='product',failure_class='role_quality',
                    failure_code=quality_failure,reason=reason,role_return=True,role='product',
                    state_override=state,artifacts=artifacts)
    for name,value in artifacts.items():
        write_artifact(slug,name,value)
    return None


def invalidate_product_dependents(slug, evidence):
    """Keep the draft and old QA history, revoke only active dependent approvals."""
    write_artifact(slug,'evidence.json',{k:v for k,v in evidence.items() if k!='product_acceptance'})
    for name in ('qa-certification.json','independent-quality-receipts.json','chat-publish-approval.json'):
        write_artifact(slug,name,{})


def request_product_verification(slug: str, evidence: dict, refs: list[str], reason: str,
                                 *, integrity: bool = False) -> dict:
    """Send exact identity concerns to Product, preserving the evidence and draft."""
    from comparison_acceptance import blocked, digest, evidence_content
    valid = {p.get('ref') for p in evidence.get('products', []) if isinstance(p, dict)}
    refs = sorted(set(refs) & valid)
    write_artifact(slug, 'product-qa-remediation.json', {
        'writer_review_pending': True, 'writer_evidence_sha256': digest(evidence_content(evidence)),
        'writer_refs': refs, 'issues': [reason], 'integrity_recheck': integrity,
        'prior_product_acceptance': evidence.get('product_acceptance'),
    })
    write_artifact(slug, 'product-blocker.json', blocked([reason]))
    if load_job(slug).get('source')=='runtime':
        invalidate_product_dependents(slug,evidence)
    return set_stage(slug, 'WRITER_PENDING', event='PRODUCT_VERIFICATION_REQUESTED',
                     detail={'refs': refs, 'reason': reason})


def request_product_reselection(slug: str, reasons: list[str]) -> dict:
    # Control outcome inside the existing job, not a new queue or state enum.
    from comparison_acceptance import blocked
    progress = read_artifact(slug, 'product-search-progress.json', {}) or {}
    # A source/candidate change permits a new attempt; the identical failed
    # search state must not consume another QA turn or block other articles.
    topic = read_artifact(slug, 'topic.json', {}) or {}
    from product_candidate_registry import is_ng
    signal = {
        # A changed candidate identity, title, axis assignment, or eligibility
        # is material selection progress even without verified source excerpts.
        'candidates': sorted((str(x.get('asin')), str(x.get('amazon_title') or ''),
            str(x.get('discovery_axis_id') or ''),
            bool(is_ng(str(x.get('asin')))),
            hashlib.sha256(json.dumps(x.get('sources') or [], sort_keys=True,
                ensure_ascii=False, default=str).encode()).hexdigest())
            for x in progress.get('candidates', []) if isinstance(x, dict)),
        'axes': [(str(a.get('id') or ''), str(a.get('label') or ''))
                 for a in topic.get('comparison_axes') or []],
        'excluded_asins': sorted(progress.get('excluded_asins') or []),
        'reviewed': sorted(progress.get('reviewed_sets') or []),
        'reason': sorted(set(str(x) for x in reasons)),
    }
    signature = hashlib.sha256(json.dumps(signal, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    previous = read_artifact(slug, 'product-attempt-fingerprint.json', {}) or {}
    if previous.get('signature') == signature:
        state = load_job(slug)
        state['current_stage'] = 'PRODUCT_FAILED'
        state['status'] = 'FAILED'
        state['next_retry_at'] = None
        state['last_failure_class'] = 'missing_evidence'
        state['last_failure_code'] = 'UNCHANGED_PRODUCT_SEARCH'
        state['last_failure_reason'] = '; '.join(reasons)[:2000]
        write_artifact(slug, 'product-blocker.json', blocked(reasons))
        write_artifact(slug, 'product-hold.json', {'signature': signature,
            'reason': 'same product selection exhausted with no new evidence',
            'resume_condition': 'verified owner remediation only'})
        return _save_state(state, event='PRODUCT_NO_PROGRESS_FAILED', detail={'signature': signature})
    write_artifact(slug, 'product-attempt-fingerprint.json', {'signature': signature})
    write_artifact(slug, 'product-blocker.json', blocked(reasons))
    write_artifact(slug, 'acceptance.json', blocked(reasons))
    set_stage(slug, 'WRITER_PENDING', event='PRODUCT_RESELECTION_REQUESTED')
    return mark_failure(slug, stage='product', failure_class='missing_evidence',
                        failure_code='NEEDS_PRODUCT_RESELECTION', reason='; '.join(reasons), role='planning')


def replace_product_evidence(slug: str, evidence: dict, selection: dict, *, preserve_draft: bool = False, completion_artifacts=None) -> dict:
    # Write fresh inputs and invalidate ALL derived authorizations before clearing
    # blocker. A crash at any point leaves either the blocker or hash mismatch.
    from comparison_acceptance import product_issues
    issues = product_issues(evidence)
    if evidence.get('slug') != slug or issues:
        raise ValueError('replacement evidence not accepted: ' + '; '.join(issues))
    old=read_artifact(slug,'evidence.json',{}) or {}
    draft=read_artifact(slug,'payload.json',{}) or {}
    prior_feedback=read_artifact(slug,'gate-feedback.json',{}) or {}
    identity_fields=('asin','amazon_title','brand','search_key')
    old_by_ref={p['ref']:p for p in old.get('products',[])}
    changed_refs=[p['ref'] for p in evidence['products'] if any(old_by_ref.get(p['ref'],{}).get(k)!=p.get(k) for k in identity_fields)]
    preserve_return_feedback=preserve_draft
    preserve_draft=bool(preserve_draft and draft and old.get('comparison_axes')==evidence.get('comparison_axes'))
    artifacts={'evidence.json':evidence,'selection.json':selection}
    for name in ('payload.json','acceptance.json','qa.json','qa-certification.json','gate-feedback.json',
                 'eyecatch-receipt.json','chat-publish-approval.json','independent-quality-receipts.json'):
        if preserve_draft and name=='payload.json':
            continue
        artifacts[name]={}
    if preserve_return_feedback and prior_feedback.get('ceo_rework'):
        artifacts['gate-feedback.json']={'ceo_rework':prior_feedback['ceo_rework']}
    if preserve_draft:
        artifacts['gate-feedback.json']={
            **{k:v for k,v in prior_feedback.items() if k=='ceo_rework'},
            'product_replacement_refs':changed_refs,
            'product_replacement_reason':'Product QA replaced only the identified invalid slots; update those product cards only.',
        }
    artifacts['product-blocker.json']={}
    if completion_artifacts:
        allowed={'topic.json','viability-probes.json','product-search-progress.json'}
        if not set(completion_artifacts)<=allowed:
            raise ValueError('unexpected Product completion artifacts')
        artifacts.update(completion_artifacts)
    state=load_job(slug)
    state.pop('provider_retry',None)
    state.pop('legacy_writer_recovery_sha256',None)
    state.update(current_stage='WRITER_PENDING',status='ACTIVE',next_retry_at=_iso(),
                 last_failure_class=None,last_failure_code=None,last_failure_reason=None,
                 consecutive_quality_failures=0)
    return _commit_quality_success(state,'PRODUCT_RESELECTION_ACCEPTED',{},artifacts)



def materialize_for_publish(slug: str, repo: Path = ROOT) -> None:
    if load_job(slug).get('current_stage') != 'PUBLISH_PENDING':
        raise ValueError('article is not pending publication')
    evidence = read_artifact(slug, 'evidence.json')
    payload = read_artifact(slug, 'payload.json')
    if not isinstance(evidence, dict) or not isinstance(payload, dict):
        raise RuntimeError(f'recovery artifacts incomplete for publish: {slug}')
    from unified_article_review import publication_review
    publication_review(slug, payload=payload, evidence=evidence)
    # QA artifacts are retained as historical data, not release authorization.
    acceptance = read_artifact(slug, 'acceptance.json', {}) or {}
    image = job_dir(slug) / 'eyecatch.png'
    if not image.is_file() or image.stat().st_size == 0:
        raise RuntimeError(f'recovery eyecatch data missing: {slug}')
    from cover_webp import cover_path, make_webp
    try:
        encoded, derivative = make_webp(image.read_bytes())
    except (OSError, ValueError) as exc:
        raise RuntimeError(f'recovery eyecatch PNG cannot be encoded: {slug}') from exc
    _atomic_json(repo / 'data' / 'acceptance' / f'{slug}.json', acceptance)
    _atomic_json(repo / 'data' / 'evidence' / f'{slug}.json', evidence)
    _atomic_json(repo / 'data' / 'payloads' / f'{slug}.json', payload)
    receipt = job_dir(slug) / 'eyecatch-receipt.json'
    image_target = repo / cover_path(slug)
    image_target.parent.mkdir(parents=True, exist_ok=True)
    _atomic_bytes(image_target, encoded)
    receipt_target = repo / 'data' / 'eyecatch-receipts' / f'{slug}.json'
    original_receipt = json.loads(receipt.read_text(encoding='utf-8')) if receipt.is_file() else {}
    # The PNG generator/QA receipt remains unchanged; the separate derivative
    # identifies the exact approved source and the exact public bytes.
    _atomic_json(receipt_target, {**original_receipt,'public_asset': derivative})


def record_execution(*, slug: str, role: str, event_type: str, stage: str,
                     metadata: dict | None = None, failure_class: str | None = None,
                     duration_ms: int | None = None) -> None:
    meta = metadata or {}
    row = {
        'at': _iso(), 'slug': slug, 'role': role, 'event_type': event_type,
        'stage': stage, 'failure_class': failure_class, 'duration_ms': duration_ms,
        'session_id': meta.get('session_id'), 'session_turn': meta.get('session_turn'),
    }
    for key in ('input_tokens', 'cached_input_tokens', 'uncached_input_tokens',
                'output_tokens', 'reasoning_output_tokens', 'total_tokens'):
        if isinstance(meta.get(key), int):
            row[key] = meta[key]
    _append_jsonl(EXECUTION_EVENTS_PATH, row)


def summarize_execution() -> dict:
    if not EXECUTION_EVENTS_PATH.is_file():
        return {'roles': []}
    rows = []
    for raw in EXECUTION_EVENTS_PATH.read_text(encoding='utf-8').splitlines():
        if not raw.strip():
            continue
        try:
            rows.append(json.loads(raw))
        except json.JSONDecodeError:
            continue
    roles: dict[str, dict] = {}
    for row in rows:
        role = str(row.get('role') or '')
        item = roles.setdefault(role, {
            'role': role, 'projects': set(), 'returns': 0, 'turns': 0,
            'tokens': 0, 'success': 0, 'duration_ms': 0, 'duration_observed': 0,
            'runtime_retries': 0,
        })
        if row.get('slug'):
            item['projects'].add(row['slug'])
        kind = row.get('event_type')
        if kind == 'turn':
            item['turns'] += 1
            item['tokens'] += int(row.get('total_tokens') or 0)
        elif kind == 'return':
            item['returns'] += 1
        elif kind == 'success':
            item['success'] += 1
        elif kind == 'runtime_retry':
            item['runtime_retries'] += 1
        if isinstance(row.get('duration_ms'), int):
            item['duration_ms'] += row['duration_ms']
            item['duration_observed'] += 1
    result = []
    for item in roles.values():
        projects = len(item.pop('projects'))
        item['projects'] = projects
        item['avg_tokens'] = round(item['tokens'] / projects, 1) if projects else None
        item['duration'] = item.pop('duration_ms')
        item.pop('duration_observed', None)
        result.append(item)
    return {'roles': sorted(result, key=lambda row: row['role'])}


def reopen_writer_failed_after_owner_remediation(slug: str, *, reason: str, verified_revision: str) -> dict:
    """Resume a specific owner-analyzed Writer failure, retaining its history.

    This requires an existing quality incident and a concrete remediation revision.
    It is not an automatic bypass of the three-NG quality gate.
    """
    state = load_job(slug)
    case = read_artifact(slug, 'owner-quality-case.json', {}) or {}
    if (state.get('status'), state.get('current_stage')) != ('FAILED', 'WRITER_FAILED'):
        raise ValueError('only FAILED WRITER_FAILED jobs may be resumed')
    if case.get('case_state') != 'AWAITING_OWNER_ANALYSIS' or case.get('job_state_revision') != state.get('updated_at'):
        raise ValueError('matching owner quality case required')
    if not str(reason).strip() or len(str(verified_revision).strip()) < 7:
        raise ValueError('owner remediation reason and deployed revision required')
    from comparison_acceptance import product_issues
    evidence = read_artifact(slug, 'evidence.json', {}) or {}
    if product_issues(evidence) or (read_artifact(slug, 'product-blocker.json', {}) or {}).get('needs_product_reselection'):
        raise ValueError('product QA must still be accepted before Writer recovery')
    write_artifact(slug, 'owner-quality-case.json', {**case, 'case_state': 'REMEDIATED',
        'remediation_reason': reason, 'verified_revision': verified_revision})
    state['status'] = 'ACTIVE'
    state['current_stage'] = 'QA_FAILED'
    state['next_retry_at'] = _iso()
    state['quality_ng_by_gate'] = {**(state.get('quality_ng_by_gate') or {}), 'writer': 0}
    # The verified remediation starts a new streak; prior failures remain in job history.
    prior_quality_streak = int(state.get('consecutive_quality_failures') or 0)
    state['consecutive_quality_failures'] = 0
    state['last_failure_code'] = None
    state['last_failure_class'] = None
    state['last_failure_reason'] = None
    return _save_state(state, event='OWNER_REMEDIATION_WRITER_RESUMED',
        detail={'reason': reason, 'verified_revision': verified_revision,
                'prior_quality_ng': case.get('ng_count'),
                'prior_consecutive_quality_failures': prior_quality_streak})

def resume_legacy_writer_draft(slug: str, *, request: dict) -> dict:
    """Bind an exact saved draft to a terminated, already published legacy job."""
    from comparison_acceptance import article_issues, digest, product_issues, verified_excerpt_issues
    from editorial_plan import build_editorial_plan
    from payload_schema import match_refs, validate_payload

    if not slug or any(c not in 'abcdefghijklmnopqrstuvwxyz0123456789-' for c in slug):
        raise ValueError('invalid recovery slug')
    state = load_job(slug)
    revision = request.get('job_revision')
    if (state.get('source'), state.get('status'), state.get('current_stage')) != (
            'legacy_repair', 'FAILED', 'WRITER_FAILED') or not state.get('published_commit'):
        raise ValueError('expected a previously published legacy Writer failure')
    if not revision or state.get('updated_at') != revision:
        raise ValueError('Writer recovery job revision changed')
    if not str(request.get('reason') or '').strip():
        raise ValueError('verified Writer remediation reason required')
    if read_artifact(slug, 'owner-quality-case.json', {}):
        raise ValueError('existing owner case requires its own recovery path')

    incident = read_artifact(slug, 'ceo-inspection-required.json', {}) or {}
    if (incident.get('schema') != 'sellemy-failed-10-inspection/v1'
            or incident.get('status') != 'REQUIRES_CEO_INSPECTION'
            or incident.get('slugs') != [slug]
            or int(state.get('consecutive_quality_failures') or 0) < 10):
        raise ValueError('matching Writer failure incident required')
    failure_at = datetime.fromisoformat(incident['latest_failed_at'])
    state_at = datetime.fromisoformat(revision)
    if not timedelta(0) <= state_at - failure_at < timedelta(seconds=1):
        raise ValueError('Writer failure incident is not from this job revision')
    with (job_dir(slug) / 'history.jsonl').open() as history:
        terminal = next((r for line in history if (r := json.loads(line)).get('at') == revision), {})
    if (terminal.get('slug'), terminal.get('event'), terminal.get('status'),
        terminal.get('current_stage'), (terminal.get('detail') or {}).get('stage')) != (
            slug, 'STAGE_FAILED', 'FAILED', 'WRITER_FAILED', 'writer'):
        raise ValueError('Writer terminal history does not match the incident')

    frozen = read_artifact(slug, 'evidence.json', {}) or {}
    if request.get('baseline_evidence_digest') != digest(frozen):
        raise ValueError('frozen Product evidence changed')
    evidence = request.get('evidence', frozen)
    if request.get('candidate_evidence_digest') != digest(evidence):
        raise ValueError('candidate evidence digest differs')
    def frozen_structure(e):
        return {**e, 'product_acceptance': None, 'products': [
            {k: v for k, v in p.items() if k != 'sources'} for p in e['products']]}
    if (frozen_structure(frozen) != frozen_structure(evidence)
            or product_issues(frozen) or product_issues(evidence)
            or verified_excerpt_issues(evidence)
            or (read_artifact(slug, 'product-blocker.json', {}) or {}).get('needs_product_reselection')):
        raise ValueError('exact Product selection and independently accepted evidence required')

    payload = request['payload']
    validate_payload(payload)
    match_refs(payload, evidence)
    if payload.get('slug') != slug or digest(payload) != request.get('candidate_payload_digest') or article_issues(payload):
        raise ValueError('exact, complete Writer draft required')
    topic = read_artifact(slug, 'topic.json', {}) or {}
    if topic.get('slug') != slug or topic.get('category') != payload['category']:
        raise ValueError('draft does not match the current job topic')
    feedback = read_artifact(slug, 'gate-feedback.json', {}) or {}
    plan = build_editorial_plan(topic, evidence, str(feedback.get('ceo_rework') or ''))
    transfer = {'job_revision': revision, 'incident_sha256': digest(incident),
                'reason': request['reason'], 'previous_quality_streak': state['consecutive_quality_failures'],
                'baseline_evidence_digest': digest(frozen), 'baseline_evidence': frozen,
                'evidence': evidence,
                'payload': payload, 'plan': plan}
    # The staged input is written before the state; retry after an
    # interrupted write is limited to the identical, still terminal revision.
    if load_job(slug) != state:
        raise ValueError('job changed while validating Writer recovery')
    previous = read_artifact(slug, 'legacy-writer-recovery.json', {})
    if previous and previous != transfer:
        raise ValueError('different Writer recovery transfer already staged')
    write_artifact(slug, 'legacy-writer-recovery.json', transfer)
    prior_count = state['consecutive_quality_failures']
    state.update(status='ACTIVE', current_stage='QA_FAILED', next_retry_at=_iso(),
                 consecutive_quality_failures=0, last_failure_class=None,
                 last_failure_code=None, last_failure_reason=None,
                 legacy_writer_recovery_sha256=digest(transfer))
    state['quality_ng_by_gate'] = {**(state.get('quality_ng_by_gate') or {}), 'writer': 0}
    state.pop('provider_retry', None)
    return _save_state(state, event='LEGACY_WRITER_DRAFT_RESUMED',
                       detail={'prior_consecutive_quality_failures': prior_count,
                               'incident_sha256': transfer['incident_sha256'],
                               'payload_sha256': digest(payload), 'evidence_sha256': digest(evidence)})


def prepare_legacy_writer_review(slug: str) -> None:
    from comparison_acceptance import digest, product_issues
    try:
        state = load_job(slug)
    except FileNotFoundError:
        return
    expected = state.get('legacy_writer_recovery_sha256')
    if not expected:
        return
    transfer = read_artifact(slug, 'legacy-writer-recovery.json', {}) or {}
    if (state.get('status'), state.get('current_stage')) != ('ACTIVE', 'QA_FAILED') or digest(transfer) != expected:
        raise ValueError('Writer recovery transfer changed')
    current = read_artifact(slug, 'evidence.json', {}) or {}
    if (digest(current) not in (transfer['baseline_evidence_digest'], digest(transfer['evidence']))
            or product_issues(transfer['evidence'])):
        raise ValueError('Writer recovery Product evidence changed')
    if digest(current) != digest(transfer['evidence']):
        write_artifact(slug, 'evidence.json', transfer['evidence'])
    write_artifact(slug, 'payload.json', transfer['payload'])
    write_artifact(slug, 'editorial-plan.json', transfer['plan'])
