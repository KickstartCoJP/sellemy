from __future__ import annotations
"""CEO-authorized legacy article remediation admission, using extracted local input.

Only existing growth-recovery jobs are used.  Source evidence is NOT a publish
approval: current Product/Writer/Reviewer/CEO gates retain authority.
"""
import hashlib
import json
import os
import re
import shutil
import tempfile
from pathlib import Path

from growth_recovery import (JOBS_ROOT, ROOT, load_job, job_dir, read_artifact,
                             write_artifact, set_stage)

DEFAULT_EXTRACTED = Path('/Users/kickstart/sellemy-revalidation/legacy436-current-scheme-input-20261115')
INNER = Path('drive-readback-20261014/final-consolidated-handoff-0336')
MARKER = 'legacy-repair.json'
BACKUP = 'legacy-original-20261115'
SLUG = re.compile(r'[a-z0-9][a-z0-9-]*\Z')


def source_root() -> Path:
    path = Path(os.environ.get('SELLEMY_LEGACY_LOCAL_INPUT', str(DEFAULT_EXTRACTED))).expanduser()
    return path / INNER


def _read_json(path: Path):
    return json.loads(path.read_text(encoding='utf-8'))


def candidates(root: Path | None = None) -> list[str]:
    root = root or source_root()
    accepted = _read_json(root / 'final-validation.json')
    article_dir = root / 'articles'
    slugs = sorted(p.name for p in article_dir.iterdir() if p.is_dir())
    if len(slugs) != accepted['accepted_bodies']:
        raise ValueError('extracted article count differs from signed handoff')
    if any(not SLUG.fullmatch(slug) for slug in slugs):
        raise ValueError('invalid local article slug')
    for slug in slugs:
        if not all((article_dir / slug / f).is_file()
                   for f in ('body.json', 'evidence.json', 'selection.json', 'article.html')):
            raise ValueError('incomplete extracted article: ' + slug)
    return slugs


def verify_local(root: Path | None = None) -> dict:
    root = root or source_root()
    hashes = _read_json(root / 'hashes.json')
    if not isinstance(hashes, dict) or len(hashes) < 2700:
        raise ValueError('invalid extracted evidence hash manifest')
    for relative, expected in hashes.items():
        path = (root / relative).resolve()
        if not path.is_relative_to(root.resolve()) or not path.is_file():
            raise ValueError('missing or escaped extracted file: ' + relative)
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError('extracted evidence mismatch: ' + relative)
    return {'verified_files': len(hashes), 'article_count': len(candidates(root))}


def source_acquisition_ready(evidence: dict) -> bool:
    """Legacy snapshots are eligible for Product QA only with cited product facts.

    This is an intake *prerequisite*, not semantic QA approval. Existing
    Product/Reviewer/CEO gates remain the sole acceptance authorities.
    """
    products = evidence.get('products') if isinstance(evidence, dict) else None
    return isinstance(products, list) and len(products) == 6 and all(
        isinstance(product, dict) and any(
            isinstance(source, dict)
            and source.get('verified') is True
            and str(source.get('excerpt') or '').strip()
            and str(source.get('url') or '').startswith('https://')
            for source in (product.get('sources') or [])
        ) for product in products
    )



def live_baseline_available(slug: str, category: str | None) -> bool:
    """Only *currently published* articles can enter published-article repair.

    A signed historical handoff can include obsolete or nonpublic slugs. Those
    are not a production publication and must never block the whole scheduler.
    """
    if category not in {'beauty', 'dailygoods', 'gadget'}:
        return False
    return all(p.is_file() for p in (
        ROOT / 'article' / category / (slug + '.html'),
        ROOT / 'data' / 'payloads' / (slug + '.json'),
        ROOT / 'data' / 'evidence' / (slug + '.json'),
    ))


def historical_category(root: Path, slug: str) -> str | None:
    body = _read_json(root / 'articles' / slug / 'body.json')
    return body.get('category') if isinstance(body, dict) else None


