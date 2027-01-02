"""Role-owned artifact work. Uses existing files and existing growth_recovery writers.

No new production artifact naming, schema, or persistence adapter is introduced.
"""
from __future__ import annotations
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'pipeline'))


def _interrupted_writer_ready(row):
    # A genuine runtime interruption can leave a fully evidenced draft in
    # QA_FAILED. Resume the normal Writer/Reviewer path once; no new QA trust.
    retry = row.get('provider_retry') or {}
    role = retry.get('role')
    if (row.get('source') != 'runtime' or row.get('status') != 'ACTIVE'
            or row.get('current_stage') not in {'QA_FAILED','WRITER_PENDING'}
            or row.get('review_id') or row.get('published_commit')
            or row.get('last_failure_code') != 'PROVIDER_TEMPORARILY_UNAVAILABLE'
            or row.get('last_failure_class') != 'runtime_infrastructure'
            or role not in {'writer','reviewer'}
            or (row.get('runtime_retries') or {}).get(role) != 1):
        return False
    from growth_recovery import read_artifact
    from comparison_acceptance import receipt_issues, verified_excerpt_issues
    from product_image_audit import valid_image_receipt
    evidence = read_artifact(row['slug'],'evidence.json',{}) or {}
    image = read_artifact(row['slug'],'product-image-audit.json',{}) or {}
    return (isinstance(evidence,dict) and not verified_excerpt_issues(evidence)
            and not receipt_issues(evidence.get('product_acceptance') or {},evidence)
            and valid_image_receipt(image,evidence.get('products',[])))


def _parallel_product_ready(row, now):
    from datetime import datetime
    from growth_recovery import _retry_role, read_artifact
    if ((row.get('source'), row.get('status'), row.get('current_stage'))
            != ('legacy_repair', 'ACTIVE', 'WRITER_PENDING') or not row.get('published_commit')
            or not row.get('updated_at') or _retry_role(row) != 'product'):
        return False
    try:
        if row.get('next_retry_at') and datetime.fromisoformat(row['next_retry_at']) > now:
            return False
    except (TypeError, ValueError):
        return False
    return (read_artifact(row['slug'], 'legacy-repair.json', {}) or {}).get('phase') == 'regular_repair'


