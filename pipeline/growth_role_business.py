from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import requests
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'pipeline'))

from comparison_acceptance import (
    blocked, product_issues, receipt_issues,
)
from semantic_review import independent_review
from responses_provider import ResponsesError
from analytics_feedback import load_feedback
from affiliate_config import AMAZON_TRACKING_ID
from adaptive_publish import AdaptivePublishController
from discovery_adapters import AutositeDiscoveryAdapter
from feedback_task_bridge import sync_feedback_to_task_event
from eyecatch_router import EyecatchRoutingError, ensure_routed_eyecatch
from codex_provider import DESIGNER_SURFACE, PLANNING_SURFACE, context_session_id, record_context_quality
from payload_schema import validate_evidence, validate_payload, match_refs
from planning_runtime import PlanningError, discover_candidates, rank_candidates
from publish_gate import (
    require_publishing_enabled, PublishGate, PublishGateError, recover_unpublished_commit_after_remote_race, sync_clean_main,
)
from product_selection import ProductSelectionError, dedupe_content_products, select_six
from product_sources import fetch_amazon_item_source
from manufacturer_research import research_selected
from publish_payload import run as publish_payload
from production_deploy import verify as verify_production_deploy, ProductionDeployError
from qa import run_qa
from renderer import render_article
from review_gate import run_review_gate
from writer_runtime import WriterInvocationError, invoke_writer
from recovery_provider_policy import active_policy, require_local_provider_allowed
from local_semantic_review import split_local_review
from growth_recovery import (
    all_jobs, create_job, eligible_job, job_dir, load_job, mark_failure, mark_published,
    materialize_for_publish, read_artifact, record_execution, save_eyecatch,
    save_writer_result, set_stage, WRITER_MAX_ATTEMPTS, write_artifact,
    request_product_reselection, replace_product_evidence,
)

REPORT = ROOT / 'data' / 'growth_last_run.json'
BASE = 'https://www.sellemy.jp'


class GrowthRuntimeError(RuntimeError):
    pass


class PublishRaceError(GrowthRuntimeError):
    def __init__(self, message: str, *, candidate_commit: str):
        super().__init__(message)
        self.candidate_commit = candidate_commit


def _git(*args: str) -> str:
    return subprocess.check_output(['git', *args], cwd=ROOT, text=True).strip()


def require_clean_current_main() -> str:
    try:
        return sync_clean_main(ROOT)['head_after']
    except PublishGateError as exc:
        raise GrowthRuntimeError(str(exc)) from exc


def _price(value) -> int | None:
    match = re.search(r'[0-9][0-9,]*', str(value or ''))
    return int(match.group().replace(',', '')) if match else None


def product_search_query(topic: dict) -> str:
    """Keep editorial intent words out of Amazon product discovery."""
    query = str(topic.get('query') or '').strip()
    query = re.sub(r'(?<!\S)(比較|おすすめ|ランキング|選び方|6選|2026|2025)(?!\S)', ' ', query)
    query = re.sub(r'\s+', ' ', query).strip()
    return query


def discover_products(topic: dict, *, cache_only: bool) -> list[dict]:
    adapter = AutositeDiscoveryAdapter()
    rows = adapter.search_cache(topic['query'], limit=30) if cache_only else adapter.search_amazon_live(product_search_query(topic), limit=30)
    excluded = set(topic.get('_exclude_asins') or [])
    max_products = min(int(topic.get('_max_products', 10)), 30) if not cache_only else 30
    candidates, seen = [], set()
    for row in rows[:30] if not cache_only else rows:
        asin = (row.get('asin') or '').upper()
        from product_candidate_registry import is_ng
        if is_ng(asin):
            continue
        title, image = (row.get('title') or '').strip(), (row.get('image_url') or '').strip()
        if not re.fullmatch(r'[A-Z0-9]{10}', asin) or not title or not image or asin in seen or asin in excluded:
            continue
        if row.get('sponsored'):
            continue
        rating, count = row.get('rating'), row.get('review_count')
        if not cache_only:
            if topic.get('_fresh_review_candidates') is True:
                from fresh_review_count import eligible_rating, possible_unrated
                if not (eligible_rating(row,0) or possible_unrated(row)):
                    continue
            elif rating is None or count is None or rating < 4.0 or count < 100:
                continue
        seen.add(asin)
        candidates.append({
            'asin': asin, 'amazon_title': title, 'brand': (row.get('brand') or '').strip(),
            'image_url': image, 'observed_price': _price(row.get('catalog_price_jpy') if topic.get('candidate_first') is True and not cache_only else row.get('price')),
            'discovery_score': row.get('score', 1), 'rating': rating, 'review_count': count,
        })
        if len(candidates) >= max_products:
            break
    if not cache_only and candidates and not topic.get('_raw_only'):
        def verified_source(candidate):
            try:
                return fetch_amazon_item_source(candidate['asin'], candidate['amazon_title'])
            except Exception:
                return None

        with ThreadPoolExecutor(max_workers=6) as executor:
            sources = executor.map(verified_source, candidates)
            candidates = [dict(candidate, brand=(source or {}).get('brand') or candidate['brand'],
                               sources=[source] if source else [], provisional=not bool(source))
                          for candidate, source in zip(candidates, sources)]
    if not cache_only and topic.get('_fresh_review_candidates') is True:
        from candidate_first import _rank
        candidates.sort(key=_rank)
    distinct, _removed = dedupe_content_products(candidates)
    return distinct



def _product_queries(topic: dict):
    """Exactly three searches: approved theme x each of three approved axes."""
    base = product_search_query(topic)
    axes = topic.get('comparison_axes') or []
    if not base or len(axes) != 3:
        raise ProductSelectionError('product discovery requires a theme and exactly three approved axes')
    queries = []
    for axis in axes:
        keywords = axis.get('keywords') or []
        if not keywords or not str(keywords[0]).strip():
            raise ProductSelectionError('product discovery axis lacks Amazon search keyword')
        # Popularity is measured by existing ratings/review counts, not by
        # finding the literal word 'popular' in a technical specification.
        theme = str(topic.get('product_theme') or base).strip()
        query = (theme if topic.get('product_theme') else f'{base} {str(keywords[0]).strip()}') if axis.get('id') == 'popular' else f'{theme} {str(keywords[0]).strip()}'
        if query in queries:
            raise ProductSelectionError('product discovery axes produced duplicate search keywords')
        queries.append(query)
    return queries


def _verified_product(candidate: dict, *, cache_only: bool, strict_source: bool = False) -> dict | None:
    """Validate listing identity; optional evidence acquisition must not veto an item."""
    if not all(str(candidate.get(field) or '').strip() for field in ('asin','amazon_title','image_url')):
        return None
    if cache_only:return candidate
    existing = [source for source in candidate.get('sources') or []
                if isinstance(source, dict) and source.get('verified') is True
                and str(source.get('excerpt') or '').strip()]
    if existing:return candidate
    if strict_source:
        # Fresh admission requires a verified item page. A provider outage
        # must not silently consume an eligible search candidate.
        source = fetch_amazon_item_source(candidate['asin'], candidate['amazon_title'], review_status=True)
    else:
        try:
            source = fetch_amazon_item_source(candidate['asin'], candidate['amazon_title'])
        except Exception:
            source = None
    if isinstance(source, dict) and source.get('verified') is True and str(source.get('excerpt') or '').strip():
        return {**candidate, 'brand':source.get('brand') or candidate.get('brand',''),
                'sources':[source], 'provisional':False}
    # No manufacturer-wide lookup for ordinary product identification. Claim
    # QA must still reject unsubstantiated material performance assertions.
    return {**candidate,'sources':list(candidate.get('sources') or []),'provisional':True}


def _verified_unrated_product(candidate):
    from fresh_review_count import official_confirmed
    source = fetch_amazon_item_source(candidate['asin'],candidate['amazon_title'],review_status=True)
    if not source or source.get('verified') is not True or source.get('has_observed_rating'):
        return None
    observed = source.get('observed_review_count')
    if observed != 0 and not (observed is None and candidate.get('review_count') == 0):
        return None
    row = {**candidate, 'review_count':0, 'rating':None,
           'amazon_title':source.get('title') or candidate['amazon_title'],
           'brand':source.get('brand') or candidate.get('brand',''), 'sources':[source]}
    result = research_selected([row],exact_identity=True)[0]
    return result if official_confirmed(result) else None


def collect_unique_products(topic: dict, *, cache_only: bool, existing: list[dict] | None = None,
                            target_new: int = 6, used_queries: set[str] | None = None,
                            max_searches: int = 3, rejected_asins: set[str] | None = None) -> tuple[list[dict], dict]:
    """Verify each found product before admission; cap at 10 evidenced items per axis.

    A duplicate may change axis only to fill a deficient axis (fewer than two)
    while leaving at least two evidenced items on its original axis.
    """
    axes = topic['comparison_axes']
    axis_ids = {axis['id'] for axis in axes}
    original, _ = dedupe_content_products(list(existing or []))
    kept = [p for p in original if p.get('discovery_axis_id') in axis_ids
            and all(str(p.get(k) or '').strip() for k in ('asin','amazon_title','image_url'))]
    rejected = set(rejected_asins or [])
    retained_count = len(kept)
    attempts = []
    cross_axis_duplicates = {axis['id']: set() for axis in axes}
    examined_asins = {p['asin'] for p in kept} | rejected
    for axis, query in zip(axes, _product_queries(topic)):
        axis_id = axis['id']
        for retry in range(min(max_searches, 3) + 1):
            count = sum(p.get('discovery_axis_id') == axis_id for p in kept)
            if count >= 10:
                break
            try:
                # Search results are NOT admitted candidates. Review the found
                # products sequentially, stopping at ten evidenced admissions.
                discoveries = discover_products({**topic, 'query': query,
                    '_exclude_asins': sorted(rejected), '_max_products': 30,
                    '_raw_only': not cache_only}, cache_only=cache_only)
                admitted = 0
                for candidate in discoveries:
                    if sum(p.get('discovery_axis_id') == axis_id for p in kept) >= 10:
                        break
                    asin = candidate.get('asin')
                    other = next((p for p in kept if p['asin'] == asin), None)
                    if other:
                        if other['discovery_axis_id'] != axis_id:
                            cross_axis_duplicates[axis_id].add(asin)
                        continue
                    if asin in examined_asins:
                        continue
                    examined_asins.add(asin)
                    product = _verified_product(candidate, cache_only=cache_only)
                    if product is None:
                        continue
                    distinct, _ = dedupe_content_products([*kept, product])
                    if len(distinct) != len(kept) + 1:
                        continue
                    kept.append({**product, 'discovery_axis_id': axis_id})
                    admitted += 1
                count = sum(p.get('discovery_axis_id') == axis_id for p in kept)
                attempts.append({'axis_id': axis_id, 'query': query, 'retry': retry,
                                 'found': len(discoveries), 'new': admitted,
                                 'moved': 0, 'candidate_count': count,
                                 'complete': count >= 2})
            except Exception as exc:
                attempts.append({'axis_id': axis_id, 'query': query, 'retry': retry,
                                 'found': 0, 'new': 0, 'complete': False,
                                 'error': f'{type(exc).__name__}: {exc}'})
    # Reassignment happens only after all searches have finished: a duplicate
    # discovered during collection is not grounds for premature movement.
    for axis in axes:
        target = axis['id']
        for asin in sorted(cross_axis_duplicates[target]):
            if sum(p.get('discovery_axis_id') == target for p in kept) >= 2:
                break
            product = next((p for p in kept if p['asin'] == asin), None)
            if not product:
                continue
            origin = product['discovery_axis_id']
            if sum(p.get('discovery_axis_id') == origin for p in kept) <= 2:
                continue
            product['discovery_axis_id'] = target
            attempts.append({'axis_id': target, 'event': 'deficient_axis_duplicate_transfer',
                             'asin': asin, 'from_axis_id': origin, 'moved': 1})
    complete = all(sum(p.get('discovery_axis_id') == a['id'] for p in kept) >= 2 for a in axes)
    return kept, {'added_unique': len(kept) - retained_count,
                  'candidate_count': len(kept), 'complete': complete, 'attempts': attempts}