def has_pending(root: Path | None = None) -> bool:
    root = root or source_root()
    for slug in candidates(root):
        marker = read_artifact(slug, MARKER)
        if not isinstance(marker, dict):
            if not live_baseline_available(slug, historical_category(root, slug)):
                continue
            checkpoint = job_dir(slug) / 'state.json'
            if checkpoint.is_file():
                state = load_job(slug)
                if (state.get('status') != 'PUBLISHED'
                        and not (state.get('status') == 'DISCARDED' and
                                 'duplicate slug already exists' in str(state.get('discard_reason') or ''))):
                    continue
            return True
        state_path = job_dir(slug) / 'state.json'
        if state_path.is_file():
            state = load_job(slug)
            if (state.get('source') == 'legacy_repair' and
                    state.get('status') == 'ACTIVE' and
                    state.get('current_stage') == 'PLANNING_HOLD' and
                    marker.get('phase') == 'planning_required' and
                    marker.get('adapter_revision') != 'shared-product-v1'):
                return True
            if (state.get('source') == 'legacy_repair' and
                    state.get('status') == 'ACTIVE' and
                    state.get('current_stage') == 'PRODUCT_HOLD' and
                    not source_acquisition_ready(read_artifact(slug, 'evidence.json', {}))):
                return True
    return False


def _backup_original(slug: str) -> None:
    directory = job_dir(slug)
    backup = directory / BACKUP
    if backup.exists():
        if not (backup / 'state.json').is_file():
            raise ValueError('incomplete historical backup: ' + slug)
        return
    parent = directory.parent
    with tempfile.TemporaryDirectory(dir=parent, prefix='.legacy-copy-') as tmp:
        copy = Path(tmp) / 'snapshot'
        shutil.copytree(directory, copy)
        if not (copy / 'state.json').is_file():
            raise ValueError('historical job lacks state: ' + slug)
        os.replace(copy, backup)


def _bootstrap_published_job(slug: str, category: str) -> None:
    """Reconstruct a *published* existing article's recovery checkpoint.

    Legacy site publications predate growth-recovery jobs. Reuse their current
    article/evidence and never create a duplicate article or publication.
    """
    from growth_recovery import create_job, _save_state
    import subprocess
    payload_path = ROOT / 'data' / 'payloads' / (slug + '.json')
    evidence_path = ROOT / 'data' / 'evidence' / (slug + '.json')
    article_path = ROOT / 'article' / category / (slug + '.html')
    if not all(p.is_file() for p in (payload_path, evidence_path, article_path)):
        raise ValueError('published baseline files missing: ' + slug)
    payload = _read_json(payload_path)
    evidence = _read_json(evidence_path)
    if payload.get('slug') != slug or evidence.get('slug') != slug:
        raise ValueError('published baseline slug differs: ' + slug)
    if payload.get('category') != category or evidence.get('category') != category:
        raise ValueError('published baseline category differs: ' + slug)
    result = subprocess.run(
        ['git', 'log', '-1', '--format=%H', '--', str(article_path.relative_to(ROOT))],
        cwd=ROOT, capture_output=True, text=True, check=True)
    commit = result.stdout.strip()
    if not re.fullmatch(r'[0-9a-f]{40}', commit):
        raise ValueError('no original published article commit: ' + slug)
    topic = {'slug': slug, 'category': category, 'title': payload['h1'],
             'query': payload['h1'],
             'comparison_axes': evidence.get('comparison_axes') or []}
    job = create_job(topic=topic, evidence=evidence,
                     selection=evidence.get('selection') or {},
                     planning_provider={}, viability_probes=[],
                     source='legacy_published_baseline')
    write_artifact(slug, 'payload.json', payload)
    state = load_job(slug)
    state.update(status='PUBLISHED', current_stage='PUBLISHED',
                 next_retry_at=None, published_commit=commit)
    _save_state(state, event='LEGACY_PUBLISHED_BASELINE_RECOVERED',
                detail={'source_commit': commit})


