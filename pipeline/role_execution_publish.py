"""Designer and Publish own their existing artifact reads and saves."""
from __future__ import annotations
import time
from pathlib import Path

from growth_recovery import (load_job, read_artifact, save_eyecatch, mark_failure,
                             mark_published, record_execution, materialize_for_publish, ordinary_role_boundary)
from publish_gate import PublishGate, recover_unpublished_commit_after_remote_race
from growth_role_business import (
    ROOT, GrowthRuntimeError, PublishRaceError, _git,
    _existing_publish_commit, _publish, _cleanup_expected_dirty, _runtime_failure)
from codex_provider import (CodexCompactionBootstrapError, DESIGNER_SURFACE, context_session_id, record_context_quality)


def _preflight(slug: str) -> tuple[dict, dict, dict, str]:
    from unified_article_review import publication_review

    state = load_job(slug)
    category = state['category']
    topic = read_artifact(slug, 'topic.json')
    evidence = read_artifact(slug, 'evidence.json')
    payload = read_artifact(slug, 'payload.json')
    if not isinstance(payload, dict) or not isinstance(evidence, dict):
        raise ValueError('publication data missing')
    publication_review(slug, payload=payload, evidence=evidence)
    return topic, evidence, payload, category


@ordinary_role_boundary('designer')
def designer(slug: str) -> dict:
    from eyecatch_router import ensure_routed_eyecatch
    topic, evidence, payload, category = _preflight(slug)
    if load_job(slug).get('current_stage') != 'EYECATCH_PENDING':
        raise GrowthRuntimeError('designer cannot execute outside EYECATCH_PENDING')
    started = time.monotonic()
    from growth_recovery import (pending_eyecatch_visual,checkpoint_eyecatch_visual,
        defer_if_provider_waiting,write_artifact,job_dir)
    ordinary=load_job(slug).get('source')=='runtime'
    qa_running=False
    waiting=False
    receipt={}
    try:
        import tempfile
        import shutil
        with tempfile.TemporaryDirectory(prefix='sellemy-designer-') as work:
            image = Path(work)/'eyecatch.png'
            provenance = Path(work)/'receipt.json'
            pending=pending_eyecatch_visual(slug) if ordinary else None
            if pending:
                receipt=pending
                shutil.copy2(job_dir(slug)/'eyecatch.png',image)
            else:
                receipt = ensure_routed_eyecatch(slug=slug, title=payload['h1'],
                                                 category=category, evidence=evidence, payload=payload,
                                                 output=image, receipt_path=provenance)
                if ordinary:
                    receipt=checkpoint_eyecatch_visual(slug,receipt,image,payload,evidence)
                    # Count generation once, even when image review is later interrupted.
                    record_execution(slug=slug,role='designer',event_type='turn',stage='eyecatch',
                        metadata={**(receipt.get('token_usage') or {}),'session_id':receipt.get('thread_id'),
                                  'generation_method':receipt.get('generation_method'),'provider':receipt.get('provider'),
                                  'model':receipt.get('model'),'routing':receipt.get('routing')},
                        duration_ms=int((time.monotonic()-started)*1000))
            qa_running=True
            visual=receipt.get('visual_qa') if ordinary else None
            if not visual or visual.get('verdict')!='PASS' or visual.get('image_sha256')!=receipt.get('image_sha256'):
                if ordinary and defer_if_provider_waiting(slug,'reviewer'):
                    waiting=True
                    raise GrowthRuntimeError('image reviewer provider cooldown pending')
                from eyecatch_visual_qa import review_image
                visual = review_image(image, title=payload['h1'])
            if ordinary and (visual.get('verdict')!='PASS' or visual.get('image_sha256')!=receipt.get('image_sha256')):
                raise RuntimeError('image reviewer output receipt mismatch')
            receipt={**receipt,'visual_qa':visual}
            if ordinary:
                write_artifact(slug,'eyecatch-receipt.json',receipt)
            receipt.pop('pending_visual_qa',None)
            save_eyecatch(slug, receipt=receipt, image_path=image)
        if receipt.get('thread_id'):
            record_context_quality(ROOT, DESIGNER_SURFACE, True,
                                   session_id=receipt.get('thread_id'))
        if not ordinary:
            record_execution(slug=slug, role='designer', event_type='turn', stage='eyecatch',
                             metadata={**(receipt.get('token_usage') or {}),
                                       'session_id': receipt.get('thread_id'),
                                       'generation_method': receipt.get('generation_method'),
                                       'provider': receipt.get('provider'),
                                       'model': receipt.get('model'),
                                       'routing': receipt.get('routing')},
                             duration_ms=int((time.monotonic() - started) * 1000))
        record_execution(slug=slug, role='designer', event_type='success', stage='eyecatch')
        return {'eyecatch': receipt}
    except Exception as exc:
        if waiting:
            raise
        startup_failed = isinstance(exc.__cause__, CodexCompactionBootstrapError)
        if ordinary:
            from eyecatch_visual_qa import EyecatchVisualRejection
            if not (qa_running and isinstance(exc,EyecatchVisualRejection)):
                # Only the shared boundary classifies an uncommitted failure.
                raise GrowthRuntimeError(f'Eyecatch execution interrupted for {slug}: {exc}') from exc
            failure_class='role_quality'
        else:
            failure_class = 'runtime_infrastructure' if startup_failed or _runtime_failure(exc) or isinstance(exc,OSError) else 'role_quality'
        # A genuine image-quality rejection requires a new image. An interrupted
        # review keeps the verified generation and retries the Reviewer only.
        role_return = failure_class == 'role_quality'
        failed_role='reviewer' if ordinary and qa_running and not role_return else 'designer'
        artifacts=({'eyecatch-receipt.json':{**receipt,'pending_visual_qa':False,
            'visual_qa':{'verdict':'FAIL','reason':str(exc)}}} if ordinary and qa_running and role_return else {})
        mark_failure(slug, stage='eyecatch', failure_class=failure_class,
                     failure_code=('EYECATCH_VISUAL_QA_FAILED' if ordinary and role_return else
                         'EYECATCH_PROVIDER_BOOTSTRAP_FAILED' if startup_failed else 'EYECATCH_GENERATION_FAILED'),
                     reason=f'{type(exc).__name__}: {exc}',
                     role_return=role_return, role=failed_role,
                     **({'artifacts':artifacts} if artifacts else {}))
        owner = {}
        if load_job(slug).get('current_stage') == 'OWNER_EYECATCH_PENDING':
            from eyecatch_owner_bridge import ensure_owner_request
            try:
                owner['owner_eyecatch_request'] = ensure_owner_request(
                    slug=slug, title=payload['h1'], category=category,
                    evidence=evidence, payload=payload)
            except Exception as owner_exc:
                owner['owner_eyecatch_request_error'] = f'{type(owner_exc).__name__}: {owner_exc}'
        if role_return:
            record_context_quality(ROOT, DESIGNER_SURFACE, False,
                                   session_id=context_session_id(DESIGNER_SURFACE), reason=str(exc))
        record_execution(slug=slug, role=failed_role,
                         event_type='return' if role_return else 'runtime_retry',
                         stage='eyecatch', failure_class=failure_class,
                         duration_ms=int((time.monotonic() - started) * 1000))
        raise GrowthRuntimeError(f'Eyecatch generation failed for {slug}; retained for retry: {exc}') from exc