def _replace_unproductive_axes(topic: dict, products: list[dict], *, cache_only: bool,
                                prior_ids: set[str] | None = None) -> tuple[list[dict], list[dict]]:
    """Swap an unproductive angle for a Planner-generated one; keep exactly 3 axes."""
    if cache_only:
        return products, []
    from planning_runtime import propose_replacement_axis, PlanningError
    changes = []
    from comparison_acceptance import source_text
    from product_candidate_registry import is_ng
    from product_selection import dedupe_content_products
    eligible, _ = dedupe_content_products([
        p for p in products if not is_ng(p.get('asin')) and source_text(p).strip()])
    tried = set(prior_ids or []) | {a['id'] for a in topic['comparison_axes']}
    for index, axis in enumerate(list(topic['comparison_axes'])):
        if sum(p.get('discovery_axis_id') == axis['id'] for p in eligible) >= 2:
            continue
        # One new proposal for this unproductive angle in a single execution.
        try:
            replacement = propose_replacement_axis(topic, axis, tried_axis_ids=sorted(tried))
            if replacement['id'] in tried:
                raise PlanningError('replacement axis already attempted')
            trial_topic = {**topic, 'comparison_axes': [
                replacement if j == index else old for j, old in enumerate(topic['comparison_axes'])]}
            current = [p for p in products if p.get('discovery_axis_id') != axis['id']]
            found, trace = collect_unique_products(trial_topic, cache_only=cache_only, existing=current)
            tried.add(replacement['id'])
            changes.append({'from': axis['id'], 'to': replacement['id'],
                            'found': sum(p.get('discovery_axis_id') == replacement['id'] for p in found),
                            'attempts': trace['attempts']})
            replacement_eligible, _ = dedupe_content_products([
                p for p in found if not is_ng(p.get('asin')) and source_text(p).strip()])
            if sum(p.get('discovery_axis_id') == replacement['id'] for p in replacement_eligible) >= 2:
                topic['comparison_axes'][index] = replacement
                products = found
            else:
                changes[-1]['reason'] = 'replacement also insufficient; old axis preserved'
        except (PlanningError, ProductSelectionError) as exc:
            changes.append({'from': axis['id'], 'error': str(exc)})
    return products, changes


def _has_verified_product_source(product: dict) -> bool:
    return any(isinstance(source, dict) and source.get('verified') is True
               and str(source.get('excerpt') or '').strip()
               for source in product.get('sources') or [])


def replenish_products(topic: dict, products: list[dict], *, cache_only: bool,
                       max_batches: int = 1) -> tuple[list[dict], list[dict]]:
    # No second search round or generic keyword supplementation.
    return products, []


def _researchable_candidates(products: list[dict], *, cache_only: bool) -> bool:
    return not cache_only and bool(products) and all(
        isinstance(product, dict)
        and all(product.get(key) for key in ('asin', 'amazon_title', 'image_url'))
        and isinstance(product.get('sources'), list)
        for product in products
    )


def select_viable_topic(
    planning_candidates: list[dict] | None, feedback: dict, *, cache_only: bool,
    max_rounds: int | None = None, regenerate_after_supplied: bool = False, fresh_review_policy: bool = False
) -> tuple[dict, list[dict], list[dict]]:
    # Consider each novel candidate; request new batches only while they add novel slugs.
    probes = []
    tried_slugs: set[str] = set()
    # Explicitly bounded even for direct callers. The scheduled fresh-create
    # path passes one candidate with regeneration disabled.
    rounds = range(max_rounds if max_rounds is not None else 2)
    for round_index in rounds:
        source = (planning_candidates if round_index == 0 and planning_candidates is not None
                  else discover_candidates())
        ranked = [row for row in rank_candidates(source, feedback) if row['slug'] not in tried_slugs]
        if not ranked:
            # A repeated group is not permission to retry the same topics.
            error = PlanningError('planning produced no novel themes; requires a changed candidate set')
            error.viability_probes = probes
            raise error
        for topic in ranked:
            tried_slugs.add(topic['slug'])
            if topic.get('candidate_first') is True:
                return _select_candidate_first_topic(topic, feedback, cache_only=cache_only,
                                                     provider=getattr(source,'provider_metadata',None),
                                                     fresh_review_policy=fresh_review_policy)
            try:
                products, discovery_trace = collect_unique_products(topic, cache_only=cache_only)
                if not discovery_trace['complete']:
                    products, swaps = _replace_unproductive_axes(topic, products, cache_only=cache_only)
                    if swaps:
                        discovery_trace['axis_replacements'] = swaps
                    discovery_trace['complete'] = all(
                        sum(p.get('discovery_axis_id') == axis['id'] for p in products) >= 2
                        for axis in topic['comparison_axes'])
                probes.append({'round': round_index + 1, 'slug': topic['slug'], 'candidate_count': len(products), 'discovery': discovery_trace, 'error': ''})
            except Exception as exc:
                products, discovery_trace = [], {'complete': False, 'attempts': []}
                probes.append({'round': round_index + 1, 'slug': topic['slug'], 'candidate_count': 0, 'error': f'{type(exc).__name__}: {exc}'})
            if len(products) >= 6 and discovery_trace['complete']:
                try:
                    # Source fetch failure is a recorded unknown, not a planning veto.
                    unavailable = [p['asin'] for p in products if not any(
                        isinstance(src, dict) and src.get('verified') is True
                        and str(src.get('excerpt') or '').strip()
                        for src in p.get('sources') or [])]
                    if unavailable:
                        probes[-1]['unavailable_source_asins'] = unavailable
                    six, selection = select_six(products, topic, feedback)
                    from safety_recall import unsafe_products
                    for safety_retry in range(3):
                        flags, _ = unsafe_products(six)
                        if not flags:
                            break
                        if any(flag['status']=='NOT_CHECKED' for flag in flags):
                            from safety_government_feed import GovernmentFeedUnavailable
                            raise GovernmentFeedUnavailable('official recall register has not completed refresh')
                        rejected = {flag['asin'] for flag in flags}
                        excluded.update(rejected)
                        retained = [p for p in six if p['asin'] not in rejected]
                        products, retry_trace = collect_unique_products(
                            topic, cache_only=cache_only, existing=retained,
                            rejected_asins=excluded, max_searches=1)
                        probes[-1].setdefault('safety_research', []).append({
                            'round': safety_retry + 1, 'blocked_asins': sorted(rejected),
                            'retained': len(retained), 'discovery': retry_trace})
                        if len(products) != 6 or not retry_trace['complete']:
                            raise ProductSelectionError('product safety replacement unavailable')
                        six, selection = select_six(products, topic, feedback, pinned=retained)
                    else:
                        flags, _ = unsafe_products(six)
                    if flags:
                        raise ProductSelectionError('product safety replacement exhausted')
                    evidence = build_evidence(topic, six, selection)
                    acceptance = independent_review(evidence)
                    issues = receipt_issues(acceptance, evidence)
                    excluded = set()
                    # Only rejected identities are replaced. Successful items keep their axis.
                    for qa_retry in range(2):
                        if not issues or cache_only:
                            break
                        reviewed = (acceptance.get('review') or {}).get('products') or []
                        by_ref = {row['ref']: row for row in evidence['products']}
                        failed_refs = {row['ref'] for row in reviewed if isinstance(row, dict)
                                       and row.get('topic_fit') is False}
                        # Missing sources alone never replace all six products.
                        rejected = {by_ref[ref]['asin'] for ref in failed_refs if ref in by_ref}
                        if not rejected:
                            break
                        excluded.update(rejected)
                        retained = [p for p in six if p['asin'] not in rejected]
                        products, retry_trace = collect_unique_products(
                            topic, cache_only=cache_only, existing=retained, rejected_asins=excluded,
                            max_searches=1)
                        probes[-1].setdefault('qa_research', []).append({
                            'round': qa_retry + 1, 'replaced': len(rejected),
                            'retained': len(retained), 'discovery': retry_trace})
                        if len(products) != 6 or not retry_trace['complete']:
                            issues = ['QA-rejected products could not be replenished']
                            break
                        six, selection = select_six(products, topic, feedback, pinned=retained)
                        evidence = build_evidence(topic, six, selection)
                        acceptance = independent_review(evidence)
                        issues = receipt_issues(acceptance, evidence)
                    if issues:
                        probes[-1]['acceptance'] = blocked(issues)
                        continue
                except ProductSelectionError as exc:
                    probes[-1]['acceptance'] = blocked([str(exc)])
                    continue
                selected = {**topic, '_product_acceptance': acceptance,
                            '_accepted_selection_asins': [p['asin'] for p in six],
                            '_accepted_selection_metadata': selection,
                            'selection_reason': 'six products passed independent evidence acceptance'}
                if getattr(source, 'provider_metadata', None):
                    selected['_planning_provider_metadata'] = source.provider_metadata
                # Pass the exact reviewed six onward: discovery rows may lack
                # selection_reason and must not replace signed QA evidence.
                return selected, six, probes
        # Supplied candidates are a complete batch; do not regenerate them.
        if planning_candidates is not None and not regenerate_after_supplied:
            break
    error = PlanningError('all novel planning candidates failed independent comparison acceptance')
    error.viability_probes = probes
    raise error


def _refresh_replacement_price(product):
    source=fetch_amazon_item_source(product['asin'],product['amazon_title'],include_price=True)
    if not source or source.get('verified') is not True or not source.get('observed_price'):
        return None
    return {k:source[k] for k in ('observed_price','candidate_price_observed_at','candidate_price_source')}


def _near_complete_exact_item_retry(state, progress):
    """Only a due ordinary exact item-source failure, never a shared auth gate."""
    from datetime import datetime, timezone
    retry = state.get('provider_retry') or {}
    asin = retry.get('asin')
    if (state.get('source') != 'runtime' or state.get('status') != 'ACTIVE'
            or state.get('current_stage') != 'WRITER_PENDING' or state.get('review_id')
            or state.get('published_commit') or retry.get('role') != 'product'
            or retry.get('scope') != 'item' or not isinstance(asin, str)
            or state.get('last_failure_code') != 'PROVIDER_TEMPORARILY_UNAVAILABLE'
            or state.get('last_failure_reason') != 'SourceTemporarilyUnavailable: mandatory Amazon review-status source unavailable for ' + asin
            or (state.get('runtime_retries') or {}).get('product', 0) < 3
            or progress.get('fresh_in_progress') is not True
            or progress.get('complete') is True
            or (progress.get('discovery_trace') or {}).get('verification_complete') is not False):
        return None
    try:
        if datetime.fromisoformat(state['next_retry_at']) > datetime.now(timezone.utc):
            return None
    except (KeyError, TypeError, ValueError):
        return None
    return asin


