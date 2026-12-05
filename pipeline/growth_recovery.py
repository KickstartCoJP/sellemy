from __future__ import annotations

import json
import hashlib
import os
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
    with path.open('a', encoding='utf-8') as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            handle.write(json.dumps(value, ensure_ascii=False, sort_keys=True) + '\n')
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


def create_job(*, topic: dict, evidence: dict, selection: dict, planning_provider: dict | None,
               viability_probes: list[dict], source: str = 'runtime',
               save_planning_provider: bool = True) -> dict:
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
        selection = read_artifact(row['slug'], 'selection.json', {}) or {}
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
    ))


def defer_provider(slug: str, *, role: str, reason: str) -> dict:
    state = load_job(slug)
    if state.get('status') != 'ACTIVE':
        raise ValueError('provider interruption cannot reopen terminal job')
    now = utcnow()
    state['provider_retry'] = {'role': role, 'failed_at': _iso(now)}
    state['next_retry_at'] = _iso(now + PROVIDER_RETRY_DELAY)
    state['last_failure_class'] = 'runtime_infrastructure'
    state['last_failure_code'] = 'PROVIDER_TEMPORARILY_UNAVAILABLE'
    state['last_failure_reason'] = reason[:2000]
    retries = dict(state.get('runtime_retries') or {})
    retries[role] = int(retries.get(role) or 0) + 1
    state['runtime_retries'] = retries
    return _save_state(state, event='PROVIDER_RETRY_DEFERRED', detail={
        'role': role, 'next_retry_at': state['next_retry_at'], 'reason': reason[:500]})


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


def _retry_role(row: dict) -> str | None:
    retry = row.get('provider_retry') or {}
    if retry.get('role'):
        return retry['role']
    stage = row.get('current_stage')
    if stage in ('PLANNING_PENDING', 'PLANNING_HOLD'):
        return 'planning'
    if stage == 'EYECATCH_PENDING':
        return 'designer'
    if stage == 'QA_FAILED' and row.get('legacy_writer_recovery_sha256'):
        return 'reviewer'
    if stage in ('WRITER_PENDING', 'QA_FAILED'):
        blocker = read_artifact(row['slug'], 'product-blocker.json', {}) or {}
        return 'product' if blocker.get('needs_product_reselection') else 'writer'
    return None


def provider_wait_deadlines(rows: list[dict], *, now: datetime | None = None) -> dict[str, datetime]:
    current = now or utcnow()
    waiting = {}
    for row in rows:
        if row.get('status') != 'ACTIVE' or not row.get('provider_retry'):
            continue
        try:
            due = datetime.fromisoformat(row['next_retry_at'])
            if due > current:
                role = row['provider_retry']['role']
                waiting[role] = max(waiting.get(role, due), due)
        except (ValueError, TypeError, KeyError):
            continue
    return waiting


def provider_wait_roles(rows: list[dict], *, now: datetime | None = None) -> set[str]:
    return set(provider_wait_deadlines(rows, now=now))


def defer_if_provider_waiting(slug: str, role: str) -> bool:
    """A later stage in the same tick must respect an existing role cooldown."""
    due = provider_wait_deadlines(all_jobs()).get(role)
    if due is None:
        return False
    state = load_job(slug)
    if state.get('status') != 'ACTIVE':
        return False
    retry = state.get('provider_retry') or {}
    if retry.get('role') == role and state.get('next_retry_at') == _iso(due):
        return True
    state['provider_retry'] = {'role': role, 'failed_at': retry.get('failed_at')}
    state['next_retry_at'] = _iso(due)
    # No attempt occurred; never count this as a provider or quality failure.
    _save_state(state, event='PROVIDER_COOLDOWN_DEFERRED',
                detail={'role': role, 'next_retry_at': state['next_retry_at']})
    return True



