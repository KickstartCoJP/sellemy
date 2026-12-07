"""Writer and Reviewer processes own their existing stage artifacts."""
from __future__ import annotations
import json
import os
import re
import time
from growth_recovery import (read_artifact, write_artifact, save_writer_result,
                             request_product_reselection, mark_failure, record_execution, set_stage, ordinary_role_boundary)
from growth_role_business import (ROOT, GrowthRuntimeError, _runtime_failure,
                                  evaluate_candidate, _gate_feedback)
from codex_provider import record_context_quality


def reset_review_artifacts(slug: str) -> dict:
    """Revoke stale QA and publication approvals before any new writer attempt."""
    # Capture only previously valid PASS findings; full old QA/CEO certificates
    # are revoked before Writer can submit a new payload.
    from claim_qa import make_input as claim_input, reuse_snapshot
    prior = read_artifact(slug, 'independent-quality-receipts.json', {}) or {}
    try:
        snapshot = reuse_snapshot(claim_input(read_artifact(slug, 'payload.json'),
                                             read_artifact(slug, 'evidence.json')),
                                  prior.get('claim'))
    except (ValueError,TypeError,KeyError):
        snapshot = {}
    if not snapshot:
        snapshot = read_artifact(slug, 'claim-qa-reuse.json', {}) or {}
    write_artifact(slug, 'claim-qa-reuse.json', snapshot)
    write_artifact(slug, 'qa-certification.json', {})
    write_artifact(slug, 'independent-quality-receipts.json', {})
    feedback=read_artifact(slug,'gate-feedback.json',{}) or {}
    if 'review_resume' in feedback:
        feedback.pop('review_resume')
        write_artifact(slug,'gate-feedback.json',feedback)
    return {'review_authorizations_revoked': True}


