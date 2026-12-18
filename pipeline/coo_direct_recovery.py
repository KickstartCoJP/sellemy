"""Accept versions already written and independently reviewed for legacy republishing."""
from __future__ import annotations

import fcntl
import json
import os
import re
from contextlib import contextmanager

import growth_recovery as jobs
from comparison_acceptance import digest, evidence_content
from editorial_plan_review import validate_receipt
from independent_quality_gate import require_receipts
from payload_schema import match_refs, validate_payload
from qa_certification import certify

INPUT = 'coo-direct-recovery-input.json'
RESULT = 'coo-direct-recovery-result.json'
ELIGIBLE = {'WRITER_PENDING', 'QA_FAILED', 'WRITER_FAILED', 'PRODUCT_FAILED'}
LIMIT = 7


@contextmanager
def _claim(slug):
    if not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', slug):
        raise ValueError('invalid article slug')
    with (jobs.job_dir(slug) / '.coo-direct-recovery.lock').open('a') as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield


def _check(slug, request, *, resuming=False):
    state = jobs.load_job(slug)
    manual=state.get('source')=='runtime'
    eligible=ELIGIBLE | {'STATE_HOLD','PRODUCT_HOLD','PLANNING_HOLD','PLANNING_PENDING'} if manual else ELIGIBLE
    if (state.get('source') not in {'runtime','legacy_repair'} or state.get('current_stage') not in eligible
            or state.get('status') not in {'ACTIVE','FAILED'}
            or (not manual and not state.get('published_commit'))
            or state.get('published_commit') != request.get('published_commit')
            or state['updated_at'] != request.get('job_revision')):
        raise ValueError('not the exact unassigned COO recovery job')
    if manual and (not state.get('review_id') or request.get('returned_review_id')!=state['review_id']):
        raise ValueError('exact returned review ID required')
    if state.get('review_id'):
        from unified_article_review import _registry
        registry, root = _registry()
        previous = registry.read_one(root, state['review_id'])
        decision = registry.status(root, state['review_id'])
        if (previous.get('producer_kind') != 'sellemy-prepublish'
                or previous.get('scope') != 'BU-002' or previous.get('slug') != slug
                or decision.get('decision') != '差戻し' or decision.get('archived')
                or decision.get('reviewer_role') not in {'coo', 'ceo'}):
            raise ValueError('prior review is not a confirmed request for revision')
    category = state['category']
    canonical = f'https://www.sellemy.jp/article/{category}/{slug}.html'
    if not manual and not (jobs.ROOT/'article'/category/(slug+'.html')).is_file():
        raise ValueError('existing article does not have its original URL')
    current = jobs.read_artifact(slug, 'evidence.json') or {}
    evidence = request['evidence']
    payload = request['payload']
    if (evidence.get('slug'), evidence.get('category'), evidence.get('canonical_url')) != (slug, category, canonical):
        raise ValueError('recovery evidence belongs to another article')
    if current and current.get('canonical_url') != canonical:
        raise ValueError('recovery would change an existing URL')
    current_hash = digest(evidence_content(current))
    target_hash = digest(evidence_content(evidence))
    if (target_hash != request.get('evidence_sha256')
            or (current_hash != request.get('baseline_evidence_sha256') and not (resuming and current_hash == target_hash))
            or digest(payload) != request.get('payload_sha256')):
        raise ValueError('legacy evidence or draft changed')
    if manual:
        from product_image_audit import valid_image_receipt, missing_exact_offer_refs
        # The recovery handoff itself owns the new image proof. On a resumed
        # run, compare against the sealed original evidence, not partly applied state.
        if request['baseline_evidence_sha256'] != target_hash:
            strict=os.environ.get('SELLEMY_REQUIRE_EXACT_PRODUCT_QA')=='1'
            proof=request.get('product_image_audit')
            if (not valid_image_receipt(proof,evidence.get('products',[]),require_variant=strict)
                    or (strict and missing_exact_offer_refs(evidence.get('products',[])))):
                raise ValueError('new recovery evidence requires exact six-SKU offer and independent image QA')
        elif not valid_image_receipt(jobs.read_artifact(slug,'product-image-audit.json'), evidence.get('products',[])):
            raise ValueError('exact product image QA absent or stale on unchanged recovery evidence')
    validate_payload(payload)
    match_refs(payload, evidence)
    require_receipts(payload, evidence, request['acceptance'], request['independent_receipts'])
    certify(payload, evidence, request['qa'], request['acceptance'])
    plan = request['plan']
    if plan.get('evidence_hash') != target_hash or validate_receipt(plan, payload, request['plan_review']):
        raise ValueError('independent planning receipt is absent or stale')
    return state