def _restore_live_article_from_duplicate_discard(slug: str, state: dict) -> None:
    """The prior *job* was discarded as duplicate, but the site article is live.

    Preserve the discarded job unchanged in a backup, then establish a baseline
    for this already-published slug. Do not create a new site article.
    """
    from growth_recovery import _save_state
    import subprocess
    if state.get('status') != 'DISCARDED' or 'duplicate slug already exists' not in str(
            state.get('discard_reason') or ''):
        raise ValueError('not a recoverable published-duplicate job: ' + slug)
    category = state.get('category')
    article = ROOT / 'article' / category / (slug + '.html')
    current_payload = ROOT / 'data' / 'payloads' / (slug + '.json')
    current_evidence = ROOT / 'data' / 'evidence' / (slug + '.json')
    if not all(p.is_file() for p in (article, current_payload, current_evidence)):
        raise ValueError('discarded job is not a known live publication: ' + slug)
    if any(_read_json(p).get('slug') != slug for p in (current_payload, current_evidence)):
        raise ValueError('published duplicate baseline mismatch: ' + slug)
    result = subprocess.run(['git', 'log', '-1', '--format=%H', '--',
                             str(article.relative_to(ROOT))],
                            cwd=ROOT, capture_output=True, text=True, check=True)
    commit = result.stdout.strip()
    if not re.fullmatch(r'[0-9a-f]{40}', commit):
        raise ValueError('published duplicate commit is missing: ' + slug)
    _backup_original(slug)
    # This is a site-baseline reconciliation, not QA approval of the old job.
    write_artifact(slug, 'payload.json', _read_json(current_payload))
    write_artifact(slug, 'evidence.json', _read_json(current_evidence))
    state['status'] = 'PUBLISHED'
    state['current_stage'] = 'PUBLISHED'
    state['published_commit'] = commit
    state['next_retry_at'] = None
    _save_state(state, event='LEGACY_EXISTING_SITE_BASELINE_RESTORED',
                detail={'original_status': 'DISCARDED', 'site_commit': commit})