def _inspect(slug: str, *, cache_only: bool, semantic_screen: bool = False) -> dict:
    from growth_role_business import GrowthRuntimeError, _reselect_products
    from comparison_acceptance import VERSION, product_issues
    from growth_recovery import (load_job, read_artifact, write_artifact, set_stage,
                                 request_product_reselection, product_search_progress)
    state = load_job(slug)
    retry = (state.get('provider_retry') or {}).get('role')
    if (state.get('current_stage') == 'DISCARDED'
            and str(state.get('discard_reason') or '').startswith('confirmed_published_purchase_conflict:')):
        return {'slug':slug,'action':'duplicate_discarded','reason':state['discard_reason']}
    if (state.get('source') == 'runtime' and state.get('status') == 'ACTIVE'
            and state.get('current_stage') in {'WRITER_PENDING','QA_FAILED'}
            and not state.get('review_id') and not state.get('published_commit')):
        from planning_runtime import confirmed_published_purchase_conflict
        conflict = confirmed_published_purchase_conflict(read_artifact(slug,'topic.json',{}) or {})
        if conflict:
            from growth_recovery import discard
            reason = 'confirmed_published_purchase_conflict:' + conflict['slug'] + ':' + conflict['purchase_key']
            # Normal discard event; no article, QA receipt or published data changes.
            discard(slug, reason)
            return {'slug':slug,'action':'duplicate_discarded','reason':reason}
    if (state.get('current_stage') == 'QA_FAILED'
            and state.get('legacy_writer_recovery_sha256')):
        return {'slug':slug,'action':'reviewer'}
    if state.get('current_stage') in {'WRITER_PENDING','QA_FAILED'} and retry == 'reviewer' and state.get('source')!='runtime':
        return {'slug':slug,'action':retry}

    # Approved stages consume the exact human authorization in their owner
    # process; do not re-enter Product/Writer or re-evaluate their QA receipts.
    if state.get('current_stage') in {'EYECATCH_PENDING', 'PUBLISH_PENDING'}:
        return {'slug': slug, 'action': 'designer' if state['current_stage'] == 'EYECATCH_PENDING' else 'publish'}
    if state.get('source') == 'runtime' and state.get('current_stage') in {'PLANNING_PENDING', 'PLANNING_HOLD'} and (read_artifact(slug, 'planning-restart-required.json', {}) or {}).get('required_stage') == 'PLANNING':
        return {'action': 'replan', 'slug': slug}
    if state.get('source') == 'legacy_repair' and state.get('current_stage') == 'PLANNING_PENDING':
        marker = read_artifact(slug, 'legacy-repair.json', {}) or {}
        blocker = read_artifact(slug, 'product-blocker.json', {}) or {}
        if marker.get('phase') == 'regular_repair' and blocker.get('needs_product_reselection'):
            # Crash after adapting the input but before the stage receipt was saved.
            set_stage(slug, 'WRITER_PENDING', event='LEGACY_INPUT_ADAPTER_RESUMED')
            return {'action': 'product', 'slug': slug}
        return {'action': 'replan', 'slug': slug}
    evidence = read_artifact(slug, 'evidence.json', {}) or {}
    topic = read_artifact(slug, 'topic.json', {}) or {}
    selection = read_artifact(slug, 'selection.json', {}) or {}
    details = {'topic': topic, 'selection': selection,
               'selected_asins': [p.get('asin') for p in evidence.get('products', [])],
               'candidate_count': len(evidence.get('products', []))}
    blocker = read_artifact(slug, 'product-blocker.json', {}) or {}
    progress=product_search_progress(slug)
    if state.get('source')=='runtime' and (not isinstance(progress,dict) or 'commit_pending' in progress):
        return {**details,'action':'product'}
    if state.get('source')=='runtime' and topic.get('candidate_first') and not evidence.get('products'):
        from comparison_acceptance import blocked
        from fresh_review_count import POLICY
        progress=read_artifact(slug,'product-search-progress.json',{}) or {}
        if not progress.get('fresh_in_progress'):
            write_artifact(slug,'product-search-progress.json',{**progress,'fresh_in_progress':True,
                'reuse_previous_products':False,'complete':False,'candidates':progress.get('candidates') or [],
                'resume_stage':progress.get('resume_stage') or 'product'})
            write_artifact(slug,'topic.json',{**topic,'review_count_policy':POLICY})
        if not blocker.get('needs_product_reselection'):
            write_artifact(slug,'product-blocker.json',blocked(['fresh Product checkpoint incomplete']))
        return {**details,'action':'product'}
    if blocker.get('needs_product_reselection'):
        if state.get('source')=='runtime':
            return {**details,'action':'product'}
        # An exact current-product reject must not be cleared by the old PASS.
        remediation=read_artifact(slug,'product-qa-remediation.json',{}) or {}
        if remediation.get('writer_review_pending') is True:
            return {**details, 'action': 'product'}
        exact_return=(remediation.get('exact_review_return') is True
                      and bool(set(remediation.get('needs_remediation_asins') or []) & set(details['selected_asins'])))
        # A normalized published input must pass the shared Product role; old
        # article approval is not approval of the newly planned selection.
        if (read_artifact(slug, 'product-search-progress.json', {}) or {}).get('reuse_previous_products') is False:
            return {**details, 'action': 'product'}
        acceptance = evidence.get('product_acceptance') or {}
        if not exact_return and len(evidence.get('products') or []) == 6 and acceptance.get('contract_version') != VERSION:
            from semantic_review import independent_review
            fresh = independent_review(evidence)
            evidence['product_acceptance'] = fresh
            issues = product_issues(evidence)
            write_artifact(slug, 'contract-revalidation.json', {
                'previous_version': acceptance.get('contract_version'),
                'current_version': VERSION,
                'result': 'BLOCKED' if issues else 'ACCEPTED',
                'issues': issues,
            })
            if not issues:
                write_artifact(slug, 'evidence.json', evidence)
                write_artifact(slug, 'product-blocker.json', {})
                set_stage(slug, 'WRITER_PENDING', event='EXISTING_PRODUCTS_REVALIDATED')
                return {**details, 'action': 'continue'}
            checks = (fresh.get('review') or {}).get('products') or []
            if len(checks) == 6 and all(isinstance(c, dict) and c.get('adequate_facts') is True
                                        and c.get('topic_fit') is True for c in checks):
                from growth_recovery import hold_product_review_conflict
                hold_product_review_conflict(slug, reasons=issues,
                    pinned_asins=[p['asin'] for p in evidence['products']])
                raise GrowthRuntimeError(f'independent review conflict held for {slug}')
        # Legacy recovery jobs can remain WRITER_PENDING with the same exhausted
        # candidate pool. Convert the unchanged search into the existing
        # PRODUCT_HOLD state instead of re-running the identical search each tick.
        if (state.get('current_stage') == 'WRITER_PENDING'
                and state.get('last_failure_code') == 'NEEDS_PRODUCT_RESELECTION'
                and read_artifact(slug, 'product-attempt-fingerprint.json', None)):
            request_product_reselection(slug, blocker.get('reasons') or ['candidate pool exhausted; return to Planning'])
            current = load_job(slug)
            if current.get('current_stage') in {'PRODUCT_HOLD', 'PRODUCT_FAILED'}:
                raise GrowthRuntimeError(f'planning_restart_required for {slug}')
        if not exact_return and evidence.get('product_acceptance') and not product_issues(evidence):
            write_artifact(slug, 'product-blocker.json', {})
            progress = read_artifact(slug, 'product-search-progress.json', {}) or {}
            progress['complete'] = True
            write_artifact(slug, 'product-search-progress.json', progress)
            return {**details, 'action': 'continue'}
        return {**details, 'action': 'product'}
    stage = state.get('current_stage')
    if stage in {'WRITER_PENDING', 'QA_FAILED'}:
        if semantic_screen and not cache_only:
            from semantic_purchase_intent import screen_unreviewed_ready
            conflict=screen_unreviewed_ready(slug,state,topic,evidence)
            if conflict:
                from growth_recovery import discard
                discard(slug,conflict)
                return {'slug':slug,'action':'duplicate_discarded','reason':conflict}
        from growth_role_business import product_image_audit_required, saved_product_image_audit
        if product_image_audit_required(slug) and not saved_product_image_audit(slug,evidence):
            return {**details,'action':'product'}
        # If the last draft failed exclusively on image/diagnostic conditions,
        # re-run independent QA on the unchanged draft, not Writer.
        if state.get('source')=='runtime':
            from growth_recovery import reviewer_resume
            marker=reviewer_resume(slug)
            if retry=='reviewer' or marker:
                return {**details,'action':'reviewer','review_metadata':(marker or {}).get('metadata') or {}}
        if product_image_audit_required(slug):
            from qa import QA_REQUIRED_FLAGS
            qa=read_artifact(slug,'qa.json',{}) or {}
            failed={k for k in QA_REQUIRED_FLAGS if qa.get(k) is False}
            if (qa.get('product_image_audit_pass') is False and not failed
                    and read_artifact(slug,'payload.json',{}) and read_artifact(slug,'editorial-plan.json',{})):
                return {**details,'action':'reviewer'}
        return {**details, 'action': 'writer'}
    if stage in {'CHAT_REVIEW_PENDING', 'COO_REVIEW_PENDING'}:
        return {**details, 'action': 'coo_review'}
    if stage == 'PUBLISHED':
        return {**details, 'action': 'published', 'commit': str(state.get('published_commit') or '')}
    raise GrowthRuntimeError(f'non-retryable recovery state for {slug}: {stage}')