def _select_candidate_first_topic(topic,feedback,*,cache_only,provider=None,prior=None,excluded=(),fresh_review_policy=False,replacement=None):
    from candidate_first import collect, materialize, materialize_replacement, InvalidGroupingOutput, GroupingBlocked
    from safety_recall import unsafe_products
    fresh = None
    bounded_grouping_resume = False
    slug=topic['slug']
    progress=read_artifact(slug,'product-search-progress.json',{}) or {}
    durable=progress.get('fresh_in_progress') is True
    def save_progress(pool,raw,done,excluded_now,trace):
        if not durable:
            return
        current=read_artifact(slug,'product-search-progress.json',{}) or {}
        write_artifact(slug,'product-search-progress.json',{
            **current,'candidates':list(pool),'raw_candidates':list(raw.values()),
            'done_queries':sorted(done),'excluded_asins':sorted(excluded_now),
            'discovery_trace':trace,'resume_stage':'product','complete':False})
    def checkpoint(**updates):
        if durable:
            current=read_artifact(slug,'product-search-progress.json',{}) or {}
            write_artifact(slug,'product-search-progress.json',{**current,**updates})
    if fresh_review_policy and not cache_only:
        from fresh_review_count import FreshReviewPool, POLICY
        recover_unverified_asins = set()
        if durable and progress.get('discovery_trace', {}).get('verification_complete') is False:
            state = load_job(slug)
            retry = state.get('provider_retry') or {}
            if (state.get('source') == 'runtime' and not state.get('published_commit')
                    and state.get('status') == 'ACTIVE'
                    and state.get('current_stage') == 'WRITER_PENDING'
                    and state.get('last_failure_code') == 'PROVIDER_TEMPORARILY_UNAVAILABLE'
                    and retry.get('role') == 'product'):
                from product_candidate_registry import is_ng
                recover_unverified_asins = {
                    p['asin'] for p in progress.get('raw_candidates', [])
                    if p.get('asin') and not is_ng(p['asin'])}
        fresh = FreshReviewPool(topic,search=discover_products,
                               verify=lambda candidate, cache_only: _verified_product(candidate, cache_only=cache_only, strict_source=True),
                               verify_unrated=_verified_unrated_product,dedupe=dedupe_content_products,
                               exclude=excluded,prior=prior,checkpoint=save_progress if durable else None,
                               saved=progress if durable else None, require_verified_source=True,
                               recover_unverified_asins=recover_unverified_asins)
        alternate = None
        snapshot_resume = progress.get('grouping_snapshot_recovery_v1') or {}
        final_peer = fresh.trace.get('grouping_saved_peer_final_pass_v1') or {}
        if durable and replacement is None and (snapshot_resume or final_peer.get('status') == 'started'):
            bounded_grouping_resume = True
            rejected = snapshot_resume.get('excluded_asins') or final_peer.get('excluded_asins') or []
            alternate = fresh.final_grouping_saved_peers(rejected)
            if alternate is None:
                alternate = [p for p in fresh.pool if p['asin'] not in set(rejected)]
                # A malformed/later-stage receipt must not let an old
                # rejected selection through as a new complete set.
                if len(alternate) >= 6:
                    raise GrowthRuntimeError('bounded grouping checkpoint cannot be resumed safely')
        if not bounded_grouping_resume and durable and replacement is None and len(fresh.pool) in (4, 5):
            failed_asin = _near_complete_exact_item_retry(load_job(slug), progress)
            if failed_asin and not (fresh.trace.get('near_complete_item_alternate_v1')):
                from growth_recovery import defer_if_provider_waiting
                if defer_if_provider_waiting(slug,'product'):
                    raise GrowthRuntimeError('Product provider cooldown pending')
                alternate = fresh.complete_from_saved_peers(failed_asin)
        pool,trace=(alternate if alternate is not None else fresh.fill()),fresh.trace
        if len(pool) < 6 and not bounded_grouping_resume:
            pool = fresh.supplement_shortage()
        topic={**topic,'review_count_policy':POLICY}
    else:
        pool,trace=collect(topic,search=discover_products,verify=_verified_product,
                           dedupe=dedupe_content_products,cache_only=cache_only,exclude=excluded,prior=prior)
    probes=[{'slug':topic['slug'],'candidate_count':len(pool),'discovery':trace}]
    if fresh is not None and len(pool) < 6:
        from comparison_acceptance import digest
        reason = f'Only {len(pool)} candidates have verified product-page evidence; six required before Writer'
        detail = {'reason':reason, 'candidate_count':len(pool), 'shortage':True,
                  'missing_verified_product_evidence':True}
        probes[0]['grouping_block']=detail
        if durable and replacement is None:
            from growth_recovery import hold_fresh_grouping
            hold_fresh_grouping(slug,detail,digest(pool))
        error=GroupingBlocked(reason,shortage=True)
        error.viability_probes=probes
        raise error
    remaining=pool
    rejected_for_repair=set(excluded)
    final_grouping_pass = False
    for attempt in range(4):
        if (bounded_grouping_resume and attempt > 0) or (attempt == 3 and not final_grouping_pass):
            break
        # Retain the Planner output on technical interruption during Product QA.
        saved=read_artifact(slug,'product-search-progress.json',{}) or {} if durable else {}
        from comparison_acceptance import digest
        pool_revision=digest(remaining)
        checkpoint(candidates=remaining, resume_stage='planner', pool_revision=pool_revision)
        try:
            grouped=saved.get('grouped') or {}
            if (durable and saved.get('grouped_pool_revision')==pool_revision
                    and grouped.get('topic') and grouped.get('products') and grouped.get('selection')):
                final,six,selection=grouped['topic'],grouped['products'],grouped['selection']
            else:
                if durable:
                    from growth_recovery import defer_if_provider_waiting
                    if defer_if_provider_waiting(slug,'planning'):
                        raise GrowthRuntimeError('Planner provider cooldown pending')
                if replacement is not None:
                    final,six,selection=materialize_replacement(topic,remaining,replacement,rejected_for_repair,refresh_price=None if cache_only else _refresh_replacement_price)
                else:
                    final,six,selection=materialize(topic,remaining)
        except GroupingBlocked as exc:
            detail = {'reason':str(exc)[:1400], 'candidate_count':len(remaining),
                      'excluded_asins': sorted(exc.rejected_asins), 'shortage':exc.shortage}
            probes[0].update(grouping_block=detail, grouping_pool_sha256=digest(remaining))
            exc.viability_probes = probes
            if (not bounded_grouping_resume and fresh is not None and replacement is None and exc.shortage
                    and exc.rejected_asins and attempt < 2):
                rejected_for_repair.update(exc.rejected_asins)
                remaining = fresh.reject(exc.rejected_asins)
                if len(remaining) < 6:
                    remaining = fresh.supplement_shortage()
                if len(remaining) >= 6 and digest(remaining) != pool_revision:
                    continue
                detail['candidate_count'] = len(remaining)
            elif (not bounded_grouping_resume and fresh is not None and replacement is None and durable
                  and exc.shortage and exc.rejected_asins and attempt == 2):
                repaired = fresh.final_grouping_saved_peers(exc.rejected_asins)
                if repaired is not None:
                    remaining = repaired
                    rejected_for_repair.update(exc.rejected_asins)
                    if len(remaining) >= 6 and digest(remaining) != pool_revision:
                        final_grouping_pass = True
                        continue
                    detail['candidate_count'] = len(remaining)
            if durable and replacement is None and not cache_only:
                from growth_recovery import hold_fresh_grouping
                hold_fresh_grouping(slug, detail, digest(remaining))
            raise
        except (ValueError, PlanningError) as exc:
            probes[0].update(error=str(exc), candidate_count=len(remaining),
                             candidate_asins=[p['asin'] for p in remaining])
            if isinstance(exc, (PlanningError,InvalidGroupingOutput)):
                if isinstance(exc,PlanningError):
                    exc.viability_probes=probes
                    raise
                error=PlanningError('Planner output contract: '+str(exc))
                error.viability_probes=probes
                raise error from exc
            err=ProductSelectionError(str(exc));err.viability_probes=probes
            raise err from exc
        checkpoint(resume_stage='product',grouped_pool_revision=pool_revision,grouped={'topic':final,'products':six,'selection':selection})
        if durable:
            from growth_recovery import defer_if_provider_waiting
            if defer_if_provider_waiting(slug,'product'):
                raise GrowthRuntimeError('Product provider cooldown pending')
        flags,_=unsafe_products(six)
        if any(f['status']=='NOT_CHECKED' for f in flags):
            from safety_government_feed import GovernmentFeedUnavailable
            raise GovernmentFeedUnavailable('official recall register has not completed refresh')
        if flags:
            rejected={f['asin'] for f in flags}
            if not rejected & {p['asin'] for p in remaining}:
                raise ProductSelectionError('product safety check did not supply exact candidates')
            if fresh is not None and (bounded_grouping_resume or attempt >= 2):
                break
            rejected_for_repair.update(rejected)
            remaining=fresh.reject(rejected) if fresh is not None else [p for p in remaining if p['asin'] not in rejected]
            continue
        evidence=build_evidence(final,six,selection)
        acceptance=saved.get('accepted_product_receipt') if durable else None
        if not acceptance or receipt_issues(acceptance,evidence):
            acceptance=independent_review(evidence)
        issues=receipt_issues(acceptance,evidence)
        if not issues:
            checkpoint(accepted_product_receipt=acceptance)
            final.update(_product_acceptance=acceptance,_accepted_selection_asins=[p['asin'] for p in six],
                         _accepted_selection_metadata=selection,
                         selection_reason='six products passed independent evidence acceptance')
            if provider: final['_planning_provider_metadata']=provider
            if fresh is not None:
                probes[0]['candidate_count']=len(remaining)
            probes[0]['grouping_mode']=selection['grouping_mode']
            final['_verified_candidate_pool']=remaining
            return final,six,probes
        by_ref={p['ref']:p['asin'] for p in evidence['products']}
        rejected={by_ref[c['ref']] for c in (acceptance.get('review') or {}).get('products',[])
                  if c.get('topic_fit') is False and c.get('ref') in by_ref}
        if not rejected:
            probes[0].update(error='; '.join(issues),candidate_asins=[p['asin'] for p in remaining],
                             acceptance={'reasons':issues})
            err=ProductSelectionError('; '.join(issues));err.viability_probes=probes
            raise err
        if fresh is not None and (bounded_grouping_resume or attempt >= 2):
            break
        rejected_for_repair.update(rejected)
        remaining=fresh.reject(rejected) if fresh is not None else [p for p in remaining if p['asin'] not in rejected]
    probes[0].update(error='candidate-first safety or product QA replacement exhausted',
                     candidate_asins=[p['asin'] for p in remaining])
    err=ProductSelectionError(probes[0]['error']);err.viability_probes=probes
    raise err


def _compact_search_key(product: dict) -> str:
    brand = re.sub(r'(のストアを表示|ブランド[:：]?)', '', str(product.get('brand') or '')).strip(' ：:')
    title = re.sub(r'【[^】]{0,40}】|\[[^\]]{0,40}\]', ' ', str(product.get('amazon_title') or ''))
    title = re.sub(r'\s+', ' ', title).strip()
    if brand and title.lower().startswith(brand.lower()):
        title = title[len(brand):].lstrip(' ：:-')
    core = title[:32].rstrip(' 、,/・')
    key = f'{brand} {core}'.strip() if brand else core
    return key[:48].strip()

def build_evidence(topic: dict, products: list[dict], selection: dict | None = None) -> dict:
    evidence_products = []
    for index, product in enumerate(products, 1):
        asin = product['asin'].upper()
        evidence_products.append({**product, 'ref': f'p{index}', 'product_id': f'AMZ-{asin}', 'asin': asin, 'search_key': _compact_search_key(product)})
    evidence = {
        'slug': topic['slug'], 'category': topic['category'],
        'canonical_url': f'{BASE}/article/{topic["category"]}/{topic["slug"]}.html',
        'eyecatch_image': f'{BASE}/img/{topic["slug"]}/{topic["slug"]}.png',
        'amazon_tag': AMAZON_TRACKING_ID, 'comparison_axes': topic['comparison_axes'],
        'selection': selection or {}, 'products': evidence_products,
    }
    validate_evidence(evidence)
    if topic.get('_product_acceptance'):
        evidence['product_acceptance'] = topic['_product_acceptance']
    return evidence


def product_image_audit_required(slug):
    state=load_job(slug)
    return (state.get('source')=='runtime' and
            os.environ.get('SELLEMY_REQUIRE_PRODUCT_IMAGE_AUDIT')=='1')


def saved_product_image_audit(slug, evidence):
    from product_image_audit import valid_image_receipt
    receipt=read_artifact(slug,'product-image-audit.json',{}) or {}
    return receipt if valid_image_receipt(receipt,evidence.get('products',[])) else None


from growth_recovery import ordinary_role_boundary

