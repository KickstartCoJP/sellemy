from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import tempfile
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from qa import run_qa
from comparison_acceptance import load_receipt
from review_gate import run_review_gate


class AdaptivePublishError(RuntimeError):
    pass


def _canonical_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _atomic_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f'.{path.name}.', dir=path.parent)
    temporary_path = Path(temporary)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            handle.write(json.dumps(value, ensure_ascii=False, indent=2) + '\n')
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, path)
        directory_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        if json.loads(path.read_text(encoding='utf-8')) != value:
            raise AdaptivePublishError(f'atomic read-back mismatch: {path}')
    finally:
        temporary_path.unlink(missing_ok=True)


def _append_jsonl(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = (_canonical_json(value) + '\n').encode('utf-8')
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        written = 0
        while written < len(encoded):
            written += os.write(descriptor, encoded[written:])
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    directory_fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


def _read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    records = []
    for number, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            raise AdaptivePublishError(f'corrupt append-only record {path}:{number}') from exc
        if not isinstance(value, dict):
            raise AdaptivePublishError(f'non-object append-only record {path}:{number}')
        records.append(value)
    return records


def _normalized(value: str) -> str:
    return re.sub(r'[^0-9a-z\u3040-\u30ff\u3400-\u9fff]+', '', value.lower())


def _ngrams(value: str, size: int = 3) -> set[str]:
    normalized = _normalized(value)
    if not normalized:
        return set()
    if len(normalized) <= size:
        return {normalized}
    return {normalized[index:index + size] for index in range(len(normalized) - size + 1)}


def _similarity(left: str, right: str) -> float:
    a, b = _ngrams(left), _ngrams(right)
    if not a or not b:
        return 0.0
    intersection = len(a & b)
    return max(intersection / len(a), intersection / len(b))


def load_config(path: Path) -> dict:
    value = json.loads(path.read_text(encoding='utf-8'))
    required = {
        'initial_target_per_day', 'minimum_target_per_day', 'maximum_target_per_day',
        'evaluation_window', 'green_streak_to_increase', 'poor_feedback_decrease_step',
        'minimum_red_streak_to_alert', 'repeated_issue_count',
        'slot_grace_minutes', 'heartbeat_minute', 'slot_anchor_hour',
        'novelty_similarity_yellow', 'novelty_similarity_red',
        'feedback_task_project_id', 'feedback_task_role_id', 'feedback_task_prefix',
    }
    missing = required - set(value)
    if missing:
        raise AdaptivePublishError(f'adaptive publish config missing: {sorted(missing)}')
    minimum = int(value['minimum_target_per_day'])
    initial = int(value['initial_target_per_day'])
    maximum = int(value['maximum_target_per_day'])
    if not 1 <= minimum <= initial <= maximum <= 96:
        raise AdaptivePublishError('adaptive publish target bounds must stay within 1..96 per day')
    heartbeat_minute = int(value['heartbeat_minute'])
    anchor_hour = int(value['slot_anchor_hour'])
    grace = int(value['slot_grace_minutes'])
    if not 0 <= heartbeat_minute <= 59 or not 0 <= anchor_hour <= 23:
        raise AdaptivePublishError('adaptive publish heartbeat anchor is invalid')
    if not 0 <= grace < 60:
        raise AdaptivePublishError('slot grace must be within one hourly heartbeat')
    return value


def publish_slots_for_target(config: dict, target: int) -> list[str]:
    minimum = int(config['minimum_target_per_day'])
    maximum = int(config['maximum_target_per_day'])
    if not minimum <= int(target) <= maximum:
        raise AdaptivePublishError(f'target_per_day outside configured bounds: {target}')
    target = int(target)
    anchor_minutes = int(config['slot_anchor_hour']) * 60 + int(config['heartbeat_minute'])
    offsets = [(index * 24 * 60) // target for index in range(target)]
    slots = []
    for offset in offsets:
        minute_of_day = (anchor_minutes + offset) % (24 * 60)
        hour, minute = divmod(minute_of_day, 60)
        slots.append(f'{hour:02d}:{minute:02d}')
    if len(slots) != target or len(set(slots)) != target:
        raise AdaptivePublishError(f'computed publish slots are not unique for target {target}')
    return slots


def evaluate_published_artifact(
    *, root: Path, slug: str, commit: str, growth_run: dict, config: dict,
    prior_feedback: list[dict], evaluated_at: datetime | None = None,
) -> dict:
    evaluated_at = evaluated_at or datetime.now(timezone.utc)
    payload_path = root / 'data' / 'payloads' / f'{slug}.json'
    evidence_path = root / 'data' / 'evidence' / f'{slug}.json'
    receipt_path = root / 'data' / 'eyecatch-receipts' / f'{slug}.json'
    payload = json.loads(payload_path.read_text(encoding='utf-8'))
    evidence = json.loads(evidence_path.read_text(encoding='utf-8'))
    receipt_raw = receipt_path.read_bytes() if receipt_path.is_file() else b''
    article_path = root / 'article' / evidence['category'] / f'{slug}.html'
    html = article_path.read_text(encoding='utf-8')

    review_findings = [repr(finding) for finding in run_review_gate(payload, evidence)]
    # Post-publication audit judges actual content; do not turn absent/stale
    # production QA certificates or a deliberately unrun remote image audit into RED.
    qa = run_qa(html, payload, evidence, require_semantic_acceptance=False,
                require_product_image_audit=False)
    content_issues = []
    if review_findings:
        content_issues.append('post_publish_review_gate_failed')
    if not qa.get('overall_pass'):
        content_issues.append('post_publish_machine_qa_failed')
    # Generation provenance is a Designer concern, not a post-publish quality veto.
    if not growth_run.get('published') or growth_run.get('commit') != commit:
        content_issues.append('publication_evidence_mismatch')
    content_grade = 'green' if not content_issues else 'red'

    articles = json.loads((root / 'json' / 'articles.json').read_text(encoding='utf-8'))
    current_text = ' '.join(str(payload.get(key, '')) for key in ('h1', 'lead', 'summary', 'how_to_choose', 'conclusion'))
    comparisons = []
    for article in articles:
        if article.get('slug') == slug:
            continue
        candidate_text = ' '.join(str(article.get(key, '')) for key in ('title', 'summary', 'slug'))
        comparisons.append({'slug': article.get('slug'), 'similarity': round(_similarity(current_text, candidate_text), 6)})
    nearest = max(comparisons, key=lambda row: row['similarity'], default={'slug': None, 'similarity': 0.0})
    similarity = nearest['similarity']
    if similarity >= float(config['novelty_similarity_red']):
        novelty_grade = 'red'
    elif similarity >= float(config['novelty_similarity_yellow']):
        novelty_grade = 'yellow'
    else:
        novelty_grade = 'green'

    issues = list(content_issues)
    if novelty_grade != 'green':
        issues.append('topic_novelty_near_duplicate')
    overall = 'red' if 'red' in (content_grade, novelty_grade) else ('yellow' if 'yellow' in (content_grade, novelty_grade) else 'green')
    recent = prior_feedback[-int(config['evaluation_window']):]
    repeated = {
        issue for issue in issues
        if 1 + sum(issue in row.get('issues', []) for row in recent) >= int(config['repeated_issue_count'])
    }
    canonical_feedback_required = overall == 'red' or bool(repeated)
    suggestions = []
    if content_issues:
        suggestions.append('Review the failed post-publish integrity evidence before the next publication.')
    if novelty_grade != 'green':
        suggestions.append('Choose a materially different search intent, comparison axis, and product set.')

    growth_evidence = {
        'published': growth_run.get('published'),
        'commit': growth_run.get('commit'),
        'base_head': growth_run.get('base_head'),
        'topic': {
            key: (growth_run.get('topic') or {}).get(key)
            for key in ('slug', 'category', 'intent_key')
        },
        'applied': {
            key: (growth_run.get('applied') or {}).get(key)
            for key in ('slug', 'article_path', 'eyecatch_path', 'applied')
        },
    }
    artifacts = {
        'html_sha256': _sha256_bytes(article_path.read_bytes()),
        'payload_sha256': _sha256_bytes(payload_path.read_bytes()),
        'evidence_sha256': _sha256_bytes(evidence_path.read_bytes()),
        'eyecatch_receipt_sha256': _sha256_bytes(receipt_raw),
        'growth_run_sha256': _sha256_bytes(_canonical_json(growth_evidence).encode('utf-8')),
    }
    event_id = _sha256_bytes(_canonical_json({'slug': slug, 'commit': commit, 'artifacts': artifacts}).encode('utf-8'))
    return {
        'schema_version': 1,
        'event_id': event_id,
        'slug': slug,
        'commit': commit,
        'evaluated_at': evaluated_at.astimezone(timezone.utc).isoformat(),
        'overall': overall,
        'content_quality': {
            'grade': content_grade,
            'score': 1.0 if content_grade == 'green' else 0.0,
            'review_findings': review_findings,
            'qa_overall_pass': bool(qa.get('overall_pass')),
            'issues': content_issues,
        },
        'topic_novelty': {
            'grade': novelty_grade,
            'score': round(1.0 - similarity, 6),
            'nearest_slug': nearest['slug'],
            'similarity': similarity,
        },
        'issues': issues,
        'canonical_feedback_required': canonical_feedback_required,
        'improvement_suggestions': suggestions,
        'artifacts': artifacts,
    }


class AdaptivePublishController:
    def __init__(self, root: Path, *, state_dir: Path | None = None, config_path: Path | None = None):
        self.root = root
        self.config_path = config_path or root / 'config' / 'adaptive_publish.json'
        self.config = load_config(self.config_path)
        configured = os.environ.get('SELLEMY_ADAPTIVE_STATE_DIR', '').strip()
        self.state_dir = state_dir or (Path(configured).expanduser() if configured else Path.home() / 'Library' / 'Application Support' / 'Sellemy' / 'adaptive-publish')
        self.feedback_path = self.state_dir / 'feedback.jsonl'
        self.admissions_path = self.state_dir / 'admissions.jsonl'
        self.state_path = self.state_dir / 'controller_state.json'
        self.lock_path = self.state_dir / 'controller.lock'

    @contextmanager
    def _lock(self):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        with self.lock_path.open('a+', encoding='utf-8') as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def feedback(self) -> list[dict]:
        return _read_jsonl(self.feedback_path)

    def derive_state(self, feedback: list[dict] | None = None) -> dict:
        records = self.feedback() if feedback is None else feedback
        recent = records[-int(self.config['evaluation_window']):]
        minimum = int(self.config['minimum_target_per_day'])
        maximum = int(self.config['maximum_target_per_day'])
        # Legacy publication QA Green is not evidence of CEO review arrival.
        seed_count = int(self.config.get('target_seed_feedback_count', 0))
        if not 0 <= seed_count <= len(records):
            raise AdaptivePublishError('target seed feedback count is outside available feedback history')
        target = int(self.config.get('target_seed_per_day', self.config['initial_target_per_day']))
        if not minimum <= target <= maximum:
            raise AdaptivePublishError('target seed per day is outside configured bounds')
        green_streak = 0
        minimum_red_streak = 0
        technical_faults = {'post_publish_evaluation_failed', 'feedback_task_bridge_failed'}
        for row in records[seed_count:]:
            # Technical failures and their verified recovery are not CEO quality votes.
            if row.get('evaluation_basis') == 'quality_control_recovery' or technical_faults.intersection(row.get('issues') or []):
                continue
            if row.get('overall') == 'green' and row.get('evaluation_basis') != 'ceo_review_arrival':
                continue
            grade = row.get('overall')
            if grade == 'green':
                green_streak += 1
                minimum_red_streak = 0
                if green_streak >= int(self.config['green_streak_to_increase']) and target < maximum:
                    target += 1
            elif grade in {'yellow', 'red'}:
                was_at_minimum = target == minimum
                target = max(minimum, target - int(self.config['poor_feedback_decrease_step']))
                green_streak = 0
                minimum_red_streak = minimum_red_streak + 1 if grade == 'red' and was_at_minimum else 0
            else:
                raise AdaptivePublishError(f'unsupported feedback grade: {grade!r}')
        ceo_alert = minimum_red_streak >= int(self.config['minimum_red_streak_to_alert'])
        quality_control_faults = technical_faults
        latest_issues = (records[-1].get('issues') or []) if records else []
        quality_control_fault = next((
            issue for issue in latest_issues if issue in quality_control_faults
        ), None)
        return {
            'schema_version': 1,
            'target_per_day': target,
            'minimum_target_per_day': minimum,
            'maximum_target_per_day': maximum,
            'green_streak': green_streak,
            'minimum_red_streak': minimum_red_streak,
            'ceo_alert_required': ceo_alert,
            'quality_control_fault': quality_control_fault,
            'publish_paused': bool(ceo_alert),
            'feedback_count': len(records),
            'latest_feedback_event_id': records[-1]['event_id'] if records else None,
            'recent_feedback_event_ids': [row['event_id'] for row in recent],
            'ceo_alert_detail': ({
                'reason': 'red_feedback_persisted_at_minimum_frequency',
                'task_event_required': True,
            } if ceo_alert else None),
        }

    def current_state(self) -> dict:
        state = self.derive_state()
        if self.state_path.exists():
            persisted = json.loads(self.state_path.read_text(encoding='utf-8'))
            if persisted != state:
                _atomic_json(self.state_path, state)
        elif self.feedback_path.exists():
            _atomic_json(self.state_path, state)
        return state

    def _published_commits_for_local_date(self, local_date, zone: ZoneInfo) -> set[str]:
        commits: set[str] = set()
        for row in self.feedback():
            raw = row.get('evaluated_at')
            commit = row.get('commit')
            if not raw or not commit:
                continue
            try:
                evaluated = datetime.fromisoformat(raw.replace('Z', '+00:00'))
            except ValueError:
                continue
            if evaluated.tzinfo is None:
                evaluated = evaluated.replace(tzinfo=timezone.utc)
            if evaluated.astimezone(zone).date() == local_date:
                commits.add(commit)
        return commits

    def _produced_articles_for_local_date(self, local_date, zone: ZoneInfo) -> set[str]:
        # Review arrival is the production completion event; legacy repairs do
        # not consume the normal new-topic target, nor does publication.
        produced = set()
        from growth_recovery import load_job
        for row in self.feedback():
            if row.get('evaluation_basis') != 'ceo_review_arrival' or not row.get('slug'):
                continue
            try:
                at = datetime.fromisoformat(row['evaluated_at'])
                if at.astimezone(zone).date() != local_date:
                    continue
            except (ValueError, KeyError, TypeError):
                continue
            source = row.get('source')
            if source is None:
                try: source = load_job(row['slug']).get('source')
                except (OSError, ValueError): pass
            if source != 'legacy_repair':
                produced.add(row['slug'])
        return produced

    @property
    def recovery_schedule_path(self) -> Path:
        return self.state_dir / 'recovery_schedule.json'

    @staticmethod
    def _minutes(value: str) -> int:
        hour, minute = (int(part) for part in value.split(':'))
        return hour * 60 + minute

    @staticmethod
    def _clock(total_minutes: int) -> str:
        total_minutes = max(0, min(1439, int(total_minutes)))
        return f'{total_minutes // 60:02d}:{total_minutes % 60:02d}'

    def _recovery_plan(self, local_date) -> dict | None:
        if not self.recovery_schedule_path.exists():
            return None
        try:
            payload = json.loads(self.recovery_schedule_path.read_text(encoding='utf-8'))
        except (OSError, json.JSONDecodeError):
            return None
        if payload.get('date') != local_date.isoformat():
            return None
        return payload

    def _active_slots(self, local_date, state: dict) -> list[str]:
        plan = self._recovery_plan(local_date)
        if plan is not None and plan.get('maximum_target_per_day', 48) == state['maximum_target_per_day'] and isinstance(plan.get('slots'), list):
            return plan['slots']
        return publish_slots_for_target(self.config, state['target_per_day'])

    def _recompose_from(self, *, start_minute: int, remaining_needed: int) -> list[str]:
        if remaining_needed <= 0 or start_minute >= 24 * 60:
            return []
        span = (24 * 60) - start_minute
        return [
            self._clock(start_minute + round(index * span / remaining_needed))
            for index in range(remaining_needed)
        ]

    def reschedule_after_failure(self, *, failed_slot: str, now: datetime | None = None) -> dict:
        zone = ZoneInfo(self.config.get('timezone', 'Asia/Tokyo'))
        local = (now or datetime.now(zone)).astimezone(zone)
        state = self.current_state()
        produced_today = len(self._produced_articles_for_local_date(local.date(), zone))
        remaining_needed = max(0, int(state['target_per_day']) - produced_today)
        active_slots = self._active_slots(local.date(), state)
        failed_minute = self._minutes(failed_slot)
        future = sorted(self._minutes(slot) for slot in active_slots if self._minutes(slot) > failed_minute)
        boundary = future[0] if future else 24 * 60
        midpoint = failed_minute + (boundary - failed_minute) // 2

        # Keep downstream slots unchanged while there is at least one hour between
        # the proposed recovery and the next scheduled slot. Otherwise rebuild the
        # remaining day from the next scheduled slot.
        if remaining_needed > 0 and boundary - midpoint >= 60:
            slots = sorted(set(active_slots + [self._clock(midpoint)]), key=self._minutes)
            mode = 'local_recovery'
            next_slot = self._clock(midpoint)
        elif boundary < 24 * 60 and remaining_needed > 0:
            rebuilt = self._recompose_from(start_minute=boundary, remaining_needed=remaining_needed)
            past = [slot for slot in active_slots if self._minutes(slot) < boundary]
            slots = past + rebuilt
            mode = 'full_recompose'
            next_slot = rebuilt[0] if rebuilt else None
        else:
            slots = active_slots
            mode = 'day_exhausted'
            next_slot = None

        payload = {
            'date': local.date().isoformat(),
            'recalculated_at': local.astimezone(timezone.utc).isoformat(),
            'target_per_day': state['target_per_day'],
            'maximum_target_per_day': state['maximum_target_per_day'],
            'produced_today': produced_today,
            'remaining_needed': remaining_needed,
            'failed_slot': failed_slot,
            'boundary_slot': None if boundary == 24 * 60 else self._clock(boundary),
            'mode': mode,
            'next_slot': next_slot,
            'slots': slots,
        }
        _atomic_json(self.recovery_schedule_path, payload)
        return payload

    def admit_scheduled(self, now: datetime | None = None) -> dict:
        zone = ZoneInfo(self.config.get('timezone', 'Asia/Tokyo'))
        local = (now or datetime.now(zone)).astimezone(zone)
        with self._lock():
            state = self.current_state()

            produced_today = len(self._produced_articles_for_local_date(local.date(), zone))
            if produced_today >= int(state['target_per_day']):
                return {
                    'allowed': False, 'reason': 'daily_target_satisfied', 'slot': None, 'state': state,
                    'produced_today': produced_today,
                }

            slots = self._active_slots(local.date(), state)
            minute_of_day = local.hour * 60 + local.minute
            eligible = []
            for slot in slots:
                delay = minute_of_day - self._minutes(slot)
                if 0 <= delay <= int(self.config['slot_grace_minutes']):
                    eligible.append((delay, slot))
            if not eligible:
                return {'allowed': False, 'reason': 'slot_not_enabled_for_target', 'slot': None, 'state': state}

            slot = min(eligible)[1]
            admission_id = f'{local.date().isoformat()}::{slot}'
            prior = _read_jsonl(self.admissions_path)
            if any(row.get('admission_id') == admission_id for row in prior):
                return {'allowed': False, 'reason': 'slot_already_admitted', 'slot': slot, 'state': state}
            receipt = {
                'admission_id': admission_id,
                'admitted_at': local.astimezone(timezone.utc).isoformat(),
                'slot': slot,
                'target_per_day': state['target_per_day'],
                'recovery_mode': self._recovery_plan(local.date()) is not None,
                'produced_today_before': produced_today,
            }
            _append_jsonl(self.admissions_path, receipt)
            return {'allowed': True, 'reason': 'scheduled_slot_admitted', 'slot': slot, 'state': state, 'receipt': receipt}

    def validate_scheduled_admission(self, admission_id: str) -> dict:
        state = self.current_state()
        matches = [row for row in _read_jsonl(self.admissions_path) if row.get('admission_id') == admission_id]
        if len(matches) != 1:
            return {'allowed': False, 'reason': 'preclaimed_admission_missing', 'slot': None, 'state': state}
        receipt = matches[0]
        return {
            'allowed': True, 'reason': 'preclaimed_scheduled_slot',
            'slot': receipt.get('slot'), 'state': state, 'receipt': receipt,
        }

    def record_feedback(self, feedback: dict) -> tuple[dict, dict]:
        with self._lock():
            records = self.feedback()
            matches = [row for row in records if row.get('event_id') == feedback.get('event_id')]
            if matches:
                identity_keys = ('slug', 'commit', 'artifacts')
                if any(matches[0].get(key) != feedback.get(key) for key in identity_keys):
                    raise AdaptivePublishError('feedback event_id reused with different content')
                state = self.derive_state(records)
                _atomic_json(self.state_path, state)
                return matches[0], state
            _append_jsonl(self.feedback_path, feedback)
            records.append(feedback)
            state = self.derive_state(records)
            _atomic_json(self.state_path, state)
            return feedback, state

    def record_ceo_review_arrival(self, slug: str, payload_sha256: str, *, source: str | None = None) -> tuple[dict, dict]:
        # One Green for each article version actually delivered to CEO review.
        event_id = _sha256_bytes(f'ceo-review-arrival:{slug}:{payload_sha256}'.encode())
        feedback = {
            'schema_version': 1, 'event_id': event_id, 'slug': slug,
            'commit': '', 'evaluated_at': datetime.now(timezone.utc).isoformat(),
            'overall': 'green', 'evaluation_basis': 'ceo_review_arrival',
            'payload_sha256': payload_sha256, 'source':source, 'issues': [],
            'artifacts': {'payload_sha256': payload_sha256},
        }
        return self.record_feedback(feedback)

    def record_quality_control_failure(
        self, *, slug: str, commit: str, growth_run: dict, error: BaseException, issue: str,
    ) -> tuple[dict, dict]:
        if issue not in {'post_publish_evaluation_failed', 'feedback_task_bridge_failed'}:
            raise AdaptivePublishError(f'unsupported quality-control failure: {issue}')
        artifacts = {
            'growth_run_sha256': _sha256_bytes(_canonical_json({
                'published': growth_run.get('published'), 'commit': commit, 'slug': slug,
            }).encode('utf-8')),
        }
        event_id = _sha256_bytes(_canonical_json({
            'slug': slug, 'commit': commit, 'issue': issue, 'artifacts': artifacts,
        }).encode('utf-8'))
        feedback = {
            'schema_version': 1, 'event_id': event_id, 'slug': slug, 'commit': commit,
            'evaluated_at': datetime.now(timezone.utc).isoformat(), 'overall': 'red',
            'content_quality': {
                'grade': 'red', 'score': 0.0, 'review_findings': [],
                'qa_overall_pass': False, 'issues': [issue],
            },
            'topic_novelty': {
                'grade': 'unknown', 'score': None, 'nearest_slug': None, 'similarity': None,
            },
            'issues': [issue], 'canonical_feedback_required': True,
            'improvement_suggestions': [
                'Repair and verify the adaptive quality-control path before restoring publication.'
            ],
            'evaluation_error': f'{type(error).__name__}: {error}', 'artifacts': artifacts,
        }
        return self.record_feedback(feedback)

    def recover_verified_quality_control_fault(self) -> dict:
        """Reopen only after the exact failed task bridge and published QA pass."""
        state = self.current_state()
        fault = state.get('quality_control_fault')
        if not fault or state.get('ceo_alert_required'):
            return {'status': 'NO_RECOVERABLE_CONTROL_FAULT'}
        records = self.feedback()
        if not records or fault not in (records[-1].get('issues') or []):
            return {'status': 'FAULT_HISTORY_CHANGED'}
        failed = records[-1]
        slug, commit = str(failed.get('slug') or ''), str(failed.get('commit') or '')
        if not slug or not commit:
            return {'status': 'FAULT_HAS_NO_PUBLISHED_ARTICLE'}

        bridge_receipt = {'required': False}
        if fault == 'feedback_task_bridge_failed':
            # Replay the real, recorded published feedback to the original
            # deterministic Task ID. This MUST complete before clearing pause.
            original = next((row for row in reversed(records[:-1])
                             if row.get('slug') == slug and row.get('commit') == commit
                             and row.get('canonical_feedback_required') is True
                             and 'feedback_task_bridge_failed' not in (row.get('issues') or [])), None)
            if original is None:
                return {'status': 'MISSING_ORIGINAL_FEEDBACK'}
            from feedback_task_bridge import sync_feedback_to_task_event
            bridge_receipt = sync_feedback_to_task_event(
                feedback=original, controller_state=state, config=self.config)
            if not bridge_receipt.get('required') or not bridge_receipt.get('message_id'):
                return {'status': 'BRIDGE_RECEIPT_MISSING'}

        growth = {'published': True, 'commit': commit}
        reevaluation = evaluate_published_artifact(
            root=self.root, slug=slug, commit=commit, growth_run=growth,
            config=self.config, prior_feedback=records)
        if (reevaluation['overall'] != 'green'
                or not reevaluation['content_quality'].get('qa_overall_pass')
                or reevaluation.get('issues')):
            return {'status': 'PUBLISHED_ARTICLE_QA_STILL_FAILED',
                    'slug': slug, 'issues': reevaluation.get('issues') or []}

        recovery_receipt = {
            'source_fault_event_id': failed['event_id'],
            'reevaluation_event_id': reevaluation['event_id'],
            'verified_artifacts': reevaluation['artifacts'],
            'verified_task_message_id': bridge_receipt.get('message_id'),
        }
        event_id = _sha256_bytes(_canonical_json(recovery_receipt).encode('utf-8'))
        recovery_feedback = {
            **reevaluation, 'event_id': event_id,
            'evaluation_basis': 'quality_control_recovery',
            'control_recovery_receipt': recovery_receipt,
            'canonical_feedback_required': False,
        }
        recorded, after = self.record_feedback(recovery_feedback)
        return {'status': 'VERIFIED_RECOVERED' if not after['publish_paused'] else 'QUALITY_ALERT_STILL_PAUSED',
                'slug': slug, 'feedback_event_id': recorded['event_id'],
                'bridge_task_message_id': bridge_receipt.get('message_id'),
                'publish_paused': after['publish_paused']}


    def record_evaluation_failure(
        self, *, slug: str, commit: str, growth_run: dict, error: BaseException,
    ) -> tuple[dict, dict]:
        return self.record_quality_control_failure(
            slug=slug, commit=commit, growth_run=growth_run, error=error,
            issue='post_publish_evaluation_failed',
        )

    def record_bridge_failure(
        self, *, slug: str, commit: str, growth_run: dict, error: BaseException,
    ) -> tuple[dict, dict]:
        return self.record_quality_control_failure(
            slug=slug, commit=commit, growth_run=growth_run, error=error,
            issue='feedback_task_bridge_failed',
        )

    def evaluate_and_record(self, *, slug: str, commit: str, growth_run: dict) -> tuple[dict, dict]:
        prior = self.feedback()
        feedback = evaluate_published_artifact(
            root=self.root, slug=slug, commit=commit, growth_run=growth_run,
            config=self.config, prior_feedback=prior,
        )
        return self.record_feedback(feedback)