def _plan(*, provided: list | None, exclude: list[str], semantic_screen: bool = False) -> dict:
    from planning_runtime import discover_candidates, rank_candidates, planning_purchase_key
    from growth_recovery import NoFreshTheme, STATE_ROOT, state_path, _append_jsonl, utcnow
    from analytics_feedback import load_feedback
    from datetime import datetime, timedelta, timezone
    feedback = load_feedback()
    # The existing 24h guard still covers actual attempts and QA dispositions.
    # Planning-only rejection receipts are diagnostic/advisory, not new attempts.
    recent=set()
    advisory_slugs=set()
    advisory_themes=set()
    cutoff=datetime.now(timezone.utc)-timedelta(hours=24)
    for path in (STATE_ROOT/'fresh-topic-attempts.jsonl', STATE_ROOT/'product-qa-dispositions.jsonl'):
        if not path.exists():
            continue
        for line in path.read_text(encoding='utf-8').splitlines():
            try:
                event=json.loads(line)
                at=datetime.fromisoformat(event.get('at',''))
                if at < cutoff or not event.get('slug'):
                    continue
                if event.get('status')=='PLANNING_SEMANTIC_UNCERTAIN':
                    continue
                if event.get('status')=='PLANNING_REJECTED':
                    advisory_slugs.add(event['slug'])
                    if event.get('product_theme'):
                        advisory_themes.add(event['product_theme'])
                else:
                    recent.add(event['slug'])
            except (ValueError,TypeError):
                continue
    seen_slugs=set()
    seen_themes=set()
    rejected_slugs=set(exclude)|recent|advisory_slugs
    rejected_themes=set(advisory_themes)
    # Replenish only after all proposals were excluded, and only while the
    # provider produces new themes. Existing role timeout remains the bound.
    # One selected theme still owns exactly one scheduled job.
    malformed_refill_used=False
    semantic_batches=0
    while True:
        source=provided if provided is not None else discover_candidates(
            candidate_first=True,excluded_slugs=rejected_slugs,
            rejected_themes=rejected_themes,replenish=bool(seen_slugs or malformed_refill_used))
        invalid_positions=getattr(source,'invalid_slug_positions',())
        for position in invalid_positions:
            _append_jsonl(STATE_ROOT/'fresh-topic-attempts.jsonl',{
                'at':utcnow().isoformat(),'status':'PLANNING_INVALID_INPUT',
                'reason':'invalid_slug_format','candidate_index':position})
        if provided is None and invalid_positions and not source and not malformed_refill_used:
            malformed_refill_used=True
            continue
        rejections=[]
        ranked=rank_candidates(source,feedback,rejections=rejections)
        candidates=[]
        for c in ranked:
            reasons=[]
            if c['slug'] in exclude:
                reasons.append('explicit_exclusion')
            if c['slug'] in recent:
                reasons.append('attempted_within_24h')
            if state_path(c['slug']).exists():
                reasons.append('existing_job_slug')
            if reasons:
                rejections.append({'slug':c['slug'],'product_theme':c.get('product_theme',''),'reasons':reasons})
            else:
                candidates.append(c)
        if semantic_screen and candidates:
            semantic_batches+=1
            from planning_runtime import PlanningError
            from semantic_purchase_intent import screen, IntentScreenError
            try:
                candidates, semantic_dispositions = screen(candidates)
            except IntentScreenError as exc:
                # Runtime/transport failures are not a duplicate decision.
                raise PlanningError(str(exc)) from exc
            for row in semantic_dispositions:
                if row['reasons']==['semantic_uncertain']:
                    _append_jsonl(STATE_ROOT/'fresh-topic-attempts.jsonl',{
                        'at':utcnow().isoformat(),'status':'PLANNING_SEMANTIC_UNCERTAIN',**row})
                    # Replenish another candidate without writing a terminal
                    # denial or carrying an uncertain exclusion into tomorrow.
                    rejected_slugs.add(row['slug'])
                    rejected_themes.add(row['product_theme'])
                else:
                    rejections.append(row)
        for row in rejections:
            _append_jsonl(STATE_ROOT/'fresh-topic-attempts.jsonl',{
                'at':utcnow().isoformat(),'status':'PLANNING_REJECTED',**row})
            rejected_slugs.add(row['slug'])
            if row.get('product_theme'):
                rejected_themes.add(row['product_theme'])
        if candidates:
            return {'candidates':candidates,'provider':getattr(source,'provider_metadata',None),
                    'candidate_slugs':[c['slug'] for c in candidates]}
        if provided is not None:
            raise NoFreshTheme('supplied planning candidates contain no eligible unattempted theme')
        if semantic_screen and semantic_batches>=2:
            raise NoFreshTheme('two semantic planning batches contained no clearly novel topic')
        novel=False
        for row in source:
            slug=row.get('slug')
            theme=planning_purchase_key(row, str(row.get('product_theme') or ''))
            if slug and theme and slug not in seen_slugs and theme not in seen_themes:
                novel=True
            seen_slugs.add(slug)
            seen_themes.add(theme)
        if not novel:
            raise NoFreshTheme('planning replenishment repeated excluded themes without a novel candidate')


