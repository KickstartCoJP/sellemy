"""Sellemy progress coordinator.

Business-artifact reads, writes, creation, review and publication occur in
separate role processes. The coordinator handles only scheduling and job state.
"""
from __future__ import annotations

import argparse
import os
from datetime import datetime, timezone
from pathlib import Path

from growth_recovery import load_job, discard
from publish_gate import require_publishing_enabled, PublishGateError
from role_stage_client import execute_role, execute_product_batch, RoleStageFailure

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / 'data' / 'growth_last_run.json'


class GrowthRuntimeError(RuntimeError):
    pass


def _execute_job(slug: str, result: dict, *, cache_only: bool = False, lane: str | None = None,
                 parallel_product_recovery=()) -> str | None:
    # Do not inspect, read, or write business artifacts here; each Role does it.
    while True:
        state = load_job(slug)
        result['recovery_state'] = state
        try:
            inspected = execute_role('inspect', slug, cache_only=cache_only)
            for key in ('topic', 'selection', 'selected_asins', 'candidate_count'):
                if key in inspected:
                    result[key] = inspected[key]
            action = inspected['action']
            if action == 'continue':
                continue
            if action == 'product':
                peers = [(p['slug'], p['updated_at']) for p in parallel_product_recovery if p['slug'] != slug]
                parallel_product_recovery = ()
                if peers:
                    batch = execute_product_batch(slug, peers, cache_only=cache_only)
                    result['parallel_product_recovery'] = [
                        {'slug': candidate, **({'error': str(outcome)} if isinstance(outcome, Exception)
                                              else {'receipt': outcome})}
                        for candidate, outcome in batch.items() if candidate != slug]
                    if isinstance(batch[slug], Exception):
                        raise RoleStageFailure(str(batch[slug]))
                else:
                    execute_role('product', slug, cache_only=cache_only)
                continue
            if action == 'replan':
                receipt = execute_role('legacy_replan' if state.get('source') == 'legacy_repair' else 'ceo_replan', slug)
                if receipt.get('action') == 'deferred':
                    result['status'] = 'provider_deferred'
                    return None
                if receipt.get('action') == 'hold':
                    result['status'] = 'planning_research_hold'
                    result['held_slug'] = slug
                    return None
                if receipt.get('action') not in {'product', 'writer'}:
                    raise GrowthRuntimeError('replanning adapter did not return a common pipeline stage')
                continue
            if action == 'reviewer':
                receipt = execute_role('reviewer', slug, request={'metadata': inspected.get('review_metadata') or {}})
                if receipt.get('review_passed') is not True:
                    raise GrowthRuntimeError('reviewer omitted pass receipt')
                continue
            if action == 'writer':
                if state.get('current_stage') == 'WRITER_PENDING' and state.get('status') == 'ACTIVE':
                    # The legacy role owns all artifact access; the coordinator
                    # only dispatches the precheck and regular Reviewer stages.
                    if state.get('source') == 'legacy_repair':
                        precheck = execute_role('legacy_precheck', slug)
                        if precheck.get('action') == 'product':
                            continue
                        if precheck.get('action') == 'continue':
                            try:
                                receipt = execute_role('reviewer', slug, request={'metadata': {}})
                            finally:
                                execute_role('legacy_review_finish', slug)
                            if receipt.get('review_passed') is True:
                                continue
                            raise GrowthRuntimeError('legacy Reviewer did not return PASS')
                reset = execute_role('review_reset', slug)
                if reset.get('review_authorizations_revoked') is not True:
                    raise GrowthRuntimeError('review gate reset did not acknowledge revocation')
                writer_receipt = execute_role('writer', slug)
                if writer_receipt.get('writer_ready') is not True:
                    raise GrowthRuntimeError('writer omitted ready receipt')
                reviewer_receipt = execute_role('reviewer', slug, request={
                    'metadata': writer_receipt.get('metadata') or {}
                })
                if reviewer_receipt.get('review_passed') is not True:
                    raise GrowthRuntimeError('reviewer omitted pass receipt')
                continue
            if action == 'duplicate_discarded':
                result['status'] = 'confirmed_duplicate_discarded_before_product'
                result['duplicate_reason'] = inspected.get('reason')
                result['published'] = False
                return None
            if action in {'coo_review','ceo_review'}:
                result['status'] = 'awaiting_coo_final_review' if action == 'coo_review' else 'awaiting_chatgpt_final_review'
                result['published'] = False
                return None
            if action == 'designer':
                result.update(execute_role('designer', slug))
                if lane == 'production':
                    result['status'] = 'ready_for_publication'
                    return None
                continue
            if action == 'publish':
                if lane == 'production':
                    result['status'] = 'ready_for_publication'
                    return None
                receipt = execute_role('publish', slug)
                result.update(receipt)
                return str(receipt['commit'])
            if action == 'published':
                if lane == 'production':
                    result['status'] = 'ready_for_publication'
                    return None
                return str(inspected['commit'])
            raise GrowthRuntimeError(f'unknown Role stage action: {action}')
        except RoleStageFailure as exc:
            raise GrowthRuntimeError(str(exc)) from exc