@ordinary_role_boundary('writer')
def writer(slug: str) -> dict:
    from comparison_acceptance import product_issues
    from editorial_plan import build_editorial_plan
    from writer_runtime import invoke_writer, WriterInvocationError
    from responses_provider import ResponsesError

    topic = read_artifact(slug, 'topic.json')
    evidence = read_artifact(slug, 'evidence.json')
    issues = product_issues(evidence)
    if issues:
        from growth_role_business import product_image_audit_required
        if product_image_audit_required(slug) and any('image_url' in i or 'content-duplicate image' in i for i in issues):
            set_stage(slug,'WRITER_PENDING',event='PRODUCT_IMAGE_REPAIR_REQUIRED')
            raise GrowthRuntimeError(f'Product image repair required for {slug}')
        from growth_recovery import request_product_verification
        request_product_verification(slug, evidence, [], '; '.join(issues), integrity=True)
        raise GrowthRuntimeError(f'product acceptance integrity fault for {slug}: ' + '; '.join(issues))
    from growth_role_business import product_image_audit_required, saved_product_image_audit
    if product_image_audit_required(slug) and not saved_product_image_audit(slug,evidence):
        set_stage(slug,'WRITER_PENDING',event='PRODUCT_IMAGE_REPAIR_REQUIRED')
        raise GrowthRuntimeError(f'Product image audit required before Writer for {slug}')
    previous = read_artifact(slug, 'payload.json')
    gate_feedback = read_artifact(slug, 'gate-feedback.json', {}) or {}
    from growth_recovery import load_job
    state = load_job(slug)
    rebuild = read_artifact(slug, 'legacy-theme-only-rebuild.json', {}) or {}
    first_rebuild_draft = (state.get('source') == 'legacy_repair'
                           and rebuild.get('first_draft_completed') is False)
    if first_rebuild_draft:
        # A fresh rebuild cannot reference old article copy or inherited QA.
        previous, gate_feedback = None, {}
    ordinary=state.get('source')=='runtime'
    from comparison_acceptance import digest,evidence_content
    pending=gate_feedback.get('writer_pending_commit') if ordinary else None
    input_hash=digest({'topic':topic,'evidence':evidence_content(evidence),
        'feedback':{k:v for k,v in gate_feedback.items() if k not in {'writer_pending_commit','review_resume'}}})
    if not (isinstance(pending,dict) and pending.get('input_sha256')==input_hash
            and digest(previous) in {pending.get('previous_payload_sha256'),pending.get('payload_sha256')}
            and pending.get('evidence_sha256')==digest(evidence_content(evidence))
            and isinstance(pending.get('payload'),dict)
            and pending.get('payload_sha256')==digest(pending.get('payload'))
            and pending.get('plan_sha256')==digest(read_artifact(slug,'editorial-plan.json',{}))):
        pending=None
    if not pending and 'writer_pending_commit' in gate_feedback:
        gate_feedback={k:v for k,v in gate_feedback.items() if k!='writer_pending_commit'}
    if not pending:
        plan=build_editorial_plan(topic,evidence,str(gate_feedback.get('ceo_rework') or ''))
        write_artifact(slug,'editorial-plan.json',plan)
    started = time.monotonic()
    metadata = {}
    try:
        if pending:
            payload,metadata=pending['payload'],pending.get('metadata') or {}
        else:
            payload, metadata = invoke_writer(topic, evidence,
                previous_payload=previous if isinstance(previous, dict) else None,
                gate_feedback=gate_feedback if isinstance(gate_feedback, dict) else None)
            record_execution(slug=slug, role='writer', event_type='turn', stage='writer',
                             metadata=metadata,
                             duration_ms=int((time.monotonic() - started) * 1000))
        if payload.get('status') == 'BLOCKED' or payload.get('needs_product_reselection') is True:
            write_artifact(slug, 'writer-blocked.json', payload)
            reason = '; '.join(payload.get('reasons') or []) or 'Writer could not complete grounded product introductions'
            if payload.get('needs_product_reselection') is True:
                from comparison_acceptance import blocked, digest, evidence_content
                refs=sorted(set(re.findall(r'(?<![A-Za-z0-9])p[1-6](?![A-Za-z0-9])',reason))
                            & {p['ref'] for p in evidence['products']})
                progress=read_artifact(slug,'product-qa-remediation.json',{}) or {}
                revision=digest(evidence_content(evidence))
                if state.get('source') == 'runtime':
                    from growth_recovery import request_product_verification, hold_product_review_conflict
                    if progress.get('writer_evidence_sha256') == revision and progress.get('writer_review_pending') is False:
                        hold_product_review_conflict(slug, reasons=[reason, 'Repeated unresolved product defect on unchanged evidence'],
                            pinned_asins=[p['asin'] for p in evidence['products']])
                    else:
                        request_product_verification(slug, evidence, refs, reason, integrity=not bool(refs))
                    raise GrowthRuntimeError(f'Product/Evidence verification required for {slug}')
                if refs and (progress.get('writer_evidence_sha256') != revision
                             or progress.get('writer_review_pending') is True):
                    # Writer may flag the exact products but only Product QA can reject them.
                    write_artifact(slug,'product-qa-remediation.json',{
                        'writer_review_pending':True,'writer_evidence_sha256':revision,
                        'writer_refs':refs,'issues':[reason],
                    })
                    write_artifact(slug,'product-blocker.json',blocked([reason]))
                    set_stage(slug,'WRITER_PENDING',event='WRITER_PRODUCT_CHECK_REQUESTED')
                    raise GrowthRuntimeError(f'Product/Evidence verification required for {slug}')
            if state.get('source')=='runtime':
                raise GrowthRuntimeError('Writer returned no usable article: '+reason)
            mark_failure(slug, stage='writer', failure_class='role_quality',
                         failure_code='WRITER_BLOCKED', reason=reason,
                         role_return=True, role='writer')
            raise GrowthRuntimeError(f'Writer requested editorial revision for {slug}')
        replacement_refs=set(gate_feedback.get('product_replacement_refs') or [])
        if not pending and replacement_refs and previous and not gate_feedback.get('ceo_rework'):
            # General prose is product-independent; retain every unaffected card verbatim.
            revised={p['ref']:p for p in payload['products']}
            payload={**previous,'status':payload['status'],'reasons':payload.get('reasons',[]),
                     'needs_product_reselection':False,
                     'products':[revised[p['ref']] if p['ref'] in replacement_refs else p
                                 for p in previous['products']]}
        if ordinary:
            from payload_schema import validate_payload,match_refs
            validate_payload(payload);match_refs(payload,evidence)
            feedback=read_artifact(slug,'gate-feedback.json',{}) or {}
            checkpoint={'payload':payload,'payload_sha256':digest(payload),
                        'evidence_sha256':digest(evidence_content(evidence)),
                        'plan_sha256':digest(read_artifact(slug,'editorial-plan.json',{})),
                        'input_sha256':input_hash,'previous_payload_sha256':digest(previous),'metadata':metadata}
            if not pending:
                write_artifact(slug,'gate-feedback.json',{**feedback,'writer_pending_commit':checkpoint})
        write_artifact(slug, 'payload.json', payload)
        if ordinary:
            feedback=read_artifact(slug,'gate-feedback.json',{}) or {}
            feedback.pop('writer_pending_commit',None)
            write_artifact(slug,'gate-feedback.json',{**feedback,'review_resume':{'payload_sha256':digest(payload),'evidence_sha256':digest(evidence_content(evidence)),'metadata':metadata}})
            from growth_recovery import complete_writer_handoff
            complete_writer_handoff(slug)
        if first_rebuild_draft:
            write_artifact(slug, 'legacy-theme-only-rebuild.json',
                           {**rebuild, 'first_draft_completed': True})
        return {'writer_ready': True, 'metadata': metadata}
    except GrowthRuntimeError:
        raise
    except ResponsesError as exc:
        from operating_profile import normal_profile
        from growth_recovery import provider_unavailable
        from growth_recovery import load_job
        if state.get('source')=='runtime':
            raise GrowthRuntimeError(f'Writer execution/output error for {slug}') from exc
        infrastructure = provider_unavailable(exc) or (normal_profile() and exc.kind in {'transport','config'})
        mark_failure(slug, stage='writer', failure_class='runtime_infrastructure' if infrastructure else 'role_quality',
                     failure_code=('WRITER_OUTPUT_CONTRACT_ERROR' if exc.kind == 'output' else 'WRITER_PROVIDER_UNAVAILABLE')
                         if infrastructure else 'ASTRA_QUALITY_EXHAUSTED',
                     reason=str(exc), role_return=not infrastructure, role='writer')
        raise GrowthRuntimeError(f'Writer execution/output error for {slug}') from exc
    except Exception as exc:
        if state.get('source')=='runtime':
            # Shared boundary owns every unclassified execution exception.
            raise GrowthRuntimeError(f'writer stage failed for {slug}: {exc}') from exc
        failure_class = 'runtime_infrastructure' if _runtime_failure(exc) or isinstance(exc, WriterInvocationError) else 'role_quality'
        role_return = failure_class == 'role_quality'
        mark_failure(slug, stage='writer', failure_class=failure_class,
                     failure_code='WRITER_INVOCATION_OR_OUTPUT_ERROR',
                     reason=f'{type(exc).__name__}: {exc}', role_return=role_return, role='writer')
        record_execution(slug=slug, role='writer',
            event_type='return' if role_return else 'runtime_retry', stage='writer',
            metadata=metadata, failure_class=failure_class,
            duration_ms=int((time.monotonic() - started) * 1000))
        raise GrowthRuntimeError(f'writer stage failed for {slug}: {exc}') from exc


