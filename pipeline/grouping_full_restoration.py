"""Restore the exact current-plan holds incorrectly marked discarded.

The CEO authorized all affected holds, not all old QA states or a blanket
approval. Use the existing single production recovery writer. Every job
preserves its original state and exact evidence hashes for audit.
"""
from datetime import datetime, timezone
from comparison_acceptance import digest, has_verified_excerpt
from fresh_review_count import eligible_prior, eligible_rating, POLICY
from growth_recovery import all_jobs, load_job, read_artifact, write_artifact, _save_state, _iso
from growth_role_business import dedupe_content_products

RESTORE = 'grouping-full-restoration.json'
ADMISSION = 'grouping_full_recovery_v1'
PRIOR_PROGRESS = 'grouping-full-prior-progress.json'
MIGRATION_REASON = 'Superseded by current three-axis Planning specification'


def exact_discard(row, excluded=()):
    slug=row['slug']
    if (slug in excluded or row.get('source')!='runtime' or row.get('status')!='DISCARDED'
            or row.get('current_stage')!='DISCARDED' or row.get('discard_reason')!=MIGRATION_REASON
            or row.get('last_failure_code')!='PLANNER_GROUPING_NOT_READY'
            or row.get('review_id') or row.get('published_commit') or row.get('provider_retry')):
        return None
    topic=read_artifact(slug,'topic.json',{}) or {}
    progress=read_artifact(slug,'product-search-progress.json',{}) or {}
    hold=read_artifact(slug,'product-hold.json',{}) or {}
    restart=read_artifact(slug,'planning-restart-required.json',{}) or {}
    if (topic.get('candidate_first') is not True or topic.get('review_count_policy')!=POLICY
            or progress.get('fresh_in_progress') is not True or progress.get('complete') is not False
            or progress.get('commit_pending') or hold.get('shortage') is not True
            or hold.get('reason')!=row.get('last_failure_reason')
            or not hold.get('pool_sha256') or digest(progress.get('candidates') or [])!=hold['pool_sha256']
            or restart.get('previous_stage')!='PRODUCT_HOLD'
            or (read_artifact(slug,'evidence.json',{}) or {}).get('products')
            or read_artifact(slug,'payload.json',{}) or read_artifact(slug,'ceo-review-decision.json',{})):
        return None
    return {'state':row,'topic':topic,'progress':progress,'hold':hold,'restart':restart}


def restore_all(*,dry_run=False):
    from unified_article_review import coo_returned_slugs
    from semantic_purchase_intent import snapshot
    rows=all_jobs()
    targets=[r for r in rows if r.get('status')=='DISCARDED' and r.get('discard_reason')==MIGRATION_REASON and r.get('last_failure_code')=='PLANNER_GROUPING_NOT_READY']
    if not targets:return {'eligible' if dry_run else 'restored':0,'skipped':[],'slugs':[]}
    excluded=coo_returned_slugs(rows)|{r['slug'] for r in snapshot() if r.get('source')=='catalog'}
    eligible=[]; skipped=[]
    for row in targets:
        try: item=exact_discard(row,excluded)
        except (ValueError,TypeError,KeyError,AttributeError):
            item=None
        if item:eligible.append(item)
        else:skipped.append(row['slug'])
    if dry_run:
        return {'eligible':len(eligible),'skipped':skipped,'slugs':[x['state']['slug'] for x in eligible]}
    restored=[]
    for item in eligible:
        old,topic,progress,hold,restart=(item[k] for k in ('state','topic','progress','hold','restart'))
        slug=old['slug']
        # No stale write: exact original state and evidence must still match.
        if (load_job(slug)!=old or read_artifact(slug,'topic.json',{})!=topic
                or read_artifact(slug,'product-search-progress.json',{})!=progress
                or read_artifact(slug,'product-hold.json',{})!=hold
                or read_artifact(slug,'planning-restart-required.json',{})!=restart):
            skipped.append(slug);continue
        receipt={'schema':'grouping-full-restoration/v1','original_state':old,
                 'progress_sha256':digest(progress),'hold_sha256':digest(hold),
                 'migration_sha256':digest(restart),'restored_at':_iso()}
        prior=read_artifact(slug,RESTORE,{}) or {}
        if prior:
            if any(prior.get(k)!=receipt[k] for k in ('schema','original_state','progress_sha256','hold_sha256','migration_sha256')):
                skipped.append(slug);continue
            receipt=prior
        else:
            write_artifact(slug,RESTORE,receipt)
        state={**old,'status':'ACTIVE','current_stage':'PRODUCT_HOLD',
               'discard_reason':None,'next_retry_at':None}
        _save_state(state,event='ERRONEOUS_GROUPING_DISCARD_RESTORED',
                    detail={'hold_sha256':receipt['hold_sha256'],'previous_state':'DISCARDED'})
        restored.append(slug)
    return {'restored':len(restored),'skipped':skipped,'slugs':restored}