def eligible_job(*, now: datetime | None = None, lane: str | None = None, excluded_slugs=()) -> dict | None:
    eligible = []
    rows = all_jobs()
    if any(row.get('status') == 'ACTIVE' and row.get('current_stage') in
           {'COO_REVIEW_PENDING', 'CEO_REVIEW_PENDING'} for row in rows):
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
    current = now or utcnow()
    waiting = provider_wait_roles(rows, now=current)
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
        raw = row.get('next_retry_at')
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
                       reactivate_legacy: bool = False) -> dict:
    from qa_certification import certify
    state = load_job(slug)
    if reactivate_legacy and (not passed or state.get('source') != 'legacy_repair'
                              or not state.get('published_commit')):
        raise ValueError('only QA-passed previously published legacy recovery can reactivate')
    from unified_article_review import WRITER_REVIEW_PREFIX
    if (state.get('current_stage')=='COO_REVIEW_PENDING'
            and str(state.get('review_id') or '').startswith(WRITER_REVIEW_PREFIX)):
        if (passed and read_artifact(slug,'payload.json')==payload
                and read_artifact(slug,'qa.json')==qa):
            return state  # the scheduler retries the already assigned version
        raise ValueError('writer cannot replace a version already awaiting common review')
    if persist_payload:
        write_artifact(slug, 'payload.json', payload)
    write_artifact(slug, 'qa.json', qa)
    write_artifact(slug, 'review-findings.json', findings)
    write_artifact(slug, 'gate-feedback.json', feedback)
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
        _update_quality_streak(slug=slug, failed=False)
        state['consecutive_quality_failures'] = 0
        from uuid import uuid4
        from unified_article_review import reconcile_pending

        if read_artifact(slug, 'payload.json') != payload:
            raise ValueError('stored writer payload differs from the QA-approved version')
        approval = certify(payload, read_artifact(slug, 'evidence.json'), qa, read_artifact(slug, 'acceptance.json'))
        write_artifact(slug, 'qa-certification.json', approval)
        if reactivate_legacy:
            state['status'] = 'ACTIVE'
        state['current_stage'] = 'COO_REVIEW_PENDING'
        state['review_id'] = WRITER_REVIEW_PREFIX + uuid4().hex
        state['next_retry_at'] = None
        state['last_failure_class'] = None
        state['last_failure_code'] = None
        state['last_failure_reason'] = None
        saved = _save_state(state, event='WRITER_QA_PASSED', detail={'review_id': state['review_id']})
        # Persist the exact job/ID before submitting. The existing scheduler can
        # resume this submission after a registry outage or interrupted call.
        try:
            result = reconcile_pending([saved], register_missing=False)
            for item in result['errors']:
                print(f"Shared article submission failed for {slug}: {item['error']}", file=sys.stderr)
        except Exception as exc:
            print(f'Shared article submission unavailable for {slug}: {exc}', file=sys.stderr)
        return saved
    return _save_state(state, event='WRITER_RESULT_SAVED', detail={'passed': False})


def save_eyecatch(slug: str, *, receipt: dict, image_path: Path) -> dict:
    state = load_job(slug)
    write_artifact(slug, 'eyecatch-receipt.json', receipt)
    target = job_dir(slug) / 'eyecatch.png'
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(image_path, target)
    state['designer_session_id'] = receipt.get('thread_id') or state.get('designer_session_id')
    state['current_stage'] = 'PUBLISH_PENDING'
    state['next_retry_at'] = _iso()
    if state.pop('provider_retry', None):
        for key in ('last_failure_class','last_failure_code','last_failure_reason'):
            state[key] = None
    return _save_state(state, event='EYECATCH_PASSED')


def _update_quality_streak(*, slug: str, failed: bool) -> int:
    path = STATE_ROOT / 'quality-failure-streak.json'
    current = {}
    if path.is_file():
        current = json.loads(path.read_text(encoding='utf-8'))
    count = (int(current.get('count') or 0) + 1) if failed else 0
    recent = ([*(current.get('recent_slugs') or []), slug][-10:]) if failed else []
    _atomic_json(path, {'count': count, 'recent_slugs': recent, 'last_slug': slug, 'at': _iso()})
    return count