def _create_job(*, cache_only: bool, candidates: list, provider: dict | None,
                admission: dict | None, intent_screen_required: bool = False) -> dict:
    from growth_role_business import (_git, select_viable_topic,
                                      select_six, build_evidence)
    from analytics_feedback import load_feedback
    from growth_recovery import create_job, STATE_ROOT, _append_jsonl, utcnow, read_artifact, write_artifact
    base_head = _git('rev-parse', 'HEAD')
    feedback = load_feedback()
    if not candidates:
        raise ValueError('fresh create requires one topic')
    # One candidate per 15-minute role. Record the attempt before external
    # search/QA calls so a hard timeout still leaves a usable diagnostic.
    candidate = candidates[0]
    if intent_screen_required and not cache_only:
        from planning_runtime import PlanningError
        from semantic_purchase_intent import validate_receipt, IntentScreenError, IntentSnapshotChanged, screen
        try:
            try:
                validate_receipt(candidate)
            except IntentSnapshotChanged:
                # A concurrent catalog/admission update is not a terminal
                # rejection. Recheck the selected candidate once, before any
                # external product request or durable job creation.
                checked,dispositions=screen([candidate])
                if not checked:
                    raise IntentScreenError('fresh candidate no longer clearly novel')
                candidate=checked[0]
                candidates=[candidate]
                validate_receipt(candidate)
        except IntentScreenError as exc:
            raise PlanningError(str(exc)) from exc
    checkpointed = candidate.get('candidate_first') is True and not cache_only
    if checkpointed:
        from comparison_acceptance import blocked
        from fresh_review_count import POLICY
        from growth_recovery import state_path,load_job
        slug=candidate['slug']
        if state_path(slug).exists():
            raise ValueError('fresh topic already has a durable job; resume existing job')
        candidate={**candidate,'review_count_policy':POLICY}
        # Persist before any external calls. A crash is resumable via ordinary Product role.
        job=create_job(topic=candidate,evidence={'slug':slug,'products':[]},selection={},
                       planning_provider=provider,viability_probes=[],admission=admission)
        write_artifact(slug,'product-search-progress.json',{'fresh_in_progress':True,'reuse_previous_products':False,
                      'complete':False,'candidates':[],'resume_stage':'product'})
        write_artifact(slug,'product-blocker.json',blocked(['fresh Product/Planner checkpoint incomplete']))
    _append_jsonl(STATE_ROOT / 'fresh-topic-attempts.jsonl', {
        'at': utcnow().isoformat(), 'slug': candidate['slug'],
        'status': 'STARTED', 'candidate_count': len(candidates),
        'searches_per_axis_limit': None if candidate.get('candidate_first') else 2,
        'candidate_pool_limit': 30 if candidate.get('candidate_first') else None})
    try:
        topic, products, probes = select_viable_topic(
            [candidate], feedback, cache_only=cache_only,
            regenerate_after_supplied=False,fresh_review_policy=True)
    except Exception as exc:
        _append_jsonl(STATE_ROOT / 'fresh-topic-attempts.jsonl', {
            'at': utcnow().isoformat(), 'slug': candidate['slug'],
            'status': 'FAILED', 'error_type': type(exc).__name__,
            'error': str(exc), 'stage': 'product_or_grouping',
            'query': candidate.get('query'), 'product_theme': candidate.get('product_theme'),
            'resume_stage': 'product_or_planner',
            'viability_probes': getattr(exc, 'viability_probes', [])})
        if checkpointed:
            from growth_role_business import ProductSelectionError
            from candidate_first import GroupingBlocked
            from growth_recovery import handle_role_failure,discard
            current=read_artifact(slug,'product-search-progress.json',{}) or {}
            probes=getattr(exc,'viability_probes',[])
            write_artifact(slug,'viability-probes.json',probes)
            if (isinstance(exc,GroupingBlocked) and exc.shortage
                    and admission and admission.get('allowed')
                    and load_job(slug).get('current_stage')=='PRODUCT_HOLD'
                    and len(probes)==1 and probes[0].get('slug')==slug
                    and probes[0].get('grouping_block',{}).get('shortage') is True
                    and not probes[0]['grouping_block'].get('missing_verified_product_evidence')):
                # A verified shortage is a terminal outcome for this slot's
                # candidate, not a provider retry. Keep the held job and its
                # original receipt for audit; the coordinator can offer the
                # same admission to exactly one different candidate.
                return {'slug':slug,'slot_candidate_shortage':True,'viability_probes':probes}
            if not isinstance(exc,ProductSelectionError):
                handle_role_failure('fresh_create',slug,exc,before=job)
                # Return the resumable job to the coordinator instead of a rejection receipt.
                return {'slug':slug,'base_head':base_head,'planning_provider':provider,'topic':candidate,
                        'viability_probes':getattr(exc,'viability_probes',[]),'deferred':True,'admission':admission}
            discard(slug,'fresh topic did not pass selection: '+str(exc))
        raise
    _append_jsonl(STATE_ROOT / 'fresh-topic-attempts.jsonl', {
        'at': utcnow().isoformat(), 'slug': candidate['slug'],
        'status': 'PRODUCT_QA_ACCEPTED', 'viability_probes': probes})
    topic.pop('_planning_provider_metadata', None)
    candidate_pool=topic.pop('_verified_candidate_pool',None)
    accepted_asins = topic.pop('_accepted_selection_asins', None)
    accepted_selection = topic.pop('_accepted_selection_metadata', None)
    if accepted_asins and accepted_selection:
        by_asin = {p['asin']: p for p in products}
        selected = [by_asin[a] for a in accepted_asins]
        selection = accepted_selection
    else:
        selected, selection = select_six(products, topic, feedback)
    evidence = build_evidence(topic, selected, selection)
    from comparison_acceptance import product_issues
    issues = product_issues(evidence)
    if issues:
        raise ValueError('approved product evidence changed before job creation: ' + '; '.join(issues))
    job = create_job(topic=topic, evidence=evidence, selection=selection,
                     planning_provider=provider, viability_probes=probes,
                     save_planning_provider=True)
    slug = job['slug']
    if checkpointed:
        from growth_role_business import commit_fresh_product_selection
        commit_fresh_product_selection(slug,topic=topic,evidence=evidence,selection=selection,probes=probes,pool=candidate_pool or products)
    elif candidate_pool is not None and not read_artifact(slug,'product-search-progress.json',None):
        write_artifact(slug,'product-search-progress.json',{'candidates':candidate_pool,'complete':True})
    return {'slug': slug, 'base_head': base_head,
            'planning_provider': provider, 'viability_probes': probes,
            'topic': topic,
            'admission': admission}