def _confirmed_failed_image_replacement_ref(slug, evidence, receipt, asin):
    """A current positive image-identity NG is independent of an item outage."""
    from product_image_audit import image_manifest, canonical_image_url
    state = load_job(slug)
    if (state.get('source') != 'runtime' or state.get('status') != 'ACTIVE'
            or state.get('current_stage') not in {'WRITER_PENDING','QA_FAILED'}
            or state.get('published_commit') or state.get('review_id')):
        return None
    products = evidence.get('products') or []
    if (not isinstance(products,list) or len(products) != 6 or not all(isinstance(p,dict) for p in products)
            or not isinstance(receipt,dict)
            or receipt.get('status') != 'FAIL'
            or receipt.get('manifest_sha256') != image_manifest(products)):
        return None
    matched = [p for p in products if p.get('asin') == asin]
    if len(matched) != 1:
        return None
    product = matched[0]; ref = product.get('ref')
    checks_all=receipt.get('identity_checks'); images_all=receipt.get('images')
    if not isinstance(checks_all,list) or not isinstance(images_all,list):
        return None
    checks = [c for c in checks_all if isinstance(c,dict) and c.get('ref') == ref]
    images = [i for i in images_all if isinstance(i,dict) and i.get('ref') == ref]
    if (len(checks) != 1 or len(images) != 1 or checks[0].get('verdict') != 'FAIL'
            or not str(checks[0].get('reason') or '').strip()
            or not re.fullmatch(r'[a-f0-9]{64}', str(checks[0].get('sha256') or ''))
            or checks[0]['sha256'] != images[0].get('sha256')
            or images[0].get('asin') != asin
            or canonical_image_url(images[0].get('url') or '') != canonical_image_url(product.get('image_url') or '')):
        return None
    # Never turn an outage into new Product discovery. Permit this exact
    # rejected image candidate to leave selection only with a saved complete
    # pool of at least six other exact, already verified item identities.
    progress = read_artifact(slug,'product-search-progress.json',{}) or {}
    if not isinstance(progress,dict) or progress.get('complete') is not True:
        return None
    excluded = progress.get('excluded_asins') or []
    candidates = progress.get('candidates')
    if not isinstance(excluded,list) or not all(isinstance(x,str) for x in excluded) or not isinstance(candidates,list):
        return None
    excluded = set(excluded) | {asin}
    verified = set()
    for item in candidates:
        if not isinstance(item,dict):
            continue
        key = str(item.get('asin') or '')
        if (key in excluded or not re.fullmatch(r'[A-Z0-9]{10}',key)
                or not item.get('image_url') or item.get('provisional') is True):
            continue
        sources=item.get('sources')
        if not isinstance(sources,list):
            continue
        if any(z.get('verified') is True and str(z.get('excerpt') or '').strip()
               and re.match(r'^https://www\.amazon\.co\.jp/(?:dp|gp/product)/'+key+r'(?:[/?#]|$)',str(z.get('url') or ''),re.I)
               for z in sources if isinstance(z,dict)):
            verified.add(key)
    return ref if len(verified) >= 6 else None


@ordinary_role_boundary('product')
def ensure_product_images(slug):
    """Existing Product role verifies / repairs the six image dependencies before Writer."""
    from product_image_audit import audit_remote_product_images, valid_image_receipt
    from growth_recovery import (defer_provider, hold_product_review_conflict,
                                 record_review_product_rejection, request_product_verification)
    from comparison_acceptance import digest, evidence_content
    evidence=read_artifact(slug,'evidence.json',{}) or {}
    products=evidence.get('products',[])
    if not product_image_audit_required(slug) or saved_product_image_audit(slug,evidence):
        return
    issues=product_issues(evidence)
    # Missing/duplicate image URLs are themselves evidence-validation errors.
    # Repair those here, before asking Product QA to judge the repaired manifest.
    image_defect=any('image_url' in issue or 'content-duplicate image' in issue for issue in issues)
    if issues and not image_defect:
        request_product_verification(slug,evidence,[],'; '.join(issues),integrity=True)
        raise GrowthRuntimeError('Product evidence integrity must be repaired before image audit')
    # If the already-confirmed current image NG survived a previous exact
    # item refresh outage, do not spend another visual QA call or refetch the
    # same broken item. The regular Product rejection path selects a new set.
    state = load_job(slug)
    retry = state.get('provider_retry') or {}
    from growth_recovery import utcnow
    try:
        due = not state.get('next_retry_at') or datetime.fromisoformat(state['next_retry_at']) <= utcnow()
    except (ValueError,TypeError):
        due = False
    prior = read_artifact(slug,'product-image-audit.json',{}) or {}
    if retry.get('role') == 'product' and retry.get('scope') == 'item' and due:
        failed_ref = _confirmed_failed_image_replacement_ref(slug,evidence,prior,retry.get('asin'))
        if failed_ref:
            state=record_review_product_rejection(slug,evidence,[failed_ref],
                'Confirmed exact image identity mismatch; prior exact item image refresh unavailable: '+json.dumps(prior,ensure_ascii=False),
                quality_failure='PRODUCT_IMAGE_MISMATCH')
            if state.get('status')=='FAILED':
                raise GrowthRuntimeError('product image quality limit reached for '+slug)
            return
    try:
        receipt=audit_remote_product_images(products,resolve_similar=True)
        write_artifact(slug,'product-image-audit.json',receipt)
        if valid_image_receipt(receipt,products):
            if issues:
                request_product_verification(slug,evidence,[],'; '.join(issues),integrity=True)
                raise GrowthRuntimeError('Product evidence integrity must be repaired before Writer')
            set_stage(slug,'WRITER_PENDING',event='PRODUCT_IMAGE_AUDIT_PASSED')
            return
        refs={str(issue).split(':',1)[0] for issue in receipt.get('issues',[])}
        refs.update(c['ref'] for c in receipt.get('identity_checks',[]) if c.get('verdict')!='PASS')
        for pair in receipt.get('hard_fail_pairs',[]):
            refs.update((pair['left'],pair['right']))
        for check in receipt.get('visual_checks',[]):
            if check.get('verdict')=='FAIL':
                refs.update(check['invalid_refs'])
            elif check.get('verdict')=='UNKNOWN':
                refs.update((check['left'],check['right']))
        if not refs:
            refs={r for pair in receipt.get('suspect_pairs',[]) for r in (pair['left'],pair['right'])}
        refreshed=[]
        for product in products:
            item=product
            if product.get('ref') in refs:
                from product_sources import SourceTemporarilyUnavailable, ProductAccessRestricted
                try:
                    source=fetch_amazon_item_source(product['asin'],product['amazon_title'],include_image=True,review_status=True)
                except SourceTemporarilyUnavailable as exc:
                    # Scope-specific source failure alone must never reject a
                    # product. Only a bound, positive independent image FAIL
                    # can exclude this same candidate. Preserve the real outage
                    # and existing cooldown after recording that separate NG.
                    failed_ref = (_confirmed_failed_image_replacement_ref(slug,evidence,receipt,exc.asin)
                                  if not isinstance(exc,ProductAccessRestricted) and exc.asin == product['asin'] else None)
                    if failed_ref:
                        state=record_review_product_rejection(slug,evidence,[failed_ref],
                            'Confirmed exact image mismatch; exact item image refresh unavailable: '+json.dumps(receipt,ensure_ascii=False),
                            quality_failure='PRODUCT_IMAGE_MISMATCH')
                        if state.get('status')=='ACTIVE':
                            defer_provider(slug,role='product',reason=f'{type(exc).__name__}: {exc}',item_asin=exc.asin)
                    raise
                if source and source.get('verified') is True and source.get('image_url'):
                    item={**product,'image_url':source['image_url']}
            refreshed.append(item)
        if refreshed!=products:
            candidate={**evidence,'products':refreshed}
            candidate.pop('product_acceptance',None)
            candidate['product_acceptance']=independent_review(candidate)
            if not product_issues(candidate):
                receipt=audit_remote_product_images(refreshed,resolve_similar=True)
                write_artifact(slug,'product-image-audit.json',receipt)
                if valid_image_receipt(receipt,refreshed):
                    # URLs only changed, keep the complete draft and all unchanged product facts.
                    from growth_recovery import reviewer_resume, _commit_quality_success, _iso
                    marker=reviewer_resume(slug)
                    draft=read_artifact(slug,'payload.json',{}) or {}
                    old_qa=read_artifact(slug,'qa.json',{}) or {}
                    from qa import QA_REQUIRED_FLAGS
                    image_only_return=(isinstance(old_qa,dict) and old_qa.get('product_image_audit_pass') is False
                        and all(old_qa.get(k) is True for k in QA_REQUIRED_FLAGS))
                    from editorial_plan import build_editorial_plan
                    prior=read_artifact(slug,'gate-feedback.json',{}) or {}
                    if not isinstance(prior,dict):
                        raise GrowthRuntimeError('invalid Writer handoff feedback')
                    artifacts={name:{} for name in ('qa-certification.json','independent-quality-receipts.json','chat-publish-approval.json')}
                    artifacts.update({'evidence.json':candidate,'product-image-audit.json':receipt,
                        'editorial-plan.json':build_editorial_plan(read_artifact(slug,'topic.json'),candidate,str(prior.get('ceo_rework') or ''))})
                    if draft and (marker or image_only_return):
                        # Preserve the original prose AND its new evidence binding in
                        # the existing atomic quality result, never a partial handoff.
                        from payload_schema import validate_payload, match_refs
                        validate_payload(draft); match_refs(draft,candidate)
                        artifacts['gate-feedback.json']={**prior,'review_resume':{
                            'payload_sha256':digest(draft),'evidence_sha256':digest(evidence_content(candidate)),
                            'metadata':(marker or {}).get('metadata') or {}}}
                    state=load_job(slug)
                    state.pop('provider_retry',None)
                    state.update(current_stage='WRITER_PENDING',status='ACTIVE',next_retry_at=_iso(),
                        last_failure_class=None,last_failure_code=None,last_failure_reason=None,
                        consecutive_quality_failures=0)
                    _commit_quality_success(state,'PRODUCT_IMAGES_REPAIRED',{},artifacts)
                    return
                # Failed replacement URL is not accepted as new evidence.
                write_artifact(slug,'product-image-audit.json',receipt)
        # A network/HTTP availability failure is not a product quality failure.
        issues=receipt.get('issues',[])
        unavailable_refs={str(i).split(':',1)[0] for i in issues if any(marker in str(i) for marker in ('fetch unavailable','invalid image HTTP response (5','invalid image HTTP response (429','invalid image HTTP response (403'))}
        if unavailable_refs and all(str(i).split(':',1)[0] in unavailable_refs for i in issues):
            defer_provider(slug,role='product',reason='Product image fetch unavailable: '+'; '.join(issues))
            raise GrowthRuntimeError('product images unavailable; retry Product, not Writer')
        bad={p['right'] for p in receipt.get('hard_fail_pairs',[])}
        bad.update(c['ref'] for c in receipt.get('identity_checks',[]) if c.get('verdict')=='FAIL')
        bad.update(p['ref'] for p in products if not p.get('image_url'))
        bad.update(r for c in receipt.get('visual_checks',[]) if c.get('verdict')=='FAIL' for r in c['invalid_refs'])
        bad.update(str(i).split(':',1)[0] for i in issues
                   if any(x in str(i) for x in ('host not trusted','invalid image size','could not be visually verified','invalid image HTTP response (404','invalid image HTTP response (410','invalid image HTTP response (200')))
        bad &= {p['ref'] for p in products}
        reason='Product image audit: '+json.dumps(receipt,ensure_ascii=False)
        if bad:
            genuine=bool(receipt.get('hard_fail_pairs') or any(c.get('verdict')=='FAIL' for c in receipt.get('identity_checks',[])+receipt.get('visual_checks',[])))
            ordinary=load_job(slug).get('source')=='runtime'
            if ordinary and genuine:
                state=record_review_product_rejection(slug,evidence,sorted(bad),reason,quality_failure='PRODUCT_IMAGE_MISMATCH')
            else:
                record_review_product_rejection(slug,evidence,sorted(bad),reason)
                set_stage(slug,'WRITER_PENDING',event='PRODUCT_IMAGE_RESELECTION_REQUIRED',detail={'refs':sorted(bad)})
                state=mark_failure(slug,stage='product',failure_class='role_quality',failure_code='PRODUCT_IMAGE_MISMATCH',reason=reason,role_return=True,role='product') if genuine else load_job(slug)
            if state.get('status')=='FAILED':
                raise GrowthRuntimeError('product image quality limit reached for '+slug)
            return
        # No confirmed mismatch: first try the exact-ASIN image refresh above.
        # If the image remains genuinely unresolvable, replace only the
        # unresolved candidate(s). This is evidence availability, not quality NG.
        # For an unresolved pair one replacement is enough; keep the other.
        unresolved={c['ref'] for c in receipt.get('identity_checks',[]) if c.get('verdict')=='UNKNOWN'}
        unresolved.update(c['right'] for c in receipt.get('visual_checks',[]) if c.get('verdict')=='UNKNOWN'
                          and c['left'] not in unresolved)
        unresolved &= {p['ref'] for p in products}
        if not unresolved:
            raise RuntimeError('product image reviewer runtime returned unresolved receipt without affected refs')
        if load_job(slug).get('source')=='runtime':
            record_review_product_rejection(slug,evidence,sorted(unresolved),
                'Image evidence remains unresolved after exact-ASIN image check; candidate replacement, not confirmed mismatch. '+reason)
            set_stage(slug,'WRITER_PENDING',event='PRODUCT_IMAGE_RESELECTION_REQUIRED',
                      detail={'refs':sorted(unresolved),'quality_ng':False})
            return
        hold_product_review_conflict(slug,reasons=[reason],pinned_asins=[p['asin'] for p in products])
        raise GrowthRuntimeError('planning_restart_required for '+slug+': ambiguous product images')
    except Exception:
        raise