@ordinary_role_boundary('reviewer')
def reviewer(slug: str, metadata: dict) -> dict:
    from comparison_acceptance import product_issues
    from responses_provider import ResponsesError
    from recovery_provider_policy import active_policy, require_local_provider_allowed
    from local_semantic_review import split_local_review
    from semantic_review import independent_review
    from editorial_plan_review import independent_plan_review, EditorialPlanError, validate_receipt as plan_receipt_issues
    from independent_quality_gate import issue_receipts, QualityGateError, require_receipts
    from comparison_acceptance import receipt_issues

    from growth_recovery import prepare_legacy_writer_review
    prepare_legacy_writer_review(slug)
    topic = read_artifact(slug, 'topic.json')
    evidence = read_artifact(slug, 'evidence.json')
    payload = read_artifact(slug, 'payload.json')
    plan = read_artifact(slug, 'editorial-plan.json')
    if not isinstance(payload, dict) or not isinstance(plan, dict):
        raise GrowthRuntimeError(f'reviewer missing writer output for {slug}')
    feedback_prev = read_artifact(slug, 'gate-feedback.json', {}) or {}
    from growth_recovery import load_job
    current=load_job(slug)
    ordinary=current.get('source')=='runtime'
    resuming_review=ordinary and (current.get('provider_retry') or {}).get('role')=='reviewer'
    if ordinary:
        from growth_role_business import product_image_audit_required,saved_product_image_audit
        issues=product_issues(evidence)
        if issues:
            if product_image_audit_required(slug) and any('image_url' in i or 'content-duplicate image' in i for i in issues):
                set_stage(slug,'WRITER_PENDING',event='PRODUCT_IMAGE_REPAIR_REQUIRED')
                raise GrowthRuntimeError(f'Product image repair required for {slug}')
            from growth_recovery import request_product_verification
            request_product_verification(slug,evidence,[],'; '.join(issues),integrity=True)
            raise GrowthRuntimeError(f'Product evidence integrity fault for {slug}')
        if product_image_audit_required(slug) and not saved_product_image_audit(slug,evidence):
            set_stage(slug,'WRITER_PENDING',event='PRODUCT_IMAGE_REPAIR_REQUIRED')
            raise GrowthRuntimeError(f'Product image audit required for {slug}')
    # Old QA/approval must never be reused for a new writer draft.
    write_artifact(slug, 'qa-certification.json', {})
    if not resuming_review:
        write_artifact(slug,'independent-quality-receipts.json',{})

    policy = active_policy() or {}
    local_mode = policy.get('qa_provider') == 'ollama_split'
    acceptance = None
    if local_mode:
        require_local_provider_allowed('ollama')
        review = split_local_review(evidence, payload)
        write_artifact(slug, 'local-qa.json', review)
        write_artifact(slug, 'acceptance.json', {})
    else:
        try:
            acceptance=read_artifact(slug,'acceptance.json',{}) if resuming_review else None
            if not acceptance or receipt_issues(acceptance,evidence,payload):
                acceptance = independent_review(evidence, payload, editorial_context={
                    'editorial_plan': plan,
                    'reader_persona': topic.get('reader_persona'),
                    'ceo_rework': feedback_prev.get('ceo_rework'),
                })
        except Exception as exc:
            mark_failure(slug, stage='review', failure_class='runtime_infrastructure',
                         failure_code='INDEPENDENT_REVIEW_UNAVAILABLE',
                         reason=str(exc), role='review')
            raise GrowthRuntimeError(f'independent review unavailable for {slug}') from exc
        write_artifact(slug, 'acceptance.json', acceptance)
        review = acceptance.get('review') or {}
    if review.get('needs_product_reselection') is True:
        from growth_recovery import request_product_verification
        refs = [row.get('ref') for row in review.get('products', []) if row.get('topic_fit') is False]
        for pair in review.get('duplicate_pair_checks') or []:
            if pair.get('is_duplicate') is True:
                refs.extend([pair.get('left_ref'), pair.get('right_ref')])
        reason = str(review.get('reason') or 'Independent QA requires Product verification')
        request_product_verification(slug, evidence, [r for r in refs if r], reason, integrity=not bool(refs))
        raise GrowthRuntimeError(f'Product/Evidence verification required for {slug}: {reason}')

    try:
        from growth_role_business import product_image_audit_required, saved_product_image_audit
        if product_image_audit_required(slug):
            _rendered, findings, qa = evaluate_candidate(
                payload, evidence, acceptance=acceptance, require_semantic_acceptance=not local_mode,
                image_audit=saved_product_image_audit(slug,evidence), use_saved_image_audit=True)
        else:
            _rendered, findings, qa = evaluate_candidate(
                payload, evidence, acceptance=acceptance, require_semantic_acceptance=not local_mode)
    except Exception as exc:
        mark_failure(slug,stage='review',failure_class='runtime_infrastructure',
                     failure_code='QA_EVALUATOR_ERROR',reason=f'{type(exc).__name__}: {exc}',role='reviewer')
        raise GrowthRuntimeError(f'QA evaluator unavailable for {slug}: {exc}') from exc
    feedback = _gate_feedback(findings, qa)
    if feedback_prev.get('ceo_rework'):
        feedback['ceo_rework'] = feedback_prev['ceo_rework']
    if qa.get('product_image_audit_pass') is False and product_image_audit_required(slug):
        save_writer_result(slug,payload=payload,qa=qa,findings=findings,feedback=feedback,
                           metadata=metadata,passed=False,persist_payload=False)
        set_stage(slug,'WRITER_PENDING',event='PRODUCT_IMAGE_AUDIT_RETURN')
        raise GrowthRuntimeError(f'Product image audit required for {slug}')
    feedback['semantic_review'] = review
    if local_mode and review.get('status') == 'REVISION_REQUIRED':
        feedback['local_split_qa_requires_revision'] = True
        qa['overall_pass'] = False
    if not qa.get('overall_pass') and qa.get('evaluation_exception'):
        if load_job(slug).get('source')=='runtime':
            raise GrowthRuntimeError('Reviewer evaluator execution error: '+str(qa['evaluation_exception']))
        feedback['evaluation_exception'] = qa['evaluation_exception']
    passed = not findings and bool(qa.get('overall_pass'))
    if passed:
        try:
            plan_receipt=read_artifact(slug,'editorial-plan-review.json',{}) if resuming_review else None
            if not plan_receipt or plan_receipt_issues(plan,payload,plan_receipt):
                plan_receipt=independent_plan_review(plan,payload,evidence=evidence)
            write_artifact(slug, 'editorial-plan-review.json', plan_receipt)
        except EditorialPlanError as exc:
            write_artifact(slug, 'editorial-plan-review.json', exc.receipt)
            if load_job(slug).get('source')=='runtime' and not exc.quality_failure:
                raise GrowthRuntimeError('Reviewer plan output contract error: '+str(exc)) from exc
            feedback['editorial_plan_requirements'] = str(exc)
            failure={'failure_code':'EDITORIAL_PLAN_NOT_MET','reason':str(exc)}
            save_writer_result(slug, payload=payload, qa={**qa, 'overall_pass': False},
                               findings=findings + [str(exc)], feedback=feedback,
                               metadata=metadata, passed=False, persist_payload=False,
                               **({'quality_failure':failure} if ordinary else {}))
            if not ordinary:
                mark_failure(slug,stage='writer',failure_class='role_quality',role_return=True,role='writer',**failure)
            raise GrowthRuntimeError(f'editorial plan review failed for {slug}: {exc}') from exc
        except Exception as exc:
            mark_failure(slug, stage='review', failure_class='runtime_infrastructure',
                         failure_code='EDITORIAL_PLAN_REVIEW_UNAVAILABLE', reason=str(exc), role='review')
            raise GrowthRuntimeError(f'editorial plan reviewer unavailable for {slug}: {exc}') from exc
        try:
            receipts=read_artifact(slug,'independent-quality-receipts.json',{}) if resuming_review else None
            if receipts:
                try:
                    require_receipts(payload,evidence,acceptance,receipts)
                except QualityGateError:
                    receipts=None
            if not receipts:
                receipts=issue_receipts(payload,evidence,acceptance,prior_claim_snapshot=read_artifact(slug,'claim-qa-reuse.json',{}))
            write_artifact(slug,'independent-quality-receipts.json',receipts)
        except QualityGateError as exc:
            write_artifact(slug, 'independent-quality-receipts.json', {})
            if exc.gate == 'claim' and getattr(exc, 'claim_receipt', None):
                # Keep only individually validated claims from this failed QA;
                # the current article remains failed and all approvals revoked.
                from claim_qa import make_input as claim_input, reuse_snapshot, merge_reuse_snapshots
                full_subject = claim_input(payload,evidence)
                earlier = read_artifact(slug, 'claim-qa-reuse.json', {}) or {}
                current = reuse_snapshot(exc.claim_subject,exc.claim_receipt)
                write_artifact(slug, 'claim-qa-reuse.json',
                               merge_reuse_snapshots(full_subject,earlier,current))
            if exc.gate == 'product_safety':
                from safety_recall import unsafe_products
                flags, _ = unsafe_products(evidence['products'], live=False)
                rejected = [r['asin'] for r in flags if r['status'] in ('RECALL', 'POTENTIAL_RECALL')]
                # The Product role alone owns a replacement for a confirmed or
                # suspected recalled product; Writer cannot rewrite it as safe.
                if rejected:
                    from growth_recovery import record_review_product_rejection
                    refs=[p['ref'] for p in evidence['products'] if p['asin'] in rejected]
                    record_review_product_rejection(slug,evidence,refs,'safety: '+str(exc))
                    set_stage(slug,'WRITER_PENDING',event='PRODUCT_SAFETY_RESELECTION_REQUIRED')
                else:
                    mark_failure(slug,stage='review',failure_class='runtime_infrastructure',failure_code='SAFETY_EVIDENCE_UNAVAILABLE',reason=str(exc),role='reviewer')
                raise GrowthRuntimeError(f'product safety reselection required for {slug}: {exc}') from exc
            if exc.gate in ('evidence', 'product'):
                from growth_recovery import request_product_verification
                request_product_verification(slug, evidence, [], str(exc), integrity=True)
                raise GrowthRuntimeError(f'product evidence integrity fault for {slug}: {exc}') from exc
            if exc.gate == 'reviewer_runtime':
                mark_failure(slug, stage='review', failure_class='runtime_infrastructure',
                             failure_code='INDEPENDENT_QA_PROVIDER_FAILED', reason=str(exc), role='review')
                raise GrowthRuntimeError(f'independent QA provider unavailable for {slug}: {exc}') from exc
            feedback['independent_quality_gate'] = {'gate': exc.gate, 'issues': exc.issues}
            failure={'failure_code':'INDEPENDENT_QUALITY_FAILED','reason':str(exc)}
            save_writer_result(slug,payload=payload,qa={**qa,'overall_pass':False},
                               findings=findings+[str(exc)],feedback=feedback,
                               metadata=metadata,passed=False,persist_payload=False,
                               **({'quality_failure':failure} if ordinary else {}))
            if not ordinary:
                mark_failure(slug,stage='writer',failure_class='role_quality',role_return=True,role='writer',**failure)
            raise GrowthRuntimeError(f'independent quality failed for {slug}: {exc}') from exc
        save_writer_result(slug, payload=payload, qa=qa, findings=findings,
                           feedback=feedback, metadata=metadata,
                           passed=True, persist_payload=False)
        record_context_quality(ROOT, 'bu-codex-sellemy-writer', True,
                               session_id=metadata.get('session_id'))
        record_execution(slug=slug, role='writer', event_type='success',
                         stage='writer', metadata=metadata)
        return {'review_passed': True}
    failure={'failure_code':'ASTRA_QUALITY_EXHAUSTED' if metadata.get('quality_escalated') else 'REVIEW_QA_FAILED',
             'reason':json.dumps(feedback,ensure_ascii=False)}
    save_writer_result(slug,payload=payload,qa=qa,findings=findings,feedback=feedback,
                       metadata=metadata,passed=False,persist_payload=False,
                       **({'quality_failure':failure} if ordinary else {}))
    if not ordinary:
        mark_failure(slug,stage='writer',failure_class='role_quality',role_return=True,role='writer',**failure)
    record_context_quality(ROOT, 'bu-codex-sellemy-writer', False,
                           session_id=metadata.get('session_id'), reason='Review/QA failed')
    record_execution(slug=slug, role='writer', event_type='return',
                     stage='writer', metadata=metadata, failure_class='role_quality')
    raise GrowthRuntimeError(f'writer/review/QA failed for {slug}; retained for retry')