def stage(slug, request):
    """Save one exact input on the existing job, never mutate state from this entry."""
    with _claim(slug):
        state = _check(slug, request)
        existing = jobs.read_artifact(slug, INPUT)
        if existing and existing != request and existing.get('job_revision') == state['updated_at']:
            raise ValueError('this revision already has a different handoff')
        if existing != request:
            jobs.write_artifact(slug, INPUT, request)
        return {'slug': slug, 'job_revision': state['updated_at'], 'payload_sha256': request['payload_sha256']}


def _consume(slug):
    with _claim(slug):
        request = jobs.read_artifact(slug, INPUT)
        if not request:
            return None
        state = jobs.load_job(slug)
        transfer = digest(request)
        previous = jobs.read_artifact(slug, RESULT, {}) or {}
        if previous.get('input_sha256') == transfer and previous.get('status') in {'submitted', 'rejected'}:
            return None
        applying = previous.get('input_sha256') == transfer and previous.get('status') == 'applying'
        if applying and state.get('current_stage') == 'COO_REVIEW_PENDING':
            from product_image_audit import valid_image_receipt
            e=jobs.read_artifact(slug,'evidence.json')
            new_evidence=request['baseline_evidence_sha256']!=request['evidence_sha256']
            if (digest(jobs.read_artifact(slug, 'payload.json')) != request['payload_sha256']
                    or not state.get('review_id')
                    or digest(evidence_content(e))!=request['evidence_sha256']
                    or (state.get('source')=='runtime' and not valid_image_receipt(
                        jobs.read_artifact(slug,'product-image-audit.json'),
                        e.get('products',[]), require_variant=new_evidence and os.environ.get('SELLEMY_REQUIRE_EXACT_PRODUCT_QA')=='1'))):
                raise ValueError('review version changed after interruption')
            finished = {'status': 'submitted', 'input_sha256': transfer, 'review_id': state['review_id']}
        else:
            try:
                _check(slug, request, resuming=applying)
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                if applying:
                    raise
                failed = {'status': 'rejected', 'input_sha256': transfer, 'error': str(exc)}
                jobs.write_artifact(slug, RESULT, failed)
                return {'slug': slug, **failed}
            jobs.write_artifact(slug, RESULT, {'status': 'applying', 'input_sha256': transfer})
            e = request['evidence']
            # Write the verified proof before the evidence and before submitting
            # the review. A restart repeats the same sealed input under the claim.
            if state.get('source')=='runtime' and request['baseline_evidence_sha256']!=request['evidence_sha256']:
                proof=request['product_image_audit']
                jobs.write_artifact(slug,'product-image-audit.json',proof)
                if digest(jobs.read_artifact(slug,'product-image-audit.json'))!=digest(proof):
                    raise ValueError('recovery image QA could not be read back')
            for filename, data in (
                ('evidence.json', e), ('selection.json', e['selection']),
                ('editorial-plan.json', request['plan']), ('editorial-plan-review.json', request['plan_review']),
                ('acceptance.json', request['acceptance']),
                ('independent-quality-receipts.json', request['independent_receipts']),
                ('product-blocker.json', {}), ('product-qa-remediation.json', {}),
            ):
                jobs.write_artifact(slug, filename, data)
            applied = jobs.save_writer_result(
                slug, payload=request['payload'], qa=request['qa'], findings=[],
                feedback={'semantic_review': request['acceptance']['review']}, metadata={},
                passed=True, reactivate_legacy=state.get('source')=='legacy_repair',
                coo_return_review_id=request.get('returned_review_id') if state.get('source')=='runtime' else None,
            )
            finished = {'status': 'submitted', 'input_sha256': transfer, 'review_id': applied['review_id']}
        jobs.write_artifact(slug, RESULT, finished)
        return {'slug': slug, **finished}


def consume_pending(*, only_returned_runtime=False):
    """Drain the existing inbox under the supervised growth lock."""
    if os.environ.get('SELLEMY_GROWTH_LOCKED') != '1':
        return [], set()
    results, excluded = [], set()
    for row in jobs.all_jobs():
        slug = row['slug']
        if only_returned_runtime and not (row.get('source') == 'runtime' and row.get('current_stage') == 'STATE_HOLD' and row.get('review_id')):
            continue
        if not (jobs.job_dir(slug) / INPUT).is_file():
            continue
        if len(results) < LIMIT:
            try:
                outcome = _consume(slug)
                if outcome:
                    results.append(outcome)
            except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
                results.append({'slug': slug, 'status': 'retry', 'error': str(exc)})
        marker = jobs.read_artifact(slug, RESULT, {}) or {}
        if marker.get('status') == 'applying':
            excluded.add(slug)
        elif len(results) >= LIMIT and marker.get('status') not in {'submitted', 'rejected'}:
            pending = jobs.read_artifact(slug, INPUT, {}) or {}
            if pending.get('job_revision') == row.get('updated_at'):
                excluded.add(slug)
    return results, excluded