def import_one(root: Path | None = None) -> dict:
    root = root or source_root()
    for slug in candidates(root):
        marker = read_artifact(slug, MARKER)
        if isinstance(marker, dict):
            state = load_job(slug)
            if (state.get('source') == 'legacy_repair' and
                    state.get('status') == 'ACTIVE' and
                    state.get('current_stage') == 'PLANNING_HOLD' and
                    marker.get('phase') == 'planning_required' and
                    marker.get('adapter_revision') != 'shared-product-v1'):
                marker['adapter_revision'] = 'shared-product-v1'
                write_artifact(slug, MARKER, marker)
                set_stage(slug, 'PLANNING_PENDING', event='LEGACY_INPUT_ADAPTER_RETRY')
                return {'slug': slug, 'admitted': True, 'replanning': True,
                        'normalized_retry': True}
            if (state.get('source') == 'legacy_repair' and
                    state.get('status') == 'ACTIVE' and
                    state.get('current_stage') == 'PRODUCT_HOLD' and
                    not source_acquisition_ready(read_artifact(slug, 'evidence.json', {}))):
                marker['phase'] = 'planning_required'
                write_artifact(slug, MARKER, marker)
                set_stage(slug, 'PLANNING_PENDING', event='LEGACY_REPLAN_REQUESTED',
                          detail={'reason': 'old evidence lacks verified product sources'})
                return {'slug': slug, 'admitted': True, 'replanning': True}
            if state.get('status') == 'PUBLISHED' and marker.get('phase') in {
                    'initial_precheck', 'initial_reviewer'}:
                set_stage(slug, 'WRITER_PENDING', event='LEGACY_REPAIR_RESUMED')
                return {'slug': slug, 'admitted': True, 'resumed': True}
            continue
        # A historical export is not evidence that a page exists in today's
        # live site. Skip missing baselines without mutating any old record.
        if not live_baseline_available(slug, historical_category(root, slug)):
            continue
        article = root / 'articles' / slug
        historical = _read_json(article / 'evidence.json')
        # All legacy recovery is a theme-only rebuild, regardless of whether
        # historical sources happened to have passed an older evidence check.
        needs_planning = True
        if not (job_dir(slug) / 'state.json').exists():
            candidate = _read_json(article / 'body.json')
            category = candidate.get('category')
            if not isinstance(category, str):
                raise ValueError('legacy candidate category missing: ' + slug)
            _bootstrap_published_job(slug, category)
        state = load_job(slug)
        if state.get('status') == 'DISCARDED' and 'duplicate slug already exists' in str(
                state.get('discard_reason') or ''):
            _restore_live_article_from_duplicate_discard(slug, state)
            state = load_job(slug)
        if state.get('status') != 'PUBLISHED' or state.get('current_stage') != 'PUBLISHED':
            # No new slug, and never interrupt a separate unfinished article.
            continue
        payload = _read_json(article / 'body.json')
        evidence = historical
        selection = _read_json(article / 'selection.json')
        topic = read_artifact(slug, 'topic.json')
        if not isinstance(topic, dict) or topic.get('slug') != slug or payload.get('slug') != slug:
            raise ValueError('historical/current slug identity mismatch: ' + slug)
        if not needs_planning and (not isinstance(evidence, dict) or not isinstance(selection, dict)
                                   or evidence.get('slug') != slug or selection.get('slug') != slug):
            raise ValueError('historical/current slug identity mismatch: ' + slug)
        if not (ROOT / 'article' / state['category'] / (slug + '.html')).is_file():
            raise ValueError('historical article is missing from current site: ' + slug)
        if state['category'] != payload.get('category'):
            raise ValueError('historical/current category mismatch: ' + slug)
        from article_theme import product_theme
        theme = product_theme({**topic, 'title': payload.get('h1') or topic.get('title')})
        # The old article and all previous receipts are archived for auditing,
        # never consumed by the new Planner/Product/Writer pipeline.
        _backup_original(slug)
        for old in ('payload.json', 'evidence.json', 'selection.json',
                    'acceptance.json', 'qa.json', 'qa-certification.json',
                    'independent-quality-receipts.json', 'chat-publish-approval.json',
                    'gate-feedback.json', 'editorial-plan.json',
                    'editorial-plan-review.json', 'claim-qa-reuse.json'):
            path = job_dir(slug) / old
            if path.is_file():
                path.unlink()
        write_artifact(slug, 'topic.json', {
            'slug': slug, 'category': state['category'], 'product_theme': theme,
        })
        write_artifact(slug, 'product-search-progress.json', {
            'candidates': [], 'excluded_asins': [], 'queries': [],
            'reviewed_sets': [], 'researched_asins': [],
            'source_backfill_attempted': [], 'complete': False,
            'reuse_previous_products': False,
        })
        write_artifact(slug, MARKER, {
            'task_id': 'TASK-BU002-LEGACY-436-CONTINUOUS-RECOVERY-20261115',
            'phase': 'planning_required', 'adapter_revision': 'shared-product-v1',
            'original_published_commit': state.get('published_commit'),
        })
        write_artifact(slug, 'legacy-theme-only-rebuild.json', {
            'batch': 'theme-only-admission', 'theme': theme,
            'first_draft_completed': False,
            'audit_snapshot': BACKUP,
        })
        from growth_recovery import _save_state
        state['source'] = 'legacy_repair'
        _save_state(state, event='LEGACY_THEME_ONLY_SOURCE_BOUND')
        set_stage(slug, 'PLANNING_PENDING', event='LEGACY_THEME_ONLY_REBUILD_ADMITTED',
                  detail={'retained_theme': theme})
        return {'slug': slug, 'admitted': True, 'replanning': True,
                'theme_only': True}
    return {'admitted': False}