def _publication_tick(result: dict, *, cache_only: bool = False) -> dict:
    # Reconcile existing audit deliveries independently of new production.
    try:
        result.update(execute_role('ceo_reconcile', request={'publish': True}))
    except RoleStageFailure as exc:
        result['ceo_reconcile_error'] = str(exc)
    # Separate stop control at worker entry, not per-article QA.
    try:
        require_publishing_enabled(ROOT)
    except PublishGateError:
        result['status'] = 'publication_paused_by_switch'
        return result
    state = execute_role('scheduler', request={'operation': 'current_state'})
    result['controller_before'] = state
    if state.get('quality_control_fault') and not state.get('ceo_alert_required'):
        try:
            result['quality_control_recovery'] = execute_role('quality_control_recovery')
            state = execute_role('scheduler', request={'operation': 'current_state'})
        except RoleStageFailure as exc:
            result['quality_control_recovery_error'] = str(exc)
    if state.get('publish_paused'):
        result['status'] = 'publication_paused'
        return result
    queue = execute_role('state_queue', request={'lane': 'publication'})
    job = queue.get('eligible')
    if not job:
        result['status'] = 'publication_no_eligible_job'
        return result
    slug = job['slug']
    result['recovery_slug'] = slug
    result['recovery_mode'] = True
    # A publication worker must never call upstream production roles.
    receipt = execute_role('publish', slug)
    result.update(receipt)
    result.update({'commit': str(receipt['commit']), 'published': True, 'status': 'published'})
    try:
        result.update(execute_role('postpublish', slug, request={'commit': result['commit'], 'growth_run': result}))
    except RoleStageFailure as exc:
        result.update({'status':'published_feedback_failed','postpublish_error':str(exc)})
    return result