def full_candidate(row,*,allow_not_admitted=False):
    """One controlled current Product evaluation for a restored exact hold."""
    slug=row['slug']
    if ((row.get('status'),row.get('current_stage'))!=('ACTIVE','PRODUCT_HOLD')
            or row.get('source')!='runtime' or row.get('last_failure_code')!='PLANNER_GROUPING_NOT_READY'
            or row.get('review_id') or row.get('published_commit') or row.get('provider_retry')):
        return None
    report=read_artifact(slug,RESTORE,{}) or {}
    if report.get('schema')!='grouping-full-restoration/v1':return None
    topic=read_artifact(slug,'topic.json',{}) or {}
    current=read_artifact(slug,'product-search-progress.json',{}) or {}
    hold=read_artifact(slug,'product-hold.json',{}) or {}
    if (current.get('grouping_snapshot_recovery_v1')
            or digest(hold)!=report.get('hold_sha256') or hold.get('reason')!=row.get('last_failure_reason')
            or (read_artifact(slug,'evidence.json',{}) or {}).get('products')
            or read_artifact(slug,'payload.json',{}) or read_artifact(slug,'ceo-review-decision.json',{})):
        return None
    marker=current.get(ADMISSION) or {}
    if marker:
        if marker.get('old_state')!=row or marker.get('hold_sha256')!=digest(hold):
            return None
        if marker.get('status')=='admitted':
            # Crash after preparing Product inputs, before writing the state.
            progress=read_artifact(slug,PRIOR_PROGRESS,{}) or {}
            if marker.get('prepared_sha256')!=digest({k:v for k,v in current.items() if k!=ADMISSION}):
                return None
        elif marker.get('status')=='intent_unavailable':
            try:
                if datetime.fromisoformat(marker['retry_after'])>datetime.now(timezone.utc):return None
            except (ValueError,KeyError,TypeError):return None
            progress={k:v for k,v in current.items() if k!=ADMISSION}
        elif marker.get('status')=='not_admitted' and allow_not_admitted:
            if marker.get('arbitration_attempt'):return None
            try:
                if marker.get('arbitration_retry_after') and datetime.fromisoformat(marker['arbitration_retry_after'])>datetime.now(timezone.utc):return None
            except (ValueError,TypeError):return None
            progress={k:v for k,v in current.items() if k!=ADMISSION}
        else:return None
    else:progress=current
    if digest(progress)!=report.get('progress_sha256'):return None
    from product_candidate_registry import is_ng
    excluded=set(progress.get('excluded_asins') or [])|set(hold.get('excluded_asins') or [])
    retained=[p for p in progress.get('candidates',[]) if p['asin'] not in excluded
              and not is_ng(p['asin']) and eligible_prior(p) and has_verified_excerpt(p)]
    retained=dedupe_content_products(retained)[0][:6]
    return {'state':row,'topic':topic,'progress':current,'original_progress':progress,'hold':hold,'retained':retained,
            'excluded':sorted(excluded),'retained_count':len(retained),'blocked_marker':marker if marker and marker.get('status')=='not_admitted' else None,
            'selected':[{'asin':p['asin'],'title':str(p.get('amazon_title') or '')[:160]} for p in retained]}