def replan_one(slug: str) -> dict:
    """Adapt an existing published article's Planning input to the shared pipeline.

    The input adapter owns no Product selection/QA. It preserves the published
    baseline and hands the single normalized topic to the regular Product role.
    """
    from planning_runtime import replan_published_topic
    from growth_recovery import _save_state

    state = load_job(slug)
    marker = read_artifact(slug, MARKER) or {}
    if (state.get('source') != 'legacy_repair' or state.get('status') != 'ACTIVE'
            or state.get('current_stage') != 'PLANNING_PENDING'
            or marker.get('phase') != 'planning_required'
            or not state.get('published_commit')):
        raise ValueError('published legacy Planning restart not authorized for ' + slug)
    old_topic = read_artifact(slug, 'topic.json') or {}
    from article_theme import product_theme
    # Theme is the ONLY durable editorial input from a legacy article.
    # Never read its old payload as a Planning input.
    theme = product_theme(old_topic)
    marker['adapter_revision'] = 'shared-product-v1'
    write_artifact(slug, MARKER, marker)
    try:
        topic, provider = replan_published_topic(slug=slug, category=state['category'],
                                                 product_theme_name=theme,candidate_first=True)
        if topic.get('slug') != slug or topic.get('category') != state['category']:
            raise ValueError('normalized Planning identity mismatch')
    except Exception as exc:
        from growth_recovery import provider_unavailable, defer_provider
        if provider_unavailable(exc):
            defer_provider(slug, role='planning', reason=str(exc))
            return {'slug':slug,'action':'deferred','reason':str(exc)[:500]}
        write_artifact(slug, 'legacy-planning-blocker.json', {
            'reason': f'{type(exc).__name__}: {exc}'[:1600],
            'next_action': 'fix Planning input before another attempt',
        })
        state = load_job(slug)
        state['current_stage'] = 'PLANNING_HOLD'
        state['next_retry_at'] = None
        _save_state(state, event='LEGACY_INPUT_ADAPTER_HOLD',
                    detail={'reason': str(exc)[:500]})
        return {'slug': slug, 'action': 'hold', 'reason': str(exc)[:500]}
    # Existing URL, slug, baseline evidence and published commit are untouched.
    # Only the next Product role may replace evidence after independent QA PASS.
    write_artifact(slug, 'topic.json', topic)
    write_artifact(slug, 'planning-provider.json', provider)
    write_artifact(slug, 'product-search-progress.json', {
        'candidates': [], 'excluded_asins': [], 'queries': [],
        'reviewed_sets': [], 'researched_asins': [],
        'source_backfill_attempted': [], 'complete': False,
        'reuse_previous_products': False,
    })
    write_artifact(slug, 'product-blocker.json', {
        'needs_product_reselection': True,
        'reasons': ['normalized existing article requires shared Product QA'],
    })
    write_artifact(slug, 'legacy-planning-blocker.json', {})
    marker['phase'] = 'regular_repair'
    write_artifact(slug, MARKER, marker)
    set_stage(slug, 'WRITER_PENDING', event='LEGACY_INPUT_ADAPTED')
    return {'slug': slug, 'action': 'product', 'normalized': True}


def precheck(slug: str) -> dict:
    from comparison_acceptance import product_issues
    from semantic_review import independent_review
    from editorial_plan import build_editorial_plan
    from growth_recovery import request_product_reselection
    marker = read_artifact(slug, MARKER) or {}
    phase = marker.get('phase')
    if phase == 'planning_required' and load_job(slug).get('current_stage') == 'WRITER_PENDING':
        # Recover a crash after accepted Product QA advanced to Writer but
        # before the legacy marker was finalized.
        evidence = read_artifact(slug, 'evidence.json')
        if isinstance(evidence, dict) and not product_issues(evidence):
            marker['phase'] = 'regular_repair'
            write_artifact(slug, MARKER, marker)
            return {'action': 'writer'}
    if phase == 'regular_repair':
        return {'action': 'writer'}
    if phase in {'initial_reviewer', 'review_running'}:
        return {'action': 'continue'}
    if phase != 'initial_precheck':
        raise ValueError('legacy precheck not requested: ' + slug)
    evidence = read_artifact(slug, 'evidence.json')
    issues = product_issues(evidence)
    if issues == ['independent acceptance missing']:
        evidence['product_acceptance'] = independent_review(evidence)
        write_artifact(slug, 'evidence.json', evidence)
        issues = product_issues(evidence)
    if issues:
        marker['phase'] = 'regular_repair'
        write_artifact(slug, MARKER, marker)
        request_product_reselection(slug, issues)
        return {'action': 'product', 'issues': issues}
    topic = read_artifact(slug, 'topic.json')
    write_artifact(slug, 'editorial-plan.json', build_editorial_plan(topic, evidence, ''))
    marker['phase'] = 'initial_reviewer'
    write_artifact(slug, MARKER, marker)
    return {'action': 'continue'}