def evaluate_candidate(payload: dict, evidence: dict, *, acceptance: dict | None = None, require_semantic_acceptance: bool = True, image_audit: dict | None = None, use_saved_image_audit: bool = False) -> tuple[str, list[str], dict]:
    validate_payload(payload); match_refs(payload, evidence)
    rendered = render_article(payload, evidence)
    findings = [repr(finding) for finding in run_review_gate(payload, evidence)]
    if not use_saved_image_audit and os.environ.get('SELLEMY_REQUIRE_PRODUCT_IMAGE_AUDIT') == '1':
        from product_image_audit import audit_remote_product_images
        image_audit = audit_remote_product_images(evidence['products'])
    return rendered, findings, run_qa(
        rendered, payload, evidence, acceptance=acceptance,
        require_semantic_acceptance=require_semantic_acceptance,
        image_audit=image_audit,
    )


def _gate_feedback(findings: list[str], qa: dict) -> dict:
    from qa import QA_REQUIRED_FLAGS
    failed = {key: qa[key] for key in (*QA_REQUIRED_FLAGS, 'product_image_audit_pass')
              if qa.get(key) is False}
    measurements = {key: qa.get(key) for key in ('lead_len', 'summary_len', 'how_to_choose_len', 'main_len', 'description_lens', 'h3_lens')}
    result = {'review_findings': findings, 'qa_failures': failed, 'measurements': measurements}
    return result


def _write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def _expected_publish_paths(slug: str, category: str) -> set[str]:
    return {
        f'article/{category}/{slug}.html', f'img/{slug}/{slug}.webp',
        f'data/acceptance/{slug}.json', f'data/evidence/{slug}.json', f'data/payloads/{slug}.json',
        f'data/eyecatch-receipts/{slug}.json',
        'data/sellemy.db', 'json/articles.json',
        'json/products.json', 'index.html', 'articles.html', 'products.html', 'sitemap.xml',
    }


def _expected_update_paths(slug: str, category: str) -> set[str]:
    # Static catalog pages may be re-generated for an existing article.
    return _expected_publish_paths(slug, category) | {'articles.html', 'products.html'}


def _parse_porcelain_paths(output: str) -> set[str]:
    return {line[3:] for line in output.splitlines() if line}


def _publish(slug: str, category: str, *, update: bool = False) -> str:
    payload = json.loads((ROOT / 'data' / 'payloads' / f'{slug}.json').read_text())
    evidence = json.loads((ROOT / 'data' / 'evidence' / f'{slug}.json').read_text())
    from unified_article_review import publication_review
    approved = publication_review(slug, payload=payload, evidence=evidence)
    expected = _expected_update_paths(slug, category) if update else _expected_publish_paths(slug, category)
    changed = _parse_porcelain_paths(subprocess.check_output(['git', 'status', '--porcelain', '--untracked-files=all'], cwd=ROOT, text=True))
    article_file = f'article/{category}/{slug}.html'
    valid = (bool(changed) and changed.issubset(expected) and article_file in changed) if update else changed == expected
    if not valid:
        raise GrowthRuntimeError(f'publication unit mismatch; expected subset {sorted(expected)} with article update={update}, observed {sorted(changed)}')
    subprocess.run(['git', 'add', '--', *sorted(changed)], cwd=ROOT, check=True)
    subprocess.run(['git', 'diff', '--cached', '--check'], cwd=ROOT, check=True)
    subprocess.run(['git', 'commit', '-m', f'Publish Writer-generated growth article: {slug}'], cwd=ROOT, check=True)
    head = _git('rev-parse', 'HEAD')
    from article_release import ArticleReleaseError, release
    try:
        if approved.get('reviewer_role') == 'coo':
            publication_review(slug, payload=payload, evidence=evidence)
            deployed_commit = release(ROOT, slug, head, reviewer_role='coo', review_id=load_job(slug)['review_id'], state_dir=job_dir(slug)/'release-intents')
        else:
            deployed_commit = release(ROOT, slug, head, review_id=load_job(slug)['review_id'], state_dir=job_dir(slug)/'release-intents')
    except ArticleReleaseError as exc:
        raise PublishRaceError(str(exc), candidate_commit=head) from exc
    origin_head = _git('rev-parse', 'origin/main')
    if _git('rev-parse', 'HEAD') != origin_head or _git('status', '--porcelain'):
        raise GrowthRuntimeError('post-push verification failed: HEAD/origin/main/clean mismatch')
    if deployed_commit != origin_head:
        # A merge may have succeeded before a transport interruption or another
        # release. Do not publish this approved version a second time; verify
        # that this exact article artifact is still on current main.
        ancestor = subprocess.run(['git','merge-base','--is-ancestor',deployed_commit,origin_head],
                                  cwd=ROOT,check=False).returncode == 0
        if not ancestor or _git('rev-parse', f'{deployed_commit}:{article_file}') != _git('rev-parse', f'{origin_head}:{article_file}'):
            raise GrowthRuntimeError('merged article version changed before read-back')
    try:
        if update or deployed_commit != origin_head:
            import hashlib
            article_path = ROOT / article_file
            verify_production_deploy(
                slug, category, origin_head,
                expected_html_sha256=hashlib.sha256(article_path.read_bytes()).hexdigest())
        else:
            verify_production_deploy(slug, category, deployed_commit)
    except ProductionDeployError as exc:
        raise GrowthRuntimeError(f'production deploy/read-back failed: {exc}') from exc
    return deployed_commit


def _unfinished_jobs() -> list[dict]:
    return [row for row in all_jobs() if row.get('status') not in {'PUBLISHED', 'DISCARDED', 'FAILED', 'RETIRED'}]


def _runtime_failure(exc: Exception) -> bool:
    from growth_recovery import provider_unavailable
    if provider_unavailable(exc):
        return True
    text = f'{type(exc).__name__}: {exc}'.lower()
    runtime_markers = (
        'unavailable', 'timeout', 'timed out', 'active writer', 'binding', 'working tree',
        'publish sync', 'push origin', 'deploy/read-back', 'remote writer', 'runtime', 'connection',
        'selected model is at capacity', 'websocket closed', 'stream disconnected', 'reconnecting...',
        'rollout has no completed built-in image_gen execution evidence',
    )
    return isinstance(exc, (TypeError, AttributeError, ImportError, NameError, PublishGateError, ProductionDeployError)) or any(x in text for x in runtime_markers)


def _cleanup_expected_dirty(slug: str, category: str, base_head: str) -> None:
    if _git('rev-parse', 'HEAD') != base_head:
        return
    output = subprocess.check_output(
        ['git', 'status', '--porcelain', '--untracked-files=all'], cwd=ROOT, text=True
    )
    changed = _parse_porcelain_paths(output)
    expected = _expected_update_paths(slug, category)
    if not changed or not changed.issubset(expected):
        return
    tracked = set(subprocess.check_output(['git', 'ls-files'], cwd=ROOT, text=True).splitlines())
    restore = sorted(changed & tracked)
    if restore:
        subprocess.run(['git', 'checkout', '--', *restore], cwd=ROOT, check=True)
    for relative in sorted(changed - tracked):
        path = ROOT / relative
        if path.is_dir():
            import shutil
            shutil.rmtree(path)
        elif path.exists():
            path.unlink()


def _existing_publish_commit(slug: str, category: str) -> str | None:
    """Return an already-live historical publish without requiring the slug to remain on current TOP."""
    subprocess.run(['git', 'fetch', 'origin', 'main', '--quiet'], cwd=ROOT, check=False)
    completed = subprocess.run(
        ['git', 'log', '--all', '-n', '1', '--format=%H', '--extended-regexp',
         '--grep', rf'^Publish Writer-generated growth article: {re.escape(slug)}( \(#[0-9]+\))?$'],
        cwd=ROOT, text=True, capture_output=True, check=False,
    )
    commit = completed.stdout.strip()
    if not commit:
        return None
    origin = _git('rev-parse', 'origin/main')
    on_remote = subprocess.run(
        ['git', 'merge-base', '--is-ancestor', commit, origin], cwd=ROOT,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
    ).returncode == 0
    if on_remote:
        try:
            rows = json.loads((ROOT / 'json' / 'articles.json').read_text(encoding='utf-8'))
            article = next((row for row in rows if row.get('slug') == slug and row.get('status') == 'published'), None)
            if not article:
                return None
            article_url = f'{BASE}/article/{category}/{slug}.html'
            image_url = str(article.get('img') or f'{BASE}/img/{slug}/{slug}.png')
            for url in (article_url, image_url):
                response = requests.get(url, timeout=12, allow_redirects=True, headers={'User-Agent':'Mozilla/5.0'})
                if response.status_code != 200:
                    return None
            return commit
        except (OSError, json.JSONDecodeError, requests.RequestException):
            return None
    head = _git('rev-parse', 'HEAD')
    if head == commit:
        # Never validate uncommitted replacement inputs then push an older commit.
        if _git('status', '--porcelain', '--untracked-files=all'):
            raise GrowthRuntimeError('reconciliation push requires a clean accepted commit')
        require_publishing_enabled(ROOT)
        payload = json.loads((ROOT / 'data' / 'payloads' / f'{slug}.json').read_text())
        evidence = json.loads((ROOT / 'data' / 'evidence' / f'{slug}.json').read_text())
        from unified_article_review import publication_review
        approved = publication_review(slug, payload=payload, evidence=evidence)
        from article_release import ArticleReleaseError, release
        try:
            if approved.get('reviewer_role') == 'coo':
                deployed_commit = release(ROOT, slug, commit, reviewer_role='coo', review_id=load_job(slug)['review_id'], state_dir=job_dir(slug)/'release-intents')
            else:
                deployed_commit = release(ROOT, slug, commit, review_id=load_job(slug)['review_id'], state_dir=job_dir(slug)/'release-intents')
            verify_production_deploy(slug, category, deployed_commit)
            return deployed_commit
        except (ArticleReleaseError, ProductionDeployError):
            try:
                recover_unpublished_commit_after_remote_race(ROOT, commit)
            except PublishGateError:
                pass
    return None