def _recheck_one_product_hold() -> dict:
    """Advance one existing product hold using only valid independent QA."""
    from datetime import datetime, timedelta, timezone
    from growth_recovery import (all_jobs, read_artifact, write_artifact,
                                 set_stage, STATE_ROOT, _append_jsonl, utcnow)
    from comparison_acceptance import product_issues
    from semantic_review import independent_review
    records_path = STATE_ROOT / 'product-hold-rechecks.jsonl'
    recent = set()
    cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
    if records_path.exists():
        for line in records_path.read_text(encoding='utf-8').splitlines():
            try:
                item = json.loads(line)
                if datetime.fromisoformat(item['at']) > cutoff:
                    recent.add(item['slug'])
            except (KeyError, ValueError, TypeError):
                continue
    rows = [x for x in all_jobs() if x.get('status') == 'ACTIVE'
            and x.get('current_stage') == 'PRODUCT_HOLD'
            and x['slug'] not in recent
            and x.get('source')!='runtime']
    for row in sorted(rows, key=lambda x: (x.get('updated_at') or '', x['slug'])):
        slug = row['slug']
        evidence = read_artifact(slug, 'evidence.json', {}) or {}
        products = evidence.get('products') or []
        if len(products) != 6:
            continue
        # Product QA determines suitability. Missing optional source detail
        # alone is not a reason for an accepted job to remain in PRODUCT_HOLD.
        # Persist the attempt before external calls; a timed-out reviewer is
        # not taken as approval and will be retried on another day.
        _append_jsonl(records_path, {'at': utcnow().isoformat(),
                                     'slug': slug, 'status': 'STARTED'})
        receipt = evidence.get('product_acceptance') or {}
        if product_issues(evidence):
            try:
                receipt = independent_review(evidence)
            except Exception as exc:
                _append_jsonl(records_path, {'at': utcnow().isoformat(),
                                             'slug': slug, 'status': 'REVIEW_ERROR',
                                             'error_type': type(exc).__name__})
                return {'slug': slug, 'status': 'REVIEW_ERROR'}
        candidate = {**evidence, 'product_acceptance': receipt}
        issues = product_issues(candidate)
        if issues:
            review = (receipt.get('review') or {}) if isinstance(receipt, dict) else {}
            if review.get('status') == 'BLOCKED' and review.get('needs_product_reselection') is True:
                # A fresh independent Product QA has rejected the same
                # products. This is a terminal quality failure, not a job
                # to retry forever. Reviewer errors remain on HOLD instead.
                from growth_recovery import finalize_rechecked_product_failure
                finalize_rechecked_product_failure(slug, issues)
                _append_jsonl(records_path, {'at': utcnow().isoformat(),
                                             'slug': slug, 'status': 'FAILED', 'issues': issues})
                return {'slug': slug, 'status': 'FAILED', 'issues': issues}
            _append_jsonl(records_path, {'at': utcnow().isoformat(),
                                         'slug': slug, 'status': 'STILL_HELD',
                                         'issues': issues})
            return {'slug': slug, 'status': 'STILL_HELD', 'issues': issues}
        write_artifact(slug, 'evidence.json', candidate)
        write_artifact(slug, 'product-blocker.json', {})
        # Old article-specific QA/CEO review authorizations do not follow a
        # new draft, and already-approved content is not included here.
        set_stage(slug, 'WRITER_PENDING', event='PRODUCT_HOLD_RECHECK_ACCEPTED')
        _append_jsonl(records_path, {'at': utcnow().isoformat(),
                                     'slug': slug, 'status': 'RESUMED'})
        return {'slug': slug, 'status': 'RESUMED'}
    return {'status': 'NO_HOLD_TO_RECHECK'}


def _commit_planning(slug: str, *, provider: dict | None, admission: dict | None) -> dict:
    from growth_recovery import write_artifact, record_execution
    from codex_provider import PLANNING_SURFACE, record_context_quality
    write_artifact(slug, 'planning-provider.json', provider or {})
    from amazon_search_retry import mark_restarted
    mark_restarted(slug)
    if admission and admission.get('allowed'):
        receipt = admission.get('receipt') or {}
        write_artifact(slug, 'scheduled-admission.json', {
            'admission_id': receipt.get('admission_id'), 'slot': admission.get('slot'),
            'admitted_at': receipt.get('admitted_at')})
    metadata = ((provider or {}).get('codex_runtime') or {})
    if metadata:
        record_execution(slug=slug, role='planning', event_type='turn',
                         stage='planning', metadata=metadata)
        record_execution(slug=slug, role='planning', event_type='success',
                         stage='planning', metadata=metadata)
        record_context_quality(ROOT, PLANNING_SURFACE, True,
                               session_id=metadata.get('session_id'))
    return {'planning_committed': True}