def mark_review_started(slug: str) -> None:
    marker = read_artifact(slug, MARKER) or {}
    if marker.get('phase') not in {'initial_reviewer', 'review_running'}:
        raise ValueError('legacy review not ready: ' + slug)
    marker['phase'] = 'review_running'
    write_artifact(slug, MARKER, marker)


def finish_initial_review(slug: str) -> None:
    marker = read_artifact(slug, MARKER) or {}
    marker['phase'] = 'regular_repair'
    write_artifact(slug, MARKER, marker)


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--verify', action='store_true')
    parser.add_argument('--has-pending', action='store_true')
    args = parser.parse_args()
    if args.verify:
        print(json.dumps(verify_local(), ensure_ascii=False))
    elif args.has_pending:
        print('1' if has_pending() else '0')
    else:
        parser.error('choose a read-only action')

def resume_terminal_product_search(slug: str, request: dict) -> dict:
    """Re-enter normal Product for an existing published article, not Planning/admission."""
    import fcntl

    if not SLUG.fullmatch(slug):
        raise ValueError('invalid legacy article slug')
    if not (job_dir(slug) / 'state.json').is_file():
        raise ValueError('existing legacy job required')
    with (job_dir(slug) / '.product-recovery.lock').open('a') as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        return _resume_terminal_product_search_locked(slug, request)