def _reconcile_already_published_jobs() -> list[str]:
    reconciled = []
    for row in _unfinished_jobs():
        # Only publishing that already passed CEO approval may be reconciled.
        # A previously live slug is not proof that a newly rewritten version
        # was approved; do not clear CHAT_REVIEW_PENDING or QA_FAILED.
        if row.get('current_stage') != 'PUBLISH_PENDING':
            continue
        # A published baseline is not proof that its updated content is live.
        if row.get('published_commit'):
            continue
        slug = row['slug']; category = row['category']
        payload = read_artifact(slug, 'payload.json', {}) or {}
        evidence = read_artifact(slug, 'evidence.json', {}) or {}
        from unified_article_review import publication_review
        try:
            publication_review(slug, payload=payload, evidence=evidence)
        except ValueError:
            continue
        commit = _existing_publish_commit(slug, category)
        if commit:
            mark_published(slug, commit)
            reconciled.append(slug)
    return reconciled


def _backfill_missing_amazon_sources(pool: list[dict], attempted: set[str], *, limit: int = 8) -> tuple[list[dict], set[str]]:
    """Recover verifiable item facts for historical discovery-only candidates.

    An ASIN with no source is not a researched product. Record bounded attempts
    separately from research completion so old pools remain eligible for recovery.
    """
    from concurrent.futures import ThreadPoolExecutor
    pending = [p for p in pool if p.get('asin') not in attempted and not any(
        isinstance(source, dict) and source.get('verified') is True and str(source.get('excerpt') or '').strip()
        for source in p.get('sources') or [])]
    pending = sorted(pending, key=lambda row: (not bool(row.get('brand')), -float(row.get('discovery_score') or 0)))[:limit]
    if not pending:
        return pool, attempted
    def fetch(p):
        try:
            return fetch_amazon_item_source(p['asin'], p.get('amazon_title', ''))
        except Exception:
            return None
    with ThreadPoolExecutor(max_workers=2) as executor:
        recovered = list(executor.map(fetch, pending))
    new_sources = {item['asin']: source for item, source in zip(pending, recovered)
                   if isinstance(source, dict) and source.get('verified') is True
                   and str(source.get('excerpt') or '').strip()}
    rows = [{**item, 'sources': [*(item.get('sources') or []), new_sources[item['asin']]]}
            if item.get('asin') in new_sources else item for item in pool]
    return rows, attempted | {item['asin'] for item in pending}


def _obsolete_identity_review(artifact: dict) -> bool:
    """An old quote-only veto is not a rejection of the selected products."""
    issues=artifact.get('issues') or []
    checks=(artifact.get('review') or {}).get('products') or []
    return bool(issues and checks and all(item.get('topic_fit') is True for item in checks)
        and any(issue.endswith(': identity has no source anchor') for issue in issues)
        and all(issue in ('independent review did not accept',
                          'independent semantic criteria not satisfied') or
                issue.endswith(': identity has no source anchor') for issue in issues))


def commit_fresh_product_selection(slug, *, topic=None, evidence=None, selection=None, probes=None, pool=None):
    """Finalize one accepted fresh selection; interrupted writes are replayable."""
    from growth_recovery import recover_quality_transition, product_search_progress
    recovered=recover_quality_transition()
    progress=product_search_progress(slug)
    if not isinstance(progress,dict):
        raise GrowthRuntimeError('invalid Product search progress')
    if topic is None and recovered and recovered.get('slug')==slug and progress.get('complete') and not progress.get('commit_pending'):
        return True
    if topic is not None:
        pending={'topic':topic,'evidence':evidence,'selection':selection,'probes':probes or [],'pool':pool or []}
        progress={**progress,'fresh_in_progress':True,'complete':False,'commit_pending':pending}
        write_artifact(slug,'product-search-progress.json',progress)
    else:
        pending=progress.get('commit_pending')
    if 'commit_pending' not in progress:
        return False
    if not isinstance(pending,dict) or not {'topic','evidence','selection','probes','pool'}<=set(pending):
        raise GrowthRuntimeError('invalid fresh selection commit checkpoint')
    state=load_job(slug)
    if state.get('source')!='runtime' or state.get('status')!='ACTIVE' or state.get('current_stage') not in {'WRITER_PENDING','QA_FAILED'}:
        raise GrowthRuntimeError('fresh selection commit has an incompatible job state')
    if pending['topic']['slug']!=slug or pending['evidence']['slug']!=slug or product_issues(pending['evidence']):
        raise GrowthRuntimeError('fresh selection commit evidence failed validation')
    # Incomplete commit is routed to Product before Writer. Replaying these writes
    # is safe while no draft has been made; do not clear later work.
    if read_artifact(slug,'payload.json',{}):
        raise GrowthRuntimeError('fresh selection commit cannot overwrite an existing draft')
    replace_product_evidence(slug,pending['evidence'],pending['selection'],completion_artifacts={
        'topic.json':pending['topic'],'viability-probes.json':pending['probes'],
        'product-search-progress.json':{'candidates':pending['pool'],
            'excluded_asins':progress.get('excluded_asins') or [],'complete':True}})
    return True


def _reselect_candidate_first(slug, topic, progress, *, cache_only):
    from product_candidate_registry import is_ng
    from candidate_first import GroupingBlocked
    from discovery_adapters import AmazonSearchUnavailable
    from growth_recovery import defer_provider, provider_unavailable
    if 'commit_pending' in progress:
        commit_fresh_product_selection(slug)
        return
    prior=progress.get('candidates') or []
    excluded=set(progress.get('excluded_asins') or [])|{p['asin'] for p in prior if is_ng(p['asin'])}
    old=read_artifact(slug,'evidence.json',{}) or {}
    blocker=read_artifact(slug,'product-qa-remediation.json',{}) or {}
    excluded.update(blocker.get('needs_remediation_asins') or [])
    first_product_pass=not progress.get('complete') and progress.get('reuse_previous_products') is False
    if not first_product_pass and not (excluded & {p['asin'] for p in old.get('products',[])}):
        message='candidate-first replacement requires an exact rejected product or changed evidence'
        request_product_reselection(slug,[message])
        raise GrowthRuntimeError(message)
    try:
        from fresh_review_count import POLICY
        state = load_job(slug)
        fresh_policy = (state.get('source') == 'runtime' and not state.get('published_commit')
                        and topic.get('review_count_policy') == POLICY)
        exact_repair=(state.get('source')=='runtime' and blocker.get('exact_review_return') is True)
        extra={}
        if exact_repair:
            # Existing accepted product records take precedence over stale discovery snapshots.
            retained=[p for p in old.get('products',[]) if p['asin'] not in excluded]
            seen={p['asin'] for p in retained}
            prior=retained+[p for p in prior if p['asin'] not in seen]
            extra['replacement']=old
            topic={**topic,'_product_reselection_feedback':list(blocker.get('issues') or [])}
        final, six, probes = _select_candidate_first_topic(topic,{},cache_only=cache_only,prior=prior,excluded=excluded,
                                                       fresh_review_policy=fresh_policy,**extra)
        pool=final.pop('_verified_candidate_pool')
        selection=final.pop('_accepted_selection_metadata')
        final.pop('_accepted_selection_asins',None)
        evidence=build_evidence(final,six,selection)
        final.pop('_product_acceptance',None)
        final.pop('_legacy_product_recovery_queries',None)
        final.pop('_product_reselection_feedback',None)
        if progress.get('fresh_in_progress'):
            from growth_recovery import STATE_ROOT,_append_jsonl,utcnow
            commit_fresh_product_selection(slug,topic=final,evidence=evidence,selection=selection,probes=probes,pool=pool)
            _append_jsonl(STATE_ROOT/'fresh-topic-attempts.jsonl',{'at':utcnow().isoformat(),'slug':slug,'status':'PRODUCT_QA_ACCEPTED','resumed':True,'viability_probes':probes})
        else:
            replace_product_evidence(slug,evidence,selection,preserve_draft=exact_repair,completion_artifacts={
                'topic.json':final,'product-search-progress.json':
                {'candidates':pool,'excluded_asins':sorted(excluded),'complete':True}})
    except GroupingBlocked as exc:
        # Exact replacement uses a non-fresh pool; the fresh-only hold in
        # _select_candidate_first_topic does not cover it. Preserve the original
        # evidence and exclusion, and stop repeating a no-arrangement outcome.
        state=load_job(slug)
        if (state.get('source')=='runtime' and state.get('status')=='ACTIVE'
                and state.get('current_stage')=='WRITER_PENDING'
                and not state.get('review_id') and not state.get('published_commit')
                and exact_repair and not cache_only):
            from growth_recovery import hold_fresh_grouping
            from comparison_acceptance import digest
            probe=(getattr(exc,'viability_probes',None) or [{}])[0]
            detail=probe.get('grouping_block') or {'reason':str(exc),
                'candidate_count':probe.get('candidate_count'),
                'shortage':exc.shortage,'excluded_asins':sorted(exc.rejected_asins)}
            hold_fresh_grouping(slug,detail,probe.get('grouping_pool_sha256') or digest({'prior':prior,'excluded':sorted(excluded)}))
        raise
    except ProductSelectionError as exc:
        if progress.get('fresh_in_progress'):
            from growth_recovery import discard
            discard(slug,'fresh topic selection rejected: '+str(exc))
        else:
            request_product_reselection(slug,[str(exc)])
        raise GrowthRuntimeError(f'candidate-first replacement unavailable for {slug}: {exc}') from exc
    except Exception as exc:
        if load_job(slug).get('source')!='runtime' and (provider_unavailable(exc) or _runtime_failure(exc) or isinstance(exc,(AmazonSearchUnavailable,PlanningError,ResponsesError,OSError))):
            checkpoint=read_artifact(slug,'product-search-progress.json',{}) or {}
            role='planning' if isinstance(exc,PlanningError) or checkpoint.get('resume_stage')=='planner' else 'product'
            defer_provider(slug,role=role,reason=str(exc))
        raise