def prepare_full_progress(candidate,receipt):
    """Resume only the original current-plan topic, once, in normal Product.

    Exact previously rejected/NG/restricted IDs remain excluded. Already
    verified products are retained. Old unverified rated observations can
    be rechecked once; normal source/rating/identity/safety gates apply.
    The normal bounded supplementary search remains available if needed.
    """
    slug=candidate['state']['slug']
    original=candidate['original_progress']
    prior=read_artifact(slug,PRIOR_PROGRESS,None)
    if prior is not None and prior!=original:
        raise ValueError('original restoration checkpoint changed')
    if prior is None:write_artifact(slug,PRIOR_PROGRESS,original)
    from product_candidate_registry import is_ng
    excluded=set(candidate['excluded'])
    old_trace=original.get('discovery_trace') or {}
    restricted=set((old_trace.get('restricted_items') or {}).keys())
    excluded|=restricted
    excluded|={p['asin'] for p in original.get('raw_candidates',[]) if p.get('asin') and is_ng(p['asin'])}
    retained=[p for p in candidate['retained'] if p['asin'] not in excluded]
    raw=[p for p in original.get('raw_candidates',[]) if p.get('asin') not in excluded]
    # Keep exact old excluded/restricted and verified IDs; the rest were
    # never accepted as product evidence, and may now be checked normally.
    trace={'method':old_trace.get('method','candidate_first_v1'),
           'review_count_policy':POLICY,'attempts':[], 'review_count_tiers':[],
           'examined_asins':sorted(excluded|{p['asin'] for p in retained}),
           'verification_complete':False,'restricted_items':old_trace.get('restricted_items',{})}
    prepared={'fresh_in_progress':True,'complete':False,'reuse_previous_products':False,
              'candidates':retained,'raw_candidates':raw,
              'done_queries':original.get('done_queries') or [],'excluded_asins':sorted(excluded),
              'discovery_trace':trace,'resume_stage':'product'}
    return {**prepared,ADMISSION:{**receipt,'status':'admitted','prepared_sha256':digest(prepared)}}


def ready_recovery_count(row):
    """Return retained count+1 for an exact pending recovery, or 0 if not ready.

    A source failure remains in the ordinary cooldown route. A borrowed
    shared cooldown with no actual item failure can continue the same exact
    verified checkpoint once it is due.
    """
    if (row.get('source')!='runtime' or (row.get('status'),row.get('current_stage'))!=('ACTIVE','WRITER_PENDING')
            or row.get('review_id') or row.get('published_commit')
            or row.get('last_failure_code')!='GROUPING_SNAPSHOT_REOPENED'):
        return 0
    retry=row.get('provider_retry') or {}
    if retry and retry.get('failed_at') is not None:return 0
    slug=row['slug']
    progress=read_artifact(slug,'product-search-progress.json',{}) or {}
    hold=read_artifact(slug,'product-hold.json',{}) or {}
    if not isinstance(progress,dict) or not isinstance(hold,dict):return 0
    if (read_artifact(slug,'evidence.json',{}) or {}).get('products'):return 0
    marker=progress.get(ADMISSION) or progress.get('grouping_snapshot_recovery_v1') or {}
    if (not isinstance(marker,dict) or marker.get('status')!='admitted' or (marker.get('intent') or {}).get('verdict')!='distinct'
            or marker.get('hold_sha256')!=digest(hold) or (marker.get('old_state') or {}).get('slug')!=slug):
        return 0
    if progress.get(ADMISSION):
        if marker.get('prepared_sha256')!=digest({k:v for k,v in progress.items() if k!=ADMISSION}):
            if not (progress.get('fresh_in_progress') is True and progress.get('complete') is False
                    and (progress.get('discovery_trace') or {}).get('verification_complete') is True
                    and len(progress.get('candidates') or [])>=6):
                return 0
    else:
        trace=(progress.get('discovery_trace') or {}).get('grouping_saved_peer_final_pass_v1') or {}
        if trace.get('status')=='six_verified':
            if not set(trace.get('verified_asins') or []).issubset({p.get('asin') for p in progress.get('candidates',[])}):return 0
        elif marker.get('snapshot_sha256')!=digest({k:v for k,v in progress.items() if k!='grouping_snapshot_recovery_v1'}):
            return 0
    excluded=set(progress.get('excluded_asins') or []) | set(hold.get('excluded_asins') or [])
    from product_candidate_registry import is_ng
    verified=[p for p in progress.get('candidates',[]) if p.get('asin') not in excluded
              and not is_ng(p['asin']) and eligible_prior(p) and has_verified_excerpt(p)]
    return min(6,len(dedupe_content_products(verified)[0]))+1