def run(*, publish: bool, cache_only: bool = False, report_path: Path | None = REPORT,
        planning_candidates: list[dict] | None = None, scheduled: bool = False,
        controller: object | None = None,
        recovery_only: bool = False, lane: str | None = None) -> dict:
    result: dict = {
        'started_at': datetime.now(timezone.utc).isoformat(),
        'route': ['recovery_queue', 'continuous_planning', 'product_selection',
                  'writer', 'local_qa', 'machine_qa', 'chatgpt_final_review',
                  'eyecatch', 'publish'],
        'published': False,
    }
    if recovery_only and (not publish or scheduled):
        raise ValueError('recovery-only requires publish without scheduled admission')
    if publish and lane is None:
        require_publishing_enabled(ROOT)
    if lane == 'coo-review-intake':
        if not publish or scheduled or recovery_only or cache_only:
            raise ValueError('COO review intake is a standalone supervised lane')
        return execute_role('state_queue', request={'lane':'coo-review-intake'})
    if lane == 'publication':
        try:
            return _publication_tick(result, cache_only=cache_only)
        except Exception as exc:
            result.update({'status':'blocked_before_publish','blocker':f'{type(exc).__name__}: {exc}'})
            raise
        finally:
            result['finished_at'] = datetime.now(timezone.utc).isoformat()
            if report_path is not None:
                execute_role('report', request={'path':str(report_path),'result':result})
    if lane != 'production':
        try:
            result.update(execute_role('ceo_reconcile', request={'publish': publish}))
        except RoleStageFailure as exc:
            result['ceo_reconcile_error'] = str(exc)
    if controller is not None:
        raise ValueError('Runtime cannot execute an in-process controller with artifact access')
    try:
        controller_state = {} if lane == 'production' else execute_role('scheduler', request={'operation': 'current_state'})
        if lane != 'production':
            result['controller_before'] = controller_state
        if publish and lane != 'production' and controller_state.get('quality_control_fault') and not controller_state.get('ceo_alert_required'):
            try:
                result['quality_control_recovery'] = execute_role('quality_control_recovery')
                controller_state = execute_role('scheduler', request={'operation': 'current_state'})
            except RoleStageFailure as exc:
                result['quality_control_recovery_error'] = str(exc)
        if publish and lane != 'production' and controller_state['publish_paused']:
            result['status'] = 'paused_by_controller'
            return result
        if publish and scheduled and lane != 'production':
            claimed = os.environ.get('SELLEMY_PRECLAIMED_ADMISSION_ID', '').strip()
            decision = (execute_role('scheduler', request={
                            'operation': 'validate_scheduled_admission', 'admission_id': claimed}) if claimed
                        else execute_role('scheduler', request={'operation': 'admit_scheduled'}))
            result['controller_decision'] = decision
            if not decision['allowed']:
                result['status'] = 'skipped_by_controller'
                return result
        if publish:
            result.update(execute_role('recovery',request={'resume_grouping_snapshot':True})
                          if lane=='production' and not cache_only else execute_role('recovery'))
            if lane != 'production':
                reconciled = execute_role('already_published').get('slugs', [])
                if reconciled:
                    result['reconciled_already_published'] = reconciled
        else:
            result['recovered_legacy_failed'] = []

        def create_fresh() -> str:
            # One claimed slot can try one replacement only after an exact
            # content shortage. A provider/search failure never opens it again.
            decision=result.get('controller_decision') or {}
            can_refill=(publish and scheduled and not cache_only and lane=='production'
                        and decision.get('allowed') and planning_candidates is None)
            exclude=[]
            for attempt in range(2 if can_refill else 1):
                try:
                    planned=execute_role('planning', request={
                        'planning_candidates':planning_candidates, 'exclude':exclude})
                except RoleStageFailure as exc:
                    if exclude and exc.details.get('error_type')=='NoFreshTheme':
                        result['status']='product_research_hold'
                        return ''
                    raise
                if exclude and (not planned['candidates'] or planned['candidates'][0].get('slug') in exclude):
                    result['status']='product_research_hold'
                    return ''
                try:
                    created = execute_role('fresh_create', cache_only=cache_only,
                        request={'candidates': planned['candidates'],
                                 'provider': planned.get('provider'),
                                 'admission': result.get('controller_decision') if scheduled else None})
                except RoleStageFailure as exc:
                    probes = exc.details.get('viability_probes') or []
                    result.setdefault('viability_probes', []).extend(probes)
                    if not probes:
                        # A Role error is not permission to reject a topic.
                        raise
                    qa = execute_role('product_qa_disposition', request={'viability_probes': probes})
                    result['product_qa_disposition'] = qa
                    if qa['decision'] == 'BLOCKED':
                        result['status'] = 'qa_rejected_topic'
                    elif qa['decision'] == 'HOLD':
                        result['status'] = 'product_research_hold'
                    else:
                        raise GrowthRuntimeError('unexpected product QA decision')
                    return ''
                if created.get('slot_candidate_shortage') is True:
                    result.setdefault('viability_probes', []).extend(created.get('viability_probes') or [])
                    slug=created.get('slug')
                    if can_refill and attempt==0 and slug and planned['candidates'][0].get('slug')==slug:
                        exclude=[slug]
                        result['same_slot_rejected_candidate']=slug
                        continue
                    result['status']='product_research_hold'
                    return ''
                result.update({key: value for key, value in created.items() if key != 'slug'})
                if created.get('deferred'):
                    result['status']='provider_deferred'
                    return ''
                execute_role('planning_commit', created['slug'], request={
                    'provider': planned.get('provider'),
                    'admission': result.get('controller_decision') if scheduled else None})
                return created['slug']

        # One legacy product hold is rechecked per normal recovery cycle.
        # Scheduled production slots prioritize their own admitted job.
        if publish and not scheduled and not recovery_only:
            try:
                result['product_hold_recheck'] = execute_role('product_hold_recheck')
            except RoleStageFailure as exc:
                result['product_hold_recheck_error'] = str(exc)
        queue_request = {'lane':lane} if lane else None
        if lane == 'production' and recovery_only and not cache_only:
            queue_request['include_legacy_product_batch'] = True
        queue = execute_role('state_queue', request=queue_request) if lane else execute_role('state_queue')
        recovery = queue.get('eligible')
        # Admit at most one waiting legacy input per recovery-only cycle,
        # even when other due jobs exist. Otherwise a perpetually eligible
        # Writer job can starve every PLANNING_HOLD indefinitely. The queue
        # still chooses the next job with the original stage priorities.
        if publish and not scheduled and 'planning' not in queue.get('provider_wait_roles', []):
            admitted = execute_role('legacy_admit')
            if admitted.get('admitted'):
                result['legacy_repair_admission'] = admitted
                queue = execute_role('state_queue', request=queue_request) if lane else execute_role('state_queue')
                recovery = queue.get('eligible')
        unfinished = queue.get('unfinished') or []
        fresh_wait = set(queue.get('provider_wait_roles', [])) & {'planning','product'}
        # A due, already-approved image job must complete before another
        # fresh Planner admission. Keep the existing production Designer and
        # publication lanes separate; do not reserve or consume a fresh slot.
        approved_image_due = bool(recovery and recovery.get('current_stage') == 'EYECATCH_PENDING')
        if lane == 'production' and scheduled and approved_image_due:
            result['approved_image_priority'] = recovery['slug']
        near = queue.get('near_complete_source_recovery') or {}
        near_due = bool(recovery and not fresh_wait and near.get('slug') == recovery.get('slug')
                        and recovery.get('current_stage') == 'WRITER_PENDING'
                        and 4 <= near.get('verified_candidates', 0) <= 6)
        if lane == 'production' and scheduled and near_due:
            result['near_complete_source_priority'] = near
        writer_resume = queue.get('interrupted_writer_recovery') or {}
        writer_due = bool(recovery and writer_resume.get('slug') == recovery.get('slug')
                          and recovery.get('current_stage') in {'QA_FAILED','WRITER_PENDING'})
        if lane == 'production' and scheduled and writer_due:
            result['interrupted_writer_priority'] = writer_resume
        restored=queue.get('grouping_recovery_due') or {}
        restored_due=bool(recovery and not fresh_wait and restored.get('slug')==recovery.get('slug')
                          and recovery.get('current_stage')=='WRITER_PENDING')
        if lane=='production' and scheduled and restored_due:
            result['grouping_recovery_priority']=restored
        if (lane == 'production' and scheduled and not recovery_only and not fresh_wait
                and not approved_image_due and not near_due and not writer_due and not restored_due):
            decision = execute_role('scheduler', request={'operation':'admit_scheduled'})
            result['controller_decision'] = decision
            if decision['allowed']:
                recovery = None
        if recovery:
            slug = recovery['slug']
            result.update({'recovery_mode': True, 'recovery_slug': slug})
        else:
            if recovery_only or fresh_wait:
                result['status'] = 'provider_deferred' if queue.get('provider_wait_roles') else 'recovery_no_eligible_job'
                return result
            if lane == 'production' and scheduled:
                decision = result.get('controller_decision') or execute_role('scheduler', request={'operation':'admit_scheduled'})
                result['controller_decision'] = decision
                if not decision['allowed']:
                    result['status'] = 'skipped_by_controller'
                    return result
            if unfinished:
                result['recovery_waiting'] = [
                    {'slug': row['slug'], 'stage': row.get('current_stage'),
                     'next_retry_at': row.get('next_retry_at')}
                    for row in sorted(unfinished, key=lambda x: x.get('created_at') or '')[:20]]
            result['recovery_mode'] = False
            slug = create_fresh()
            if not slug and result.get('status') == 'provider_deferred':
                return result
            if not slug and result.get('status') in {'qa_rejected_topic', 'product_research_hold'}:
                # If no same-slot candidate passed, compensate using the scheduler.
                decision = result.get('controller_decision') or {}
                if publish and scheduled and decision.get('allowed'):
                    result['recovery_schedule'] = execute_role('scheduler', request={
                        'operation': 'reschedule_after_failure', 'failed_slot': decision['slot']})
                return result
        if not publish:
            result['status'] = 'recovery_staged' if result['recovery_mode'] else 'staged'
            return result
        try:
            extra = {}
            batch = queue.get('legacy_product_batch') or []
            if lane == 'production' and recovery_only and any(p['slug'] == slug for p in batch):
                extra['parallel_product_recovery'] = batch
            commit = _execute_job(slug, result, cache_only=cache_only, lane=lane, **extra)
        except GrowthRuntimeError as exc:
            if result.get('recovery_mode'):
                current = load_job(slug)
                if current.get('current_stage') == 'PRODUCT_HOLD' and current.get('last_failure_code') == 'PLANNER_GROUPING_NOT_READY':
                    result.update(status='product_research_hold',held_slug=slug,blocker=str(exc))
                    return result
                if current.get('provider_retry'):
                    # The previous retry state alone does not explain the
                    # present invocation. Retain its actual exception and
                    # checkpoint movement in the normal run journal.
                    result.update(status='provider_deferred',provider_retry_error=str(exc),
                                  provider_retry_at=current.get('next_retry_at'),
                                  provider_retry_checkpoint_advanced=(current.get('updated_at') != (result.get('recovery_state') or {}).get('updated_at')))
                    return result
            if result.get('recovery_mode') and str(exc).startswith('planning_restart_required'):
                # Existing article remains held for QA; no Runtime termination.
                result['status'] = 'product_research_hold'
                result['held_slug'] = slug
                return result
            if result.get('recovery_mode') and str(exc).startswith((
                    'product discovery still in progress', 'needs_product_reselection')):
                state = load_job(slug)
                if state.get('current_stage') in {'WRITER_PENDING', 'PRODUCT_HOLD'}:
                    result['skipped_recovery'] = {
                        'slug': slug, 'reason': str(exc),
                        'next_retry_at': state.get('next_retry_at')}
                    result['status'] = 'recovery_deferred'
                    return result
            raise
        if commit is None and result.get('status') == 'confirmed_duplicate_discarded_before_product':
            decision = result.get('controller_decision') or {}
            if not result.get('recovery_mode') and publish and scheduled and decision.get('allowed'):
                result['recovery_schedule'] = execute_role('scheduler', request={
                    'operation': 'reschedule_after_failure', 'failed_slot': decision['slot']})
            return result
        if commit is None and result.get('status') in {'planning_research_hold','provider_deferred'}:
            return result
        if commit is None and result.get('status') in {'awaiting_coo_final_review','awaiting_chatgpt_final_review','ready_for_publication'}:
            return result
        result.update({'commit': commit, 'published': True, 'status': 'published'})
        try:
            result.update(execute_role('postpublish', slug, request={'commit': commit, 'growth_run': result}))
        except RoleStageFailure as exc:
            # Publication already committed. Keep its identity and retry only the
            # durable feedback fault; a monitoring failure must not republish it.
            result['status'] = 'published_feedback_failed'
            result['postpublish_error'] = str(exc)
        return result
    except Exception as exc:
        result['status'] = ('published_feedback_failed' if result.get('published')
                            else 'blocked_before_publish')
        result['blocker'] = f'{type(exc).__name__}: {exc}'
        if hasattr(exc, 'viability_probes'):
            result['viability_probes'] = exc.viability_probes
        decision = result.get('controller_decision') or {}
        if publish and scheduled and not result.get('published') and decision.get('allowed'):
            try:
                result['recovery_schedule'] = execute_role('scheduler', request={
                    'operation': 'reschedule_after_failure', 'failed_slot': decision['slot']})
                if 'slug' in locals():
                    execute_role('slot_compensation', slug, request={
                        'reason': 'scheduled_runtime_failure',
                        'failed_slot': decision['slot'],
                        'schedule': result['recovery_schedule'],
                    })
            except Exception as recovery_error:
                result['recovery_schedule_error'] = f'{type(recovery_error).__name__}: {recovery_error}'
        raise
    finally:
        result['finished_at'] = datetime.now(timezone.utc).isoformat()
        if report_path is not None:
            execute_role('report', request={'path': str(report_path), 'result': result})


def main() -> None:
    import json
    import signal
    def shutdown(signum, frame):
        raise SystemExit(128+signum)
    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    parser = argparse.ArgumentParser(description='Sellemy progress-only coordinator')
    parser.add_argument('--publish', action='store_true')
    parser.add_argument('--cache-only', action='store_true')
    parser.add_argument('--scheduled', action='store_true')
    parser.add_argument('--recovery-only', action='store_true')
    parser.add_argument('--lane', choices=('production','publication','coo-review-intake'))
    args = parser.parse_args()
    try:
        result = run(publish=args.publish, cache_only=args.cache_only,
                     scheduled=args.scheduled, recovery_only=args.recovery_only,
                     lane=args.lane or ('production' if args.publish else None),
                     report_path=(ROOT/'.runtime'/'growth_last_publication.json' if args.lane=='publication' else REPORT))
    except Exception as exc:
        print(json.dumps({'status': 'blocked_before_publish',
                          'error': f'{type(exc).__name__}: {exc}'}, ensure_ascii=False))
        raise SystemExit(2) from exc
    if args.lane != 'coo-review-intake' or result.get('coo_direct_recovery'):
        print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