@ordinary_role_boundary('product')
def _verify_writer_product_return(slug: str, request: dict) -> bool:
    from comparison_acceptance import (digest, evidence_content, machine_pair_screen, source_text)
    from growth_recovery import record_review_product_rejection, provider_unavailable, defer_provider
    evidence=read_artifact(slug,'evidence.json',{}) or {}
    by_ref={p['ref']:p for p in evidence.get('products',[])}
    refs=set(request.get('writer_refs',[]))
    integrity = request.get('integrity_recheck') is True
    if integrity and not refs:
        refs = set(by_ref)
    if integrity and load_job(slug).get('source')=='runtime':
        from comparison_acceptance import evidence_issues
        import re
        problems=evidence_issues(evidence)
        # Repair only exact, attributable source-record faults, never fabricate missing facts.
        repair_refs={m.group(1) for issue in problems
                     if (m:=re.match(r'(p[1-6]): (?:malformed source evidence|verified source lacks https URL|no attributable product facts)',issue))}
        if repair_refs:
            repaired=[]
            for p in evidence.get('products',[]):
                if p['ref'] not in repair_refs:
                    repaired.append(p);continue
                source=fetch_amazon_item_source(p['asin'],p['amazon_title'])
                if not source or source.get('verified') is not True or not str(source.get('excerpt') or '').strip():
                    defer_provider(slug,role='product',reason='exact source unavailable for '+p['asin'])
                    raise GrowthRuntimeError('Product source repair unavailable for '+slug)
                retained=[x for x in p.get('sources',[]) if isinstance(x,dict) and
                          (x.get('verified') is not True or str(x.get('url') or '').startswith('https://'))]
                repaired.append({**p,'sources':retained+[source]})
            evidence={**evidence,'products':repaired}
            by_ref={p['ref']:p for p in repaired}
            write_artifact(slug,'evidence.json',evidence)
            request={**request,'writer_evidence_sha256':digest(evidence_content(evidence))}
            write_artifact(slug,'product-qa-remediation.json',request)
    rejected=set()
    receipt = None
    if request.get('writer_evidence_sha256')==digest(evidence_content(evidence)) and refs<=set(by_ref):
        pairs=machine_pair_screen(evidence)
        for pair in pairs:
            a,b=sorted((pair['left_ref'],pair['right_ref']))
            if pair['status']=='DUPLICATE' and ({a,b} & refs):
                rejected.add(b if b in refs else a)
        if not rejected:
            if request.get('writer_review_pending') is not True:
                return False
            try:
                receipt=(independent_review(evidence, editorial_context={
                    "product_verification_request":{"refs":sorted(refs),"observations":request.get("issues") or []}})
                    if load_job(slug).get("source")=="runtime" else independent_review(evidence))
            except ResponsesError as exc:
                if provider_unavailable(exc):
                    defer_provider(slug,role='product',reason=str(exc))
                else:
                    mark_failure(slug,stage='product',failure_class='runtime_infrastructure',
                                 failure_code='WRITER_PRODUCT_CHECK_UNAVAILABLE',reason=str(exc),role='product')
                raise
            review=receipt.get('review') or {}
            for row in review.get('products') or []:
                ref=row.get('ref')
                if ref not in refs:
                    continue
                if (row.get('topic_fit') is False
                        and str(row.get('reason') or '').strip()):
                    rejected.add(ref)
            for pair in review.get('duplicate_pair_checks') or []:
                a,b=sorted((str(pair.get('left_ref') or ''),str(pair.get('right_ref') or '')))
                if not (a in by_ref and b in by_ref and a!=b and ({a,b} & refs) and pair.get('is_duplicate') is True):
                    continue
                for check in pair.get('items') or []:
                    l,r=str(pair.get('left_ref')),str(pair.get('right_ref'))
                    lq,rq=check.get('left_quote'),check.get('right_quote')
                    if (check.get('status')=='FAIL' and check.get('item') in
                            {'same_product_body','color_design_only','sales_packaging_only'}
                            and lq and rq and lq in source_text(by_ref[l]) and rq in source_text(by_ref[r])
                            and str(check.get('reason') or '').strip()):
                        rejected.add(b if b in refs else a)
                        break
    if rejected:
        reason='Product QA independently confirmed Writer-reported product defect: '+', '.join(sorted(rejected))
        if load_job(slug).get('source')=='runtime':
            state=record_review_product_rejection(slug,evidence,sorted(rejected),reason,quality_failure='PRODUCT_QA_REJECTED')
            if state.get('status')=='FAILED':
                raise GrowthRuntimeError('product quality limit reached for '+slug)
        else:
            record_review_product_rejection(slug,evidence,sorted(rejected),reason)
        return True
    write_artifact(slug,'product-qa-remediation.json',{**request,'writer_review_pending':False})
    if load_job(slug).get('source') == 'runtime':
        if integrity and receipt:
            candidate = {**evidence, 'product_acceptance': receipt}
            if not product_issues(candidate):
                write_artifact(slug,'evidence.json',candidate)
                write_artifact(slug,'product-blocker.json',{})
                set_stage(slug,'WRITER_PENDING',event='PRODUCT_INTEGRITY_REVALIDATED')
                return False
        from growth_recovery import hold_product_review_conflict
        hold_product_review_conflict(slug, reasons=request.get('issues') or ['Product QA could not resolve reported defect'],
                                     pinned_asins=list(p['asin'] for p in by_ref.values()))
        raise GrowthRuntimeError(f'planning_restart_required for {slug}: unresolved Product QA conflict')
    # Existing legacy repair path is unchanged.
    write_artifact(slug,'product-blocker.json',{})
    set_stage(slug,'QA_FAILED',event='WRITER_PRODUCT_CHECK_NOT_CONFIRMED')
    return False


@ordinary_role_boundary('product')
def _reselect_products(slug: str, *, cache_only: bool) -> None:
    """Keep a durable candidate pool; only return after six products pass QA.

    A failed independent review discards the rejected six-item combination,
    not the whole discovery history. Search expands on later invocations.
    """
    request=read_artifact(slug,'product-qa-remediation.json',{}) or {}
    blocker=read_artifact(slug,'product-blocker.json',{}) or {}
    if not request.get('exact_review_return') and any(str(r).startswith('safety:') for r in blocker.get('reasons',[])) and load_job(slug).get('source')=='runtime':
        from safety_recall import unsafe_products
        from growth_recovery import record_review_product_rejection,defer_provider,hold_product_review_conflict
        evidence=read_artifact(slug,'evidence.json',{}) or {}
        flags,_=unsafe_products(evidence.get('products',[]),live=False)
        rejected={f['asin'] for f in flags if f.get('status') in ('RECALL','POTENTIAL_RECALL')}
        refs=[p['ref'] for p in evidence.get('products',[]) if p['asin'] in rejected]
        if refs:
            record_review_product_rejection(slug,evidence,refs,'confirmed safety recall from existing blocker')
            request=read_artifact(slug,'product-qa-remediation.json',{}) or {}
        elif any(f.get('status')=='NOT_CHECKED' for f in flags):
            defer_provider(slug,role='product',reason='recall register unavailable')
            raise GrowthRuntimeError('Product safety verification unavailable')
        else:
            hold_product_review_conflict(slug,reasons=blocker['reasons'],pinned_asins=[p['asin'] for p in evidence.get('products',[])])
            raise GrowthRuntimeError('planning_restart_required for '+slug+': safety blocker requires Owner resolution')
    if request.get('writer_review_pending') is True and not _verify_writer_product_return(slug,request):
        return
    topic = dict(read_artifact(slug, 'topic.json'))
    topic.pop('_product_acceptance', None)
    progress = read_artifact(slug, 'product-search-progress.json', {}) or {}
    if topic.get('candidate_first') is True:
        return _reselect_candidate_first(slug,topic,progress,cache_only=cache_only)
    from product_candidate_registry import is_ng, set_ng
    pool = [p for p in (progress.get('candidates') or []) if not is_ng(p.get('asin'))]
    excluded = set(progress.get('excluded_asins') or [])
    tried = list(progress.get('queries') or [])
    reviewed_sets = set(progress.get('reviewed_sets') or [])
    researched_asins = set(progress.get('researched_asins') or [])
    source_backfill_attempted = set(progress.get('source_backfill_attempted') or [])
    previous = read_artifact(slug, 'evidence.json', {})
    if progress.get('reuse_previous_products', True):
        pool.extend(p for p in previous.get('products', [])
                    if all(p.get(k) for k in ('asin', 'amazon_title', 'image_url')))
        # The last independent review is a durable product-candidate snapshot.
        # Restore it when an earlier failed search damaged the saved pool;
        # do not restore genuinely NG or unrelated-axis products.
        reviews = sorted(job_dir(slug).glob('product-review-*.json'),
                         key=lambda path:path.stat().st_mtime,reverse=True)
        if reviews:
            previous_review=read_artifact(slug,reviews[0].name,{}) or {}
            valid_axes={a['id'] for a in topic['comparison_axes']}
            pool.extend(p for p in (previous_review.get('evidence') or {}).get('products',[])
                if all(p.get(k) for k in ('asin','amazon_title','image_url'))
                and p.get('discovery_axis_id') in valid_axes)
    pool, _ = dedupe_content_products([p for p in pool if not is_ng(p.get('asin'))])

    def save_progress():
        write_artifact(slug, 'product-search-progress.json', {
            'candidates': pool, 'excluded_asins': sorted(excluded),
            'queries': tried, 'reviewed_sets': sorted(reviewed_sets),
            'researched_asins': sorted(researched_asins),
            'source_backfill_attempted': sorted(source_backfill_attempted),
            'complete': False,
            'reuse_previous_products': progress.get('reuse_previous_products', True),
        })

    try:
        # Process the already found candidates in sequential non-overlapping
        # batches. Never research the same ASIN twice on evidence-quality failure.
        # A transient network failure is handled by the infrastructure retry path.
        available = [p for p in pool if p.get('asin') not in excluded]
        pending = [p for p in available if p.get('asin') not in researched_asins]
        if cache_only:
            discover_products(topic, cache_only=True)
        if not pending and not pool:
            found, trace = collect_unique_products(topic, cache_only=cache_only)
            pool, _ = dedupe_content_products(found)
            tried.extend(trace['attempts'])
            save_progress()
            available = [p for p in pool if p.get('asin') not in excluded]
            pending = [p for p in available if p.get('asin') not in researched_asins]
        batch = pending[:30]
        if batch:
            # Existing listings identify products; do not crawl every manufacturer
            # before Product QA when no safety/performance claim is being made.
            enriched = batch
            # Keep all source receipts and move the cursor only after the entire batch.
            by_asin = {p['asin']: p for p in enriched}
            pool = [by_asin.get(p['asin'], p) for p in pool]
            researched_asins.update(p['asin'] for p in batch)
            save_progress()
        # Missing optional source excerpts do not block a selectable listing.
        # Writer/Claim QA limit material claims to their actual evidence.
        # Existing searches may have stopped at ten unverified listings.
        # Replenish the evidenced pool before declaring the topic exhausted.
        evidenced = [p for p in pool if all(str(p.get(k) or '').strip()
                     for k in ('asin','amazon_title','image_url'))]
        if any(sum(p.get('discovery_axis_id') == axis['id'] for p in evidenced) < 2
               for axis in topic['comparison_axes']):
            replenished, search_trace = collect_unique_products(
                topic, cache_only=cache_only, existing=evidenced,
                rejected_asins=excluded)
            # Never discard the old researched pool when a later search only
            # returns a sparse partial result or experiences an outage.
            pool, _ = dedupe_content_products([*pool, *replenished])
            tried.extend(search_trace['attempts'])
            if not search_trace['complete']:
                old_ids = {x.get('to') for x in tried if x.get('event') in ('axis_replaced', 'axis_replacement_attempt') and x.get('to')}
                pool, swaps = _replace_unproductive_axes(topic, pool, cache_only=cache_only,
                                                           prior_ids=old_ids)
                for change in swaps:
                    tried.append({'event':'axis_replaced' if change.get('to') and change.get('found', 0) >= 2
                                  else 'axis_replacement_attempt', **change})
                if any(x.get('event') == 'axis_replaced' for x in tried):
                    write_artifact(slug, 'topic.json', topic)
            researched_asins.update(p['asin'] for p in pool)
            save_progress()
        available = [p for p in pool if p.get('asin') not in excluded
                     and all(str(p.get(k) or '').strip()
                             for k in ('asin','amazon_title','image_url'))]
        feedback = load_feedback()
        # Preserve confirmed product fit without making optional source quotes a gate.
        # Failed products alone are replaced; an unchanged rejected set is never retried.
        import re as _re
        latest = sorted(job_dir(slug).glob('product-review-*.json'),
                        key=lambda path: path.stat().st_mtime, reverse=True)
        pinned, known_bad = [], set()
        old = read_artifact(slug, latest[0].name, {}) or {} if latest else {}
        stale_identity_review = _obsolete_identity_review(old)
        current_axis_by_asin = {item['asin']: item.get('discovery_axis_id') for item in available}
        current_axes = {axis['id'] for axis in topic['comparison_axes']}
        prior_products = (old.get('evidence') or {}).get('products') or []
        if prior_products and any(
            item.get('discovery_axis_id') not in current_axes or
            current_axis_by_asin.get(item.get('asin')) != item.get('discovery_axis_id')
            for item in prior_products
        ):
            # A past reviewed set cannot veto a re-planned topic with new axes.
            reviewed_sets.difference_update({'|'.join(sorted(old.get('asins') or []))})
        if stale_identity_review:
            # Earlier quote-format failures cannot permanently poison candidate
            # combinations after the risk-based Product QA contract changed.
            reviewed_sets.difference_update({ '|'.join(sorted(old.get('asins') or [])) })
        if latest and not stale_identity_review:
            old_evidence = (old.get('evidence') or {}).get('products') or []
            old_checks = ((old.get('review') or {}).get('products') or [])
            by_ref_old = {item['ref']: item for item in old_evidence}
            current_axes = {axis['id'] for axis in topic['comparison_axes']}
            current_candidates = {item['asin']: item for item in available}
            for check in old_checks:
                product = by_ref_old.get(check.get('ref'))
                if not product: continue
                asin = product.get('asin')
                # Never pin a product from a replaced axis, or one absent from
                # the current eligible pool. Those reviews concern a superseded
                # selection, not the current three-axis article.
                current_product = current_candidates.get(asin)
                if (not current_product or
                    product.get('discovery_axis_id') not in current_axes or
                    current_product.get('discovery_axis_id') != product.get('discovery_axis_id')):
                    continue
                if check.get('topic_fit') is True:
                    pinned.append(asin)
                elif check.get('topic_fit') is False:
                    known_bad.add(asin)
                    set_ng(asin, 'independent product review: incompatible with topic', source=slug)
                # A reviewer citation/key defect is not grounds for blacklisting.
        pin_set = set(pinned)
        if len(pin_set) == 6 and latest:
            previous_review = read_artifact(slug, latest[0].name, {}) or {}
            if previous_review.get('issues'):
                from growth_recovery import hold_product_review_conflict
                hold_product_review_conflict(slug, reasons=previous_review['issues'],
                    pinned_asins=sorted(pin_set))
                raise GrowthRuntimeError(f'planning_restart_required for {slug}: incompatible product review')
        # A changed topic invalidates only reviewed combinations whose old
        # product-axis mapping no longer matches the active candidate pool.
        if reviewed_sets:
            for review_file in job_dir(slug).glob('product-review-*.json'):
                archived = read_artifact(slug, review_file.name, {}) or {}
                old_asins = archived.get('asins') or []
                signature = '|'.join(sorted(old_asins))
                if signature not in reviewed_sets:
                    continue
                old_rows = (archived.get('evidence') or {}).get('products') or []
                obsolete_quote_failure = _obsolete_identity_review(archived)
                changed_axes = bool(old_rows) and any(
                    item.get('discovery_axis_id') not in current_axes or
                    current_axis_by_asin.get(item.get('asin')) != item.get('discovery_axis_id')
                    for item in old_rows)
                if obsolete_quote_failure or changed_axes:
                    # Legacy machine-citation failure is not a quality veto;
                    # do not exhaust the remaining axis pool by rotating away
                    # legitimate candidates in a past unusable combination.
                    reviewed_sets.discard(signature)
        if latest and not stale_identity_review and not (read_artifact(slug, 'product-qa-remediation.json', {}) or {}).get('signature'):
            write_artifact(slug, 'product-qa-remediation.json', {
                'retained_asins': pinned, 'needs_remediation_asins': sorted(known_bad),
                'issues': old.get('issues') or [],
                'signature': '|'.join(sorted(old.get('asins') or [])),
            })
        # Choose the previous accepted products first. Only replace the failed slots.
        if known_bad:
            # A genuinely rejected product is never allowed back into a new
            # six-item selection, even when other products passed Product QA.
            available = [p for p in available if p['asin'] not in known_bad]
        if pin_set:
            available_by_asin = {p['asin']: p for p in available}
            pinned_rows = [available_by_asin[a] for a in pinned if a in available_by_asin]
            replacement_candidates = [p for p in available if p['asin'] not in pin_set
                                      and p['asin'] not in known_bad]
            selected_pool = pinned_rows + replacement_candidates
            # No falling back to the already rejected products when replacements
            # are insufficient; stay in source research instead.
            available = selected_pool
        # Product-role state may contain 30 valid items while a previous review
        # poisoned only one six-item combination. Do not report exhaustion
        # solely because that previous combination was refused on formatting.
        while len(available) >= 6:
            if pin_set:
                by_asin = {p['asin']: p for p in available}
                retained = [by_asin[a] for a in pinned if a in by_asin]
                if len(retained) != len(pin_set):
                    break
                selected, selection = select_six(available, topic, feedback, pinned=retained)
                selection['targeted_replacement'] = True
            else:
                selected, selection = select_six(available, topic, feedback)
            six_asins = tuple(sorted(p['asin'] for p in selected))
            signature = '|'.join(six_asins)
            if signature in reviewed_sets:
                # A large durable pool can keep ranking the same rejected six forever.
                # Exclude one non-pinned member of this already-reviewed combination
                # for this selection pass, then select another distinct combination.
                removable = next((asin for asin in six_asins if asin not in pin_set), None)
                if removable is None:
                    break
                available = [p for p in available if p['asin'] != removable]
                continue
            from safety_recall import unsafe_products
            unsafe, _safety_checks = unsafe_products(selected)
            if unsafe:
                if any(flag['status']=='NOT_CHECKED' for flag in unsafe):
                    from safety_government_feed import GovernmentFeedUnavailable
                    raise GovernmentFeedUnavailable('official recall register has not completed refresh')
                blocked_asins={flag['asin'] for flag in unsafe}
                for flag in unsafe:
                    if flag['status'] == 'RECALL':
                        set_ng(flag['asin'],'verified manufacturer recall notice',source=slug)
                excluded.update(blocked_asins)
                pinned=[asin for asin in pinned if asin not in blocked_asins]
                pin_set=set(pinned)
                available=[p for p in available if p['asin'] not in blocked_asins]
                save_progress()
                continue
            evidence = build_evidence(topic, selected, selection)
            evidence['product_acceptance'] = independent_review(evidence)
            issues = product_issues(evidence)
            write_artifact(slug, 'product-review-' + signature.replace('|', '-') + '.json', {
                'asins': list(six_asins), 'evidence': evidence, 'issues': issues,
                'review': (evidence.get('product_acceptance') or {}).get('review'),
            })
            reviewed_sets.add(signature)
            if not issues:
                replace_product_evidence(slug, evidence, selection)
                write_artifact(slug, 'product-search-progress.json', {
                    'candidates': pool, 'excluded_asins': sorted(excluded),
                    'queries': tried, 'reviewed_sets': sorted(reviewed_sets),
                    'researched_asins': sorted(researched_asins),
                    'source_backfill_attempted': sorted(source_backfill_attempted),
                    'complete': True,
                    'reuse_previous_products': True,
                })
                return
            # Record the actionable QA defects; do not count an unchanged retry
            # as an independent QA failure on the following scheduler tick.
            review = (evidence.get('product_acceptance') or {}).get('review') or {}
            by_ref = {row['ref']: row for row in evidence['products']}
            good = []
            rejected = set()
            for check in review.get('products') or []:
                product = by_ref.get(check.get('ref'))
                if product is None: continue
                if check.get('topic_fit') is True:
                    good.append(product['asin'])
                elif check.get('topic_fit') is False:
                    rejected.add(product['asin'])
            for rejected_asin in rejected:
                set_ng(rejected_asin, 'product QA confirmed topic incompatibility', source=slug)
            write_artifact(slug, 'product-qa-remediation.json', {
                'retained_asins': good, 'needs_remediation_asins': sorted(rejected),
                'issues': issues, 'signature': signature,
            })
            save_progress()
            break
        save_progress()
        request_product_reselection(slug, ['candidate pool exhausted; return to Planning'])
        raise GrowthRuntimeError(f'planning_restart_required for {slug}')
    except ProductSelectionError as exc:
        save_progress()
        # Without a state transition this WRITER_PENDING job is reselected every
        # minute even though the product-selection input has not changed.
        # The existing evidence fingerprint moves unchanged attempts to
        # PRODUCT_HOLD; quality requirements remain intact.
        request_product_reselection(slug, [str(exc)])
        raise GrowthRuntimeError(f'planning_restart_required for {slug}: {exc}') from exc
    except Exception as exc:
        from growth_recovery import provider_unavailable, defer_provider
        if provider_unavailable(exc):
            save_progress()
            defer_provider(slug, role='product', reason=str(exc))
            raise GrowthRuntimeError(f'product provider temporarily unavailable for {slug}: {exc}') from exc
        from discovery_adapters import AmazonSearchUnavailable
        if isinstance(exc, AmazonSearchUnavailable):
            save_progress()
            mark_failure(slug, stage='product', failure_class='runtime_infrastructure',
                         failure_code='AMAZON_SEARCH_UNAVAILABLE', reason=str(exc), role='planning')
            raise GrowthRuntimeError(f'Amazon search temporarily unavailable for {slug}: {exc}') from exc
        raise
    except (ResponsesError, OSError, requests.RequestException) as exc:
        save_progress()
        mark_failure(slug, stage='product', failure_class='runtime_infrastructure',
                     failure_code='PRODUCT_RESELECTION_UNAVAILABLE', reason=str(exc), role='planning')
        raise GrowthRuntimeError(f'product reselection unavailable for {slug}') from exc