def _resume_terminal_product_search_locked(slug: str, request: dict) -> dict:
    from comparison_acceptance import digest, normalized
    from growth_recovery import _iso, _save_state

    state = load_job(slug)
    revision = request.get('job_revision')
    if (state.get('source'), state.get('status'), state.get('current_stage')) != (
            'legacy_repair', 'FAILED', 'PRODUCT_FAILED'):
        raise ValueError('expected a terminal legacy Product job')
    if not revision or state.get('updated_at') != revision:
        raise ValueError('legacy Product job revision changed')
    if state.get('last_failure_code') not in {'UNCHANGED_PRODUCT_SEARCH', 'NEEDS_PRODUCT_RESELECTION'}:
        raise ValueError('failure is not an exhausted Product search')
    if not state.get('published_commit') or not live_baseline_available(slug, state.get('category')):
        raise ValueError('current published baseline required')
    marker = read_artifact(slug, MARKER, {}) or {}
    if marker.get('phase') != 'regular_repair':
        raise ValueError('existing legacy Product repair required')
    fingerprint = read_artifact(slug, 'product-attempt-fingerprint.json', {}) or {}
    if not fingerprint.get('signature') or fingerprint['signature'] != request.get('failure_signature'):
        raise ValueError('legacy Product failure fingerprint changed')
    reason = request.get('reason')
    variants = request.get('discovery_queries')
    if (not isinstance(reason, str) or not reason.strip()
            or not isinstance(variants, list) or not 1 <= len(variants) <= 2
            or any(not isinstance(q, str) or not normalized(q) or len(q) > 120 for q in variants)
            or len({normalized(q) for q in variants}) != len(variants)):
        raise ValueError('provide a reason and one or two distinct changed queries')
    variants = [q.strip() for q in variants]
    with (job_dir(slug) / 'history.jsonl').open() as stream:
        terminal = next((row for line in stream if (row := json.loads(line)).get('at') == revision), {})
    if (terminal.get('slug'), terminal.get('status'), terminal.get('current_stage')) != (
            slug, 'FAILED', 'PRODUCT_FAILED') or terminal.get('event') not in (
                'PRODUCT_NO_PROGRESS_FAILED', 'STAGE_FAILED'):
        raise ValueError('legacy Product failure history does not match')

    recovery_file = 'legacy-product-recovery.json'
    prior = read_artifact(slug, recovery_file, {}) or {}
    targets = ('topic.json', 'product-search-progress.json', 'product-blocker.json',
               'product-qa-remediation.json')
    current = {name: read_artifact(slug, name, {}) or {} for name in targets}
    if prior.get('job_revision') == revision:
        # An interrupted attempt is replayable only with the same frozen input.
        if (prior.get('failure_signature'), prior.get('queries'), prior.get('reason')) != (
                fingerprint['signature'], variants, reason.strip()):
            raise ValueError('different Product recovery input already staged')
        if any(current[name] not in (prior['before'][name], prior['after'][name]) for name in targets):
            raise ValueError('Product recovery artifacts changed before replay')
        transfer = prior
    else:
        topic = current['topic.json']
        theme = topic.get('product_theme')
        if (topic.get('slug'), topic.get('category')) != (slug, state.get('category')) or not isinstance(theme, str) or not theme.strip():
            raise ValueError('stored topic does not match the published article')
        progress = current['product-search-progress.json']
        used = [theme, topic.get('query') or '', *(topic.get('discovery_queries') or []),
                *(prior.get('attempted_queries') or [])]
        for query in progress.get('queries') or []:
            used.append((query.get('query') or '') if isinstance(query, dict) else str(query))
        if {normalized(q) for q in variants} & {normalized(q) for q in used}:
            raise ValueError('unchanged or previously attempted Product query')
        remediation = current['product-qa-remediation.json']
        exclusions = set(progress.get('excluded_asins') or []) | set(remediation.get('needs_remediation_asins') or [])
        next_topic = {k: v for k, v in topic.items() if k not in
                      ('_product_acceptance', '_verified_candidate_pool', '_accepted_selection_metadata',
                       '_accepted_selection_asins')}
        next_topic.update(candidate_first=True, discovery_queries=variants,
                          _legacy_product_recovery_queries=variants)
        after = {
            'topic.json': next_topic,
            'product-search-progress.json': {
                'candidates': [], 'excluded_asins': sorted(exclusions), 'queries': [],
                'reviewed_sets': list(progress.get('reviewed_sets') or []),
                'researched_asins': [], 'source_backfill_attempted': [],
                'reuse_previous_products': False, 'complete': False,
            },
            'product-blocker.json': {'needs_product_reselection': True, 'reasons': [reason.strip()]},
            'product-qa-remediation.json': {**remediation, 'writer_review_pending': False},
        }
        transfer = {'job_revision': revision, 'failure_signature': fingerprint['signature'],
                    'reason': reason.strip(), 'queries': variants,
                    'attempted_queries': sorted(set(q for q in [*used, *variants] if q)),
                    'before': current, 'after': after}
        write_artifact(slug, recovery_file, transfer)
    if load_job(slug) != state:
        raise ValueError('legacy Product job changed during recovery')
    for name in targets:
        write_artifact(slug, name, transfer['after'][name])
    # Until this final state write the ordinary scheduler cannot take the job.
    previous_count = int(state.get('consecutive_quality_failures') or 0)
    state.update(status='ACTIVE', current_stage='WRITER_PENDING', next_retry_at=_iso(),
                 consecutive_quality_failures=0, last_failure_code=None,
                 last_failure_class=None, last_failure_reason=None)
    state['quality_ng_by_gate'] = {**(state.get('quality_ng_by_gate') or {}), 'product': 0}
    state.pop('provider_retry', None)
    state.pop('legacy_writer_recovery_sha256', None)
    return _save_state(state, event='LEGACY_PRODUCT_SEARCH_RESUMED',
                       detail={'prior_job_revision': revision, 'prior_failure_signature': fingerprint['signature'],
                               'recovery_sha256': digest(transfer), 'prior_quality_streak': previous_count,
                               'queries': variants})