def publish(slug: str) -> dict:
    from publish_payload import run as publish_payload, require_update_identity
    try:
        topic, evidence, payload, category = _preflight(slug)
        if load_job(slug).get('current_stage') != 'PUBLISH_PENDING':
            raise GrowthRuntimeError('publish cannot execute before the designer passed')
        update = bool(load_job(slug).get('published_commit'))
        if update:
            require_update_identity(payload, evidence, root=ROOT)
    except Exception as exc:
        current = load_job(slug)
        if current.get('current_stage') == 'PUBLISH_PENDING' and current.get('status') == 'ACTIVE':
            mark_failure(slug,stage='publish',failure_class='runtime_infrastructure',
                         failure_code='PUBLISH_INPUT_UNAVAILABLE',reason=str(exc),role='publish')
        raise
    result = {'publication_mode': 'UPDATE' if update else 'CREATE'}
    try:
        existing = None if update else _existing_publish_commit(slug, category)
    except Exception as exc:
        existing = None
        result['existing_publish_verification_error'] = f'{type(exc).__name__}: {exc}'
    if existing:
        mark_published(slug, existing)
        return {**result, 'commit': existing}

    original_head = _git('rev-parse', 'HEAD')
    try:
        for publish_attempt in range(1, 3):
            with PublishGate(ROOT).acquire() as gate_evidence:
                result.setdefault('publish_gate_attempts', []).append({
                    **gate_evidence, 'attempt': publish_attempt})
                materialize_for_publish(slug, ROOT)
                applied = publish_payload(slug, apply=True, allow_existing=update, controlled=True)
                if not applied['applied']:
                    raise GrowthRuntimeError('publication stage refused retained recovery candidate')
                result['applied'] = applied
                try:
                    commit = _publish(slug, category, update=update)
                except PublishRaceError as race:
                    recovery = recover_unpublished_commit_after_remote_race(ROOT, race.candidate_commit)
                    result.setdefault('publish_race_recoveries', []).append(recovery)
                    if recovery.get('already_published'):
                        commit = race.candidate_commit
                    elif publish_attempt < 2:
                        continue
                    else:
                        raise GrowthRuntimeError('remote publish race recurred after bounded recovery') from race
                mark_published(slug, commit)
                record_execution(slug=slug, role='publish', event_type='success', stage='publish')
                return {**result, 'commit': commit}
        raise GrowthRuntimeError('publish gate exhausted without a published commit')
    except Exception as exc:
        current = load_job(slug)
        if current.get('current_stage') == 'PUBLISH_PENDING' and current.get('status') != 'PUBLISHED':
            mark_failure(slug, stage='publish', failure_class='runtime_infrastructure',
                         failure_code='PUBLISH_FAILED', reason=f'{type(exc).__name__}: {exc}', role='publish')
            record_execution(slug=slug, role='publish', event_type='runtime_retry',
                             stage='publish', failure_class='runtime_infrastructure')
        _cleanup_expected_dirty(slug, category, original_head)
        raise GrowthRuntimeError(f'publish failed for {slug}; retained for retry: {exc}') from exc