def _reconcile_ceo_audit_delivery(result: dict) -> None:
    """Idempotent delivery retry for selected published articles; never blocks production."""
    from operating_profile import normal_profile
    if not normal_profile():
        return
    config=json.loads((ROOT/'config/operating-profile.json').read_text())
    if config.get('postpublish_ceo_enabled') is not True:
        return
    from ceo_audit_bridge import submit_postpublish_audit
    for job in all_jobs():
        slug=job.get('slug')
        if job.get('status')!='PUBLISHED' or job.get('operating_profile')!='normal' or not slug:
            continue
        selected=read_artifact(slug,'postpublish-ceo-selection.json',None)
        if not selected or read_artifact(slug,'postpublish-ceo-delivered.json',None):
            continue
        try:
            receipt=submit_postpublish_audit(
                sample=selected, category=job['category'],
                product_evidence_ref=str(job_dir(slug)/'evidence.json'),
                article_file_path=str(ROOT/'article'/job['category']/(slug+'.html')))
            write_artifact(slug,'postpublish-ceo-delivered.json',receipt)
            result.setdefault('postpublish_ceo_deliveries',[]).append(receipt)
        except Exception as exc:
            result.setdefault('postpublish_ceo_delivery_errors',[]).append({
                'slug':slug,'error_type':type(exc).__name__})


def _post_publish(adaptive: AdaptivePublishController, result: dict, slug: str, commit: str) -> None:
    # CEO audit is a POST-publication observation, never a publish authorization.
    # Preserve a journal receipt in the existing job; actual Portal dispatch requires
    # its separate verified integration and cannot be claimed by this local write.
    try:
        from operating_profile import normal_profile,ROOT as profile_root
        from postpublish_ceo_sampling import pending_review_receipt
        if normal_profile():
            policy=json.loads((profile_root/'config/operating-profile.json').read_text())
            every_n=int(policy.get('ceo_review_every_n_articles',10))
            sampling=pending_review_receipt(jobs=all_jobs(),current_slug=slug,every_n=every_n)
            result['postpublish_ceo_selection']=sampling
            selected=sampling['ready_to_dispatch']
            if selected:
                selected_slug=selected['slug']
                write_artifact(selected_slug,'postpublish-ceo-selection.json',selected)
                _reconcile_ceo_audit_delivery(result)
    except Exception as audit_exc:
        result['postpublish_ceo_selection_error']=f'{type(audit_exc).__name__}: {audit_exc}'
    try:
        post_publish_feedback, controller_after = adaptive.evaluate_and_record(
            slug=slug, commit=commit, growth_run=result,
        )
    except Exception as evaluation_error:
        post_publish_feedback, controller_after = adaptive.record_evaluation_failure(
            slug=slug, commit=commit, growth_run=result, error=evaluation_error,
        )
        result['post_publish_feedback'] = post_publish_feedback
        result['controller_after'] = controller_after
        result['status'] = 'published_feedback_failed'
        raise GrowthRuntimeError(
            f'post-publish evaluation failed and was recorded as red feedback: {evaluation_error}'
        ) from evaluation_error
    result['post_publish_feedback'] = post_publish_feedback
    result['controller_after'] = controller_after
    try:
        result['feedback_task_bridge'] = sync_feedback_to_task_event(
            feedback=post_publish_feedback, controller_state=controller_after, config=adaptive.config,
        )
    except Exception as bridge_error:
        bridge_feedback, bridge_state = adaptive.record_bridge_failure(
            slug=slug, commit=commit, growth_run=result, error=bridge_error,
        )
        result['feedback_task_bridge_error'] = f'{type(bridge_error).__name__}: {bridge_error}'
        result['post_publish_feedback_bridge_failure'] = bridge_feedback
        result['controller_after'] = bridge_state
        result['status'] = 'published_feedback_failed'
        raise GrowthRuntimeError(f'feedback Task/Event bridge failed: {bridge_error}') from bridge_error
    # Purpose discovery owns its separate scheduled runtime and reads the
    # published article projection. Do not run it in the publication lane.