def resume_terminal_writer_product_return(slug: str, request: dict) -> dict:
    """Send a version-pinned Writer product concern to the existing Product verifier."""
    import fcntl
    from comparison_acceptance import digest, evidence_content, product_issues
    from growth_recovery import _iso, _save_state

    if not SLUG.fullmatch(slug) or not (job_dir(slug) / 'state.json').is_file():
        raise ValueError('existing legacy Writer job required')
    with (job_dir(slug) / '.writer-product-recovery.lock').open('a') as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        state = load_job(slug)
        revision = request.get('job_revision')
        if (state.get('source'), state.get('status'), state.get('current_stage'),
                state.get('last_failure_code')) != ('legacy_repair', 'FAILED', 'WRITER_FAILED', 'WRITER_BLOCKED'):
            raise ValueError('expected a current terminal Writer product concern')
        if revision != state.get('updated_at') or not state.get('published_commit') or not live_baseline_available(slug,state.get('category')):
            raise ValueError('current published Writer failure revision required')
        if read_artifact(slug, 'owner-quality-case.json', {}):
            raise ValueError('existing owner case must use its own route')
        if (read_artifact(slug, MARKER, {}) or {}).get('phase') != 'regular_repair':
            raise ValueError('existing legacy repair required')
        blocked = read_artifact(slug, 'writer-blocked.json', {}) or {}
        why = blocked.get('reasons') or []
        if (blocked.get('needs_product_reselection') is not True or not isinstance(why,list)
                or not all(isinstance(v,str) and v.strip() for v in why) or not why
                or digest(blocked) != request.get('writer_rejection_digest')
                or '; '.join(why)[:2000] != state.get('last_failure_reason')):
            raise ValueError('exact saved Writer product request required')
        with (job_dir(slug) / 'history.jsonl').open() as stream:
            terminal = next((row for line in stream if (row := json.loads(line)).get('at') == revision), {})
        detail = terminal.get('detail') or {}
        if (terminal.get('slug'), terminal.get('event'), terminal.get('status'), terminal.get('current_stage'),
                detail.get('stage'),detail.get('failure_code')) != (
                    slug,'STAGE_FAILED','FAILED','WRITER_FAILED','writer','WRITER_BLOCKED'):
            raise ValueError('Writer terminal history does not match')
        evidence = read_artifact(slug, 'evidence.json', {}) or {}
        if evidence.get('slug') != slug or product_issues(evidence) or digest(evidence) != request.get('evidence_digest'):
            raise ValueError('exact independently accepted Product baseline required')
        by_ref = {p['ref']:p['asin'] for p in evidence['products']}
        mentioned = {m.group(0) for value in why for m in re.finditer(r'(?<![A-Za-z0-9])p[1-6](?![A-Za-z0-9])',value,re.I)}
        refs = sorted({m.lower() for m in mentioned} & set(by_ref))
        # If the recorded concern does not use p-numbers, check the existing set,
        # not a guessed product. No replacement is accepted by this operation.
        refs = refs or sorted(by_ref)
        new_remediation = {'writer_review_pending': True, 'writer_refs': refs,
                           'writer_evidence_sha256': digest(evidence_content(evidence)),
                           'issues': why}
        new_blocker = {'needs_product_reselection': True, 'reasons': why}
        file = 'legacy-writer-product-return.json'
        staged = read_artifact(slug, file, {}) or {}
        if staged.get('revision') == revision:
            if staged.get('request') != request:
                raise ValueError('different Writer product return already staged')
            if (read_artifact(slug,'product-qa-remediation.json',{}) not in
                    (staged['before_product_remediation'],new_remediation)
                    or read_artifact(slug,'product-blocker.json',{}) not in
                    (staged['before_product_blocker'],new_blocker)):
                raise ValueError('Writer product return artifacts changed')
        else:
            staged = {'revision':revision,'request':request,
                      'before_product_remediation':read_artifact(slug,'product-qa-remediation.json',{}),
                      'before_product_blocker':read_artifact(slug,'product-blocker.json',{})}
            write_artifact(slug, file, staged)
        if load_job(slug) != state:
            raise ValueError('Writer job changed during recovery')
        write_artifact(slug,'product-qa-remediation.json',new_remediation)
        write_artifact(slug,'product-blocker.json',new_blocker)
        prior_count = int(state.get('consecutive_quality_failures') or 0)
        state.update(status='ACTIVE',current_stage='WRITER_PENDING',next_retry_at=_iso(),
                     consecutive_quality_failures=0,last_failure_code=None,last_failure_class=None,last_failure_reason=None)
        state['quality_ng_by_gate'] = {**(state.get('quality_ng_by_gate') or {}), 'writer':0}
        state.pop('provider_retry',None)
        state.pop('legacy_writer_recovery_sha256',None)
        return _save_state(state,event='LEGACY_WRITER_PRODUCT_CHECK_RESUMED',
                           detail={'prior_job_revision':revision,'prior_quality_streak':prior_count,
                                   'refs':refs,'writer_rejection_digest':digest(blocked)})