def _ceo_reconcile(*, published: bool) -> dict:
    from growth_role_business import _reconcile_ceo_audit_delivery
    from growth_recovery import all_jobs, read_artifact, write_artifact
    result = {}
    if published:
        try:
            from operating_profile import normal_profile
            if normal_profile():
                config = json.loads((ROOT / 'config' / 'operating-profile.json').read_text())
                if config.get('ceo_failed_ten_enabled') is True:
                    from ceo_failure_bridge import submit_failed_ten_inspection
                    for item in all_jobs():
                        slug = item.get('slug')
                        if not slug or read_artifact(slug, 'ceo-inspection-delivered.json', None):
                            continue
                        request = read_artifact(slug, 'ceo-inspection-required.json', None)
                        if request:
                            try:
                                receipt = submit_failed_ten_inspection(request)
                                write_artifact(slug, 'ceo-inspection-delivered.json', receipt)
                            except Exception as exc:
                                result.setdefault('ceo_inspection_errors', []).append(
                                    f'{slug}:{type(exc).__name__}:{exc}')
        except Exception as exc:
            result['ceo_inspection_reconcile_error'] = f'{type(exc).__name__}:{exc}'
    try:
        _reconcile_ceo_audit_delivery(result)
    except Exception as exc:
        result['postpublish_ceo_reconcile_error'] = type(exc).__name__
    if published:
        try:
            from ceo_audit_feedback import reconcile_feedback
            from pathlib import Path
            import os
            canonical = Path(os.environ.get('SELLEMY_AI_OS_CANONICAL_ROOT',
                            str(Path.home() / 'Library/Application Support/AIManagementOS/canonical')))
            result['postpublish_ceo_feedback'] = reconcile_feedback(
                canonical_root=canonical, jobs=all_jobs(),
                read_artifact=read_artifact, write_artifact=write_artifact)
        except Exception as exc:
            result['postpublish_ceo_feedback_error'] = type(exc).__name__
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--role', choices=(
        'writer', 'reviewer', 'review_reset', 'product', 'inspect', 'designer', 'publish', 'postpublish', 'ceo_reconcile',
        'planning', 'planning_commit', 'fresh_create', 'product_hold_recheck', 'quality_control_recovery', 'product_qa_disposition', 'already_published', 'slot_compensation', 'recovery', 'report', 'state_queue', 'scheduler', 'legacy_admit', 'legacy_replan', 'ceo_replan', 'legacy_precheck', 'legacy_review_finish', 'legacy_writer_resume', 'legacy_product_resume', 'legacy_writer_product_resume', 'coo_recovery_stage'), required=True)
    parser.add_argument('--slug', default='')
    parser.add_argument('--cache-only', action='store_true')
    args = parser.parse_args()
    request = json.loads(sys.stdin.read() or '{}')
    from growth_role_business import (_reselect_products, _post_publish,
                                      _reconcile_already_published_jobs)
    result = {}
    provider_role = {'writer':'writer','reviewer':'reviewer','product':'product','designer':'designer',
                     'legacy_replan':'planning','ceo_replan':'planning'}.get(args.role)
    retry_before = None
    failure_before = None
    failure_slug = ''
    try:
        if args.slug and args.role in {'writer','reviewer','product','inspect'}:
            from growth_recovery import load_job
            from unified_article_review import coo_returned_slugs
            state = load_job(args.slug)
            if coo_returned_slugs([state]):
                action = 'coo_review' if args.role=='inspect' else 'skipped'
                print(json.dumps({'ok':True,'result':{'slug':args.slug,'action':action,
                    'reason':'coo_recovery_owner','stage':state['current_stage'],
                    'updated_at':state['updated_at']}},ensure_ascii=False))
                return
        from growth_recovery import role_job_identity,role_failure_snapshot,ROLE_FAILURE_ROUTES,recover_quality_transition
        if args.role in ROLE_FAILURE_ROUTES:
            failure_slug=role_job_identity(args.role,args.slug,request)
            recovered=recover_quality_transition()
            if recovered and recovered.get('slug')==failure_slug and args.role!='inspect':
                print(json.dumps({'ok':False,'error':'previous quality disposition recovered; inspect current stage',
                    'result':{'failure_disposition':{'recorded':True,'stage':recovered['current_stage']}}}))
                raise SystemExit(2)
            failure_before=role_failure_snapshot(failure_slug)
        if args.role=='planning':
            from growth_recovery import provider_wait_deadlines,all_jobs
            if 'planning' in provider_wait_deadlines(all_jobs()):
                raise RuntimeError('provider cooldown pending')
        pinned = request.get('parallel_recovery_revision') if args.role == 'product' else None
        if pinned is not None:
            from growth_recovery import load_job, utcnow
            from legacy_article_recovery import SLUG
            if not isinstance(pinned, str) or not SLUG.fullmatch(args.slug):
                raise ValueError('invalid pinned Product request')
            state = load_job(args.slug)
            if state.get('updated_at') != pinned or not _parallel_product_ready(state, utcnow()):
                print(json.dumps({'ok': True, 'result': {'slug': args.slug, 'action': 'skipped',
                    'stage': state['current_stage'], 'updated_at': state['updated_at']}}))
                return
            attempt=request.get('parallel_attempt_id')
            if attempt:
                import growth_recovery as recovery
                recovery._PARALLEL_PRODUCT_ATTEMPT=attempt
                recovery._save_state({**state,'parallel_product_attempt':attempt},event='PINNED_PRODUCT_STARTED',
                    detail={'revision':pinned,'attempt_id':attempt})
        if provider_role and args.slug:
            from growth_recovery import load_job, defer_if_provider_waiting, _retry_role
            state = load_job(args.slug)
            retry_before = state.get('provider_retry')
            # A resumed Product invocation can own the interrupted Planner step.
            if args.role=='product' and _retry_role(state)=='planning':
                provider_role='planning'
            if args.role=='designer' and _retry_role(state)=='reviewer':
                provider_role='reviewer'
            if defer_if_provider_waiting(args.slug, provider_role):
                raise RuntimeError('provider cooldown pending')
        if args.role == 'inspect' and args.slug:
            from growth_recovery import load_job, _retry_role, defer_if_provider_waiting
            state = load_job(args.slug)
            retry_role=_retry_role(state)
            if retry_role in {'product','planning'}:
                retry_before = state.get('provider_retry')
                if defer_if_provider_waiting(args.slug, retry_role):
                    raise RuntimeError('provider cooldown pending')
        if args.role == 'writer':
            from role_execution_writer import writer
            result = writer(args.slug)
        elif args.role == 'coo_recovery_stage':
            from coo_direct_recovery import stage
            result = stage(args.slug, request)
        elif args.role == 'legacy_writer_resume':
            from growth_recovery import resume_legacy_writer_draft
            saved = resume_legacy_writer_draft(args.slug, request=request)
            result = {'slug': args.slug, 'current_stage': saved['current_stage'],
                      'job_revision': saved['updated_at']}
        elif args.role == 'legacy_product_resume':
            from legacy_article_recovery import resume_terminal_product_search
            saved = resume_terminal_product_search(args.slug, request)
            result = {'slug': args.slug, 'current_stage': saved['current_stage'],
                      'job_revision': saved['updated_at']}
        elif args.role == 'legacy_writer_product_resume':
            from legacy_article_recovery import resume_terminal_writer_product_return
            saved = resume_terminal_writer_product_return(args.slug, request)
            result = {'slug': args.slug, 'current_stage': saved['current_stage'],
                      'job_revision': saved['updated_at']}
        elif args.role == 'review_reset':
            from role_execution_writer import reset_review_artifacts
            result = reset_review_artifacts(args.slug)
        elif args.role == 'reviewer':
            from role_execution_writer import reviewer
            result = reviewer(args.slug, request.get('metadata') or {})
        elif args.role == 'product':
            run = pinned is None or _inspect(args.slug, cache_only=args.cache_only)['action'] == 'product'
            if run:
                from growth_recovery import read_artifact, product_search_progress
                from growth_role_business import product_image_audit_required, ensure_product_images
                blocker=read_artifact(args.slug,'product-blocker.json',{}) or {}
                progress=product_search_progress(args.slug)
                if not isinstance(progress,dict) or 'commit_pending' in progress:
                    from growth_role_business import commit_fresh_product_selection
                    commit_fresh_product_selection(args.slug)
                elif blocker.get('needs_product_reselection') or not product_image_audit_required(args.slug):
                    _reselect_products(args.slug, cache_only=args.cache_only)
                else:
                    ensure_product_images(args.slug)
            if pinned is not None:
                current = load_job(args.slug)
                result = {'slug': args.slug, 'action': 'attempted' if run else 'skipped',
                          'stage': current['current_stage'], 'updated_at': current['updated_at']}
        elif args.role == 'inspect':
            result = _inspect(args.slug, cache_only=args.cache_only, semantic_screen=True)
        elif args.role == 'designer':
            from role_execution_publish import designer
            result = designer(args.slug)
        elif args.role == 'publish':
            from role_execution_publish import publish
            result = publish(args.slug)
        elif args.role == 'postpublish':
            from adaptive_publish import AdaptivePublishController
            result = dict(request.get('growth_run') or {})
            result['published'] = True
            result['commit'] = request['commit']
            _post_publish(AdaptivePublishController(ROOT), result, args.slug, request['commit'])
        elif args.role == 'ceo_reconcile':
            result = _ceo_reconcile(published=request.get('publish', False))
        elif args.role == 'planning':
            result = _plan(provided=request.get('planning_candidates'),
                           exclude=request.get('exclude') or [], semantic_screen=True)
        elif args.role == 'planning_commit':
            result = _commit_planning(args.slug, provider=request.get('provider'),
                                      admission=request.get('admission'))
        elif args.role == 'product_qa_disposition':
            from growth_recovery import STATE_ROOT, _append_jsonl, utcnow
            from comparison_acceptance import blocked
            probes = request.get('viability_probes') or []
            if len(probes) != 1 or not probes[0].get('slug'):
                raise ValueError('QA requires one identifiable attempted topic')
            probe = probes[0]
            # Transport/search failures are operational HOLD, not a quality rejection.
            # No 6-product set / unavailable sources are research HOLD, not a
            # proven quality rejection. A semantic BLOCK needs explicit evidence.
            acceptance = probe.get('acceptance') or {}
            reasons_text = ' '.join(acceptance.get('reasons') or []) if isinstance(acceptance, dict) else ''
            proven = any(marker in reasons_text.lower() for marker in (
                'machine duplicate', 'same manufacturer series', 'contradicts confirmed duplicate pair',
                'product does not fit the topic', 'proved duplicate'))
            decision = 'BLOCKED' if proven else 'HOLD'
            acceptance = probe.get('acceptance') or {}
            reasons = (acceptance.get('reasons') if isinstance(acceptance, dict) else None) or [
                f"Only {probe.get('candidate_count', 0)} of 6 required products passed evidence collection"]
            receipt = {'at': utcnow().isoformat(), 'role': 'product_qa',
                       'slug': probe['slug'], 'decision': decision,
                       'qa': blocked(reasons) if decision == 'BLOCKED' else {'status': 'HOLD', 'reasons': [probe['error']] if probe.get('error') else reasons},
                       'viability_probes': probes}
            _append_jsonl(STATE_ROOT / 'product-qa-dispositions.jsonl', receipt)
            result = receipt
        elif args.role == 'product_hold_recheck':
            result = _recheck_one_product_hold()
        elif args.role == 'quality_control_recovery':
            from adaptive_publish import AdaptivePublishController
            result = AdaptivePublishController(ROOT).recover_verified_quality_control_fault()
        elif args.role == 'fresh_create':
            result = _create_job(cache_only=args.cache_only,
                                 candidates=request['candidates'],
                                 provider=request.get('provider'),
                                 admission=request.get('admission'), intent_screen_required=True)
        elif args.role == 'legacy_admit':
            from legacy_article_recovery import import_one
            result = import_one()
        elif args.role == 'legacy_replan':
            from legacy_article_recovery import replan_one
            result = replan_one(args.slug)
        elif args.role == 'ceo_replan':
            from ceo_review_replanning import replan_one
            result = replan_one(args.slug)
        elif args.role == 'legacy_precheck':
            from legacy_article_recovery import precheck
            result = precheck(args.slug)
        elif args.role == 'legacy_review_finish':
            from legacy_article_recovery import finish_initial_review
            finish_initial_review(args.slug)
            result = {'finished': True}
        elif args.role == 'scheduler':
            from adaptive_publish import AdaptivePublishController
            scheduler = AdaptivePublishController(ROOT)
            operation = request.get('operation')
            if operation == 'current_state':
                result = scheduler.current_state()
            elif operation == 'admit_scheduled':
                result = scheduler.admit_scheduled()
            elif operation == 'validate_scheduled_admission':
                result = scheduler.validate_scheduled_admission(request['admission_id'])
            elif operation == 'reschedule_after_failure':
                result = scheduler.reschedule_after_failure(failed_slot=request['failed_slot'])
            else:
                raise ValueError(f'invalid scheduler operation: {operation}')
        elif args.role == 'state_queue':
            if request.get('lane') == 'coo-review-intake':
                from coo_direct_recovery import consume_pending
                transfers, _ = consume_pending(only_returned_runtime=True)
                result = {'coo_direct_recovery': transfers}
            else:
                from growth_recovery import eligible_job, all_jobs, provider_wait_roles
                transfers, excluded = [], set()
                if request.get('lane') == 'production':
                    from coo_direct_recovery import consume_pending
                    transfers, excluded = consume_pending()
                due = (eligible_job(lane=request.get('lane'), excluded_slugs=excluded) if excluded
                       else eligible_job(lane=request.get('lane')))
                rows=all_jobs()
                if request.get('lane')!='publication':
                    from unified_article_review import coo_returned_slugs
                    excluded |= coo_returned_slugs(rows)
                unfinished = [job for job in rows if job.get('status') == 'ACTIVE' and job['slug'] not in excluded
                              and job.get('current_stage') not in {
                                  'CHAT_REVIEW_PENDING', 'COO_REVIEW_PENDING', 'OWNER_EYECATCH_PENDING'}]
                waiting = set() if request.get('lane') == 'publication' else provider_wait_roles(unfinished)
                result = {'eligible': due, 'unfinished': unfinished, 'provider_wait_roles': sorted(waiting)}
                if transfers:
                    result['coo_direct_recovery'] = transfers
                if request.get('lane') == 'production' and due and not ({'planning','product'} & waiting):
                    from grouping_full_restoration import ready_recovery_count
                    recovery_count=ready_recovery_count(due)
                    if recovery_count:
                        result['grouping_recovery_due']={'slug':due['slug'],'verified_candidates':recovery_count-1}
                if request.get('lane') == 'production' and due and 'product' not in waiting:
                    from growth_recovery import near_complete_source_count
                    verified = near_complete_source_count(due)
                    if verified >= 4:
                        result['near_complete_source_recovery'] = {'slug': due['slug'], 'verified_candidates': verified}
                if (request.get('lane') == 'production' and due
                        and (due.get('provider_retry') or {}).get('role') not in waiting
                        and _interrupted_writer_ready(due)):
                    result['interrupted_writer_recovery'] = {'slug': due['slug']}
                if request.get('lane') == 'production' and request.get('include_legacy_product_batch'):
                    from growth_recovery import utcnow
                    from role_stage_client import PRODUCT_BATCH_LIMIT
                    now = utcnow()
                    batch = []
                    if due and 'product' not in waiting and _parallel_product_ready(due, now):
                        batch = [due]
                        for row in sorted(unfinished, key=lambda item: (item.get('updated_at') or '', item['slug'])):
                            if len(batch) >= PRODUCT_BATCH_LIMIT:
                                break
                            if row['slug'] != due['slug'] and _parallel_product_ready(row, now):
                                batch.append(row)
                    result['legacy_product_batch'] = [{k: row[k] for k in ('slug', 'updated_at')} for row in batch]
        elif args.role == 'already_published':
            result = {'slugs': _reconcile_already_published_jobs()}
        elif args.role == 'recovery':
            from growth_recovery import recover_legacy_failed_jobs, recover_provider_holds
            if request.get('interrupted_role'):
                from growth_recovery import handle_role_failure,role_job_identity
                operation=request['interrupted_role']
                slug=role_job_identity(operation,args.slug,request.get('original_request'))
                before=request.get('before')
                pinned=(request.get('original_request') or {}).get('parallel_recovery_revision')
                current=role_failure_snapshot(slug) if pinned else None
                attempt=(request.get('original_request') or {}).get('parallel_attempt_id')
                owned=bool(attempt and current and current.get('parallel_product_attempt')==attempt)
                if pinned and (not before or before.get('updated_at')!=pinned
                        or not current or (current.get('updated_at')!=pinned and not owned)):
                    # A pinned peer may have advanced before the child started.
                    # Never overwrite that newer revision with a stale failure.
                    result={'failure_disposition':{'recorded':True,'stage':'stale_parallel_request'}}
                else:
                    result={'failure_disposition':handle_role_failure(operation,slug,
                        RuntimeError(str(request.get('reason') or 'role process interrupted')),
                        before=before,process_interrupted=True)}
            else:
                result = {'recovered_legacy_failed': recover_legacy_failed_jobs(),
                          'recovered_provider_holds':recover_provider_holds()}
                if request.get('resume_grouping_snapshot') is True:
                    try:
                        from grouping_full_restoration import restore_all
                        from grouping_snapshot_recovery import recover_one
                        result['grouping_full_restoration']=restore_all()
                        result['grouping_snapshot_recovery']=recover_one()
                    except Exception as exc:
                        # Optional pre-admission repair must not interrupt the
                        # ordinary lane or an already-authorized publication.
                        result['grouping_snapshot_recovery']={'status':'recovery_error','reason':str(exc)[:500]}
        elif args.role == 'report':
            from growth_role_business import _write_json
            path = Path(request['path']).resolve()
            _write_json(path, request['result'])
        elif args.role == 'slot_compensation':
            from growth_recovery import write_artifact
            write_artifact(args.slug, 'slot-compensation.json', request)
        print(json.dumps({'ok': True, 'result': result}, ensure_ascii=False, default=str))
    except Exception as exc:
        # The common boundary covers the entire owning role, including IO
        # before/after model calls. Existing legacy policy remains unchanged.
        from growth_recovery import (provider_unavailable,defer_provider,load_job,
            handle_role_failure,ROLE_FAILURE_ROUTES,role_failure_snapshot)
        try:
            state=role_failure_snapshot(failure_slug)
            if args.role in ROLE_FAILURE_ROUTES and (not state or state.get('source')=='runtime'):
                if str(exc)!='provider cooldown pending':
                    disposition=handle_role_failure(args.role,failure_slug,exc,before=failure_before)
                    if disposition:
                        result['failure_disposition']=disposition
            elif state and provider_unavailable(exc):
                role=ROLE_FAILURE_ROUTES.get(args.role)
                if role and state.get('status')=='ACTIVE' and state.get('provider_retry')==retry_before:
                    defer_provider(failure_slug,role=role,reason=str(exc))
        except Exception as failure_error:
            # If storage itself is unavailable, surface the inability to persist
            # the disposition; never claim a retry was successfully recorded.
            result['failure_persistence_error']=f'{type(failure_error).__name__}: {failure_error}'
        if getattr(exc, 'viability_probes', None):
            result['viability_probes'] = exc.viability_probes
        print(json.dumps({'ok': False, 'error': str(exc),
                          'error_type': type(exc).__name__, 'result': result}, ensure_ascii=False))
        raise SystemExit(2) from exc


if __name__ == '__main__':
    main()