def mark_failure(slug: str, *, stage: str, failure_class: str, failure_code: str,
                 reason: str, role_return: bool = False, role: str | None = None) -> dict:
    state = load_job(slug)
    if stage != 'publish' and provider_unavailable(reason):
        return defer_provider(slug, role={'eyecatch':'designer','review':'reviewer'}.get(stage,stage), reason=reason)
    state.pop('provider_retry', None)
    retries = dict(state.get('retry_count_by_stage') or {})
    retries[stage] = int(retries.get(stage) or 0) + 1
    state['retry_count_by_stage'] = retries
    attempt = retries[stage]
    from operating_profile import normal_profile
    normal = normal_profile()
    if normal and failure_class in {'role_quality','missing_evidence'}:
        ng=dict(state.get('quality_ng_by_gate') or {})
        previous=int(ng.get(stage) or 0)
        if stage=='product' and not ng.get(stage) and retries.get(stage,0)>1:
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
        count = _update_quality_streak(slug=slug, failed=True)
        if count >= 10 and count % 10 == 0:
            write_artifact(slug, 'ceo-inspection-required.json', {
                'schema':'sellemy-failed-10-inspection/v1',
                'status':'REQUIRES_CEO_INSPECTION',
                'reason':'10 consecutive quality failures', 'slugs':[slug],
                'failure_count':count,'latest_failed_at':_iso(),
                'publication_blocked_by_this_receipt':False})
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
    terminal_quality_failure = (normal and failure_class in {'role_quality', 'missing_evidence'}
                                and int(state.get('consecutive_quality_failures') or 0) >= 10)
    if terminal_quality_failure:
        state['status'] = 'FAILED'
        state['current_stage'] = 'WRITER_FAILED' if stage == 'writer' else f'{stage.upper()}_FAILED'
        state['next_retry_at'] = None
    else:
        state['next_retry_at'] = _iso(utcnow() + _backoff(stage, attempt, failure_class))
    return _save_state(state, event='STAGE_FAILED', detail={
        'stage': stage, 'attempt': attempt, 'failure_class': failure_class,
        'failure_code': failure_code, 'role_return': role_return,
    })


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


def record_review_product_rejection(slug: str, evidence: dict, refs: list[str], reason: str) -> None:
    """Give existing Product reselection exact rejected products, never a prose guess."""
    from comparison_acceptance import blocked
    rows = evidence.get('products') or []
    by_ref = {row['ref']: row['asin'] for row in rows}
    if not refs or any(not by_ref.get(ref) for ref in refs):
        raise ValueError('product return must identify existing product refs')
    rejected = {by_ref[ref] for ref in refs}
    current = set(by_ref.values())
    progress = read_artifact(slug, 'product-search-progress.json', {}) or {}
    write_artifact(slug, 'product-search-progress.json', {
        **progress, 'excluded_asins': sorted(set(progress.get('excluded_asins') or []) | rejected),
    })
    write_artifact(slug, 'product-qa-remediation.json', {
        'retained_asins': sorted(current - rejected), 'needs_remediation_asins': sorted(rejected),
        'issues': [reason], 'signature': '|'.join(sorted(current)),
        'exact_review_return': True,
    })
    write_artifact(slug, 'product-blocker.json', blocked([reason]))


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


def replace_product_evidence(slug: str, evidence: dict, selection: dict) -> dict:
    # Write fresh inputs and invalidate ALL derived authorizations before clearing
    # blocker. A crash at any point leaves either the blocker or hash mismatch.
    from comparison_acceptance import product_issues
    issues = product_issues(evidence)
    if evidence.get('slug') != slug or issues:
        raise ValueError('replacement evidence not accepted: ' + '; '.join(issues))
    write_artifact(slug, 'evidence.json', evidence)
    write_artifact(slug, 'selection.json', selection)
    for name in ('payload.json', 'acceptance.json', 'qa.json', 'qa-certification.json', 'gate-feedback.json',
                 'eyecatch-receipt.json', 'chat-publish-approval.json'):
        write_artifact(slug, name, {})
    write_artifact(slug, 'product-blocker.json', {})
    _update_quality_streak(slug=slug, failed=False)
    return set_stage(slug, 'WRITER_PENDING', event='PRODUCT_RESELECTION_ACCEPTED')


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
    _atomic_json(repo / 'data' / 'acceptance' / f'{slug}.json', acceptance)
    _atomic_json(repo / 'data' / 'evidence' / f'{slug}.json', evidence)
    _atomic_json(repo / 'data' / 'payloads' / f'{slug}.json', payload)
    receipt = job_dir(slug) / 'eyecatch-receipt.json'
    image_target = repo / 'img' / slug / f'{slug}.png'
    image_target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(image, image_target)
    receipt_target = repo / 'data' / 'eyecatch-receipts' / f'{slug}.json'
    receipt_target.parent.mkdir(parents=True, exist_ok=True)
    if receipt.is_file():
        shutil.copy2(receipt, receipt_target)
    else:
        _atomic_json(receipt_target, {})  # absent provenance, never a fabricated receipt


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
