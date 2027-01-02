"""Bounded ordinary pre-Writer recovery of wrongly discarded grouping holds.

No product requests here. One exact five-product checkpoint can re-enter
the existing production lane only after current full-inventory intent QA.
The Product role then verifies at most its one saved rated peer.
"""
from datetime import datetime, timedelta, timezone
from comparison_acceptance import digest, has_verified_excerpt
from fresh_review_count import eligible_rating, POLICY, eligible_prior
from growth_recovery import (all_jobs, load_job, read_artifact, write_artifact,
                             _save_state, _iso, provider_wait_roles)
from growth_role_business import dedupe_content_products

MARKER = 'grouping_snapshot_recovery_v1'
MIGRATION_REASON = 'Superseded by current three-axis Planning specification'


def _candidate(state,*,allow_not_admitted=False):
    if (state.get('source') != 'runtime' or state.get('review_id')
            or state.get('published_commit') or state.get('provider_retry')
            or state.get('last_failure_code') != 'PLANNER_GROUPING_NOT_READY'):
        return None
    current_hold = (state.get('status'), state.get('current_stage')) == ('ACTIVE','PRODUCT_HOLD')
    wrong_discard = ((state.get('status'), state.get('current_stage')) == ('DISCARDED','DISCARDED')
                     and state.get('discard_reason') == MIGRATION_REASON)
    if not (current_hold or wrong_discard):
        return None
    slug = state['slug']
    topic = read_artifact(slug,'topic.json',{}) or {}
    progress = read_artifact(slug,'product-search-progress.json',{}) or {}
    hold = read_artifact(slug,'product-hold.json',{}) or {}
    evidence = read_artifact(slug,'evidence.json',{}) or {}
    if (not topic.get('candidate_first') or topic.get('review_count_policy') != POLICY
            or progress.get('fresh_in_progress') is not True or progress.get('complete') is True
            or progress.get('commit_pending') or progress.get('grouping_full_recovery_v1') or evidence.get('products')
            or read_artifact(slug,'payload.json',{}) or read_artifact(slug,'ceo-review-decision.json',{})
            or hold.get('missing_verified_product_evidence')
            or hold.get('shortage') is not True or not hold.get('excluded_asins')
            or hold.get('reason') != state.get('last_failure_reason')):
        return None
    marker=progress.get(MARKER)
    if marker:
        original={k:v for k,v in progress.items() if k!=MARKER}
        if (marker.get('status') not in (('admitted','intent_unavailable','not_admitted') if allow_not_admitted else ('admitted','intent_unavailable')) or marker.get('old_state')!=state
                or marker.get('snapshot_sha256')!=digest(original)
                or marker.get('hold_sha256')!=digest(hold)):
            return None
        if marker.get('status')=='not_admitted':
            if marker.get('arbitration_attempt'):
                return None
            try:
                if marker.get('arbitration_retry_after') and datetime.fromisoformat(marker['arbitration_retry_after'])>datetime.now(timezone.utc):return None
            except (ValueError,TypeError):return None
        if marker.get('status')=='intent_unavailable':
            try:
                if datetime.fromisoformat(marker['retry_after']) > datetime.now(timezone.utc):
                    return None
            except (KeyError,ValueError,TypeError):
                return None
        # Crash after persisting intent but before updating state, or a
        # transient intent failure: revalidate against the current universe.
    products=progress.get('candidates') or []
    trace=progress.get('discovery_trace') or {}
    if (digest(products)!=hold.get('pool_sha256') or trace.get('verification_complete') is not True
            or trace.get('grouping_saved_peer_final_pass_v1')):
        return None
    from product_candidate_registry import is_ng
    rejected=set(hold['excluded_asins'])
    excluded=set(progress.get('excluded_asins') or []) | rejected
    retained=[p for p in products if p.get('asin') not in excluded and not is_ng(p['asin'])]
    if (len(retained)!=5 or len(dedupe_content_products(retained)[0])!=5
            or not all(eligible_prior(p) and has_verified_excerpt(p) for p in retained)):
        return None
    seen=set(trace.get('examined_asins') or []) | excluded
    peers=[p for p in progress.get('raw_candidates',[]) if p.get('asin') not in seen
           and eligible_rating(p,0) and not is_ng(p['asin'])
           and len(dedupe_content_products([*retained,p])[0])==6]
    required_queries=set(list(dict.fromkeys([topic['product_theme'].strip(),*topic.get('discovery_queries',[])]))[:3])
    if not peers or not required_queries.issubset(progress.get('done_queries') or []):
        return None
    return {'state':state,'topic':topic,'progress':progress,'hold':hold,
            'retained_count':5,'candidate_count':len(peers),'blocked_marker':marker if marker and marker.get('status')=='not_admitted' else None,
            'selected': [{'asin':p['asin'],'title':str(p.get('amazon_title') or '')[:160]} for p in retained]}


def recover_one():
    rows=all_jobs()
    from unified_article_review import coo_returned_slugs
    formal_returns=coo_returned_slugs(rows)
    rows=[r for r in rows if r['slug'] not in formal_returns]
    if provider_wait_roles(rows) & {'planning','product'}:
        return {'status':'provider_wait'}
    # Do not displace an article already ready for review/image/Writer, nor
    # admit a second outstanding special recovery. Other normal jobs proceed.
    outstanding=0
    for row in rows:
        if row.get('status')!='ACTIVE' or row.get('source')!='runtime':
            continue
        stage=row.get('current_stage')
        if stage in ('COO_REVIEW_PENDING','EYECATCH_PENDING','QA_FAILED'):
            return {'status':'ready_work_priority'}
        if stage=='WRITER_PENDING':
            progress=read_artifact(row['slug'],'product-search-progress.json',{}) or {}
            if (read_artifact(row['slug'],'evidence.json',{}) or {}).get('products'):
                return {'status':'ready_work_priority'}
            if progress.get(MARKER) or progress.get('grouping_full_recovery_v1'):
                outstanding+=1
                retry=row.get('provider_retry') or {}
                try:
                    waiting=retry.get('scope')=='item' and datetime.fromisoformat(row['next_retry_at'])>datetime.now(timezone.utc)
                except (KeyError,ValueError,TypeError):
                    waiting=False
                if not waiting:return {'status':'ready_work_priority'}
    if outstanding>=3:return {'status':'bounded_recovery_queue_full'}
    from semantic_purchase_intent import screen, snapshot, validate_receipt, IntentScreenError
    inventory=snapshot()
    cataloged={r['slug'] for r in inventory if r.get('source')=='catalog'}
    from grouping_verified_peer_pool import candidate_from_admitted, prepare as prepare_shared_pool, MARKER as SHARED_MARKER
    candidates=[]; blocked_candidates=[]
    for row in rows:
        if row['slug'] in cataloged:
            continue
        try:
            c=candidate_from_admitted(row,load_job,read_artifact,inventory)
            if c:
                candidates.append(c)
                continue
            c=_candidate(row)
            if c:
                c['mode']='saved_peer'
            else:
                from grouping_full_restoration import full_candidate
                c=full_candidate(row)
                if c:c['mode']='full'
        except (ValueError,KeyError,TypeError,AttributeError):
            continue
        if c:candidates.append(c)
        elif ((row.get('status'),row.get('current_stage'))==('ACTIVE','PRODUCT_HOLD')
              and row.get('source')=='runtime'
              and (read_artifact(row['slug'],'grouping-full-restoration.json',{}) or {}).get('schema')=='grouping-full-restoration/v1'):
            try:
                blocked=_candidate(row,allow_not_admitted=True)
                if blocked:blocked['mode']='saved_peer'
                else:
                    from grouping_full_restoration import full_candidate
                    blocked=full_candidate(row,allow_not_admitted=True)
                    if blocked:blocked['mode']='full'
                if blocked and blocked.get('blocked_marker'):
                    blocked['restoration']=read_artifact(row['slug'],'grouping-full-restoration.json',{}) or {}
                    blocked_candidates.append(blocked)
            except (ValueError,KeyError,TypeError,AttributeError):continue
    from grouping_recovery_peer_arbitration import reciprocal_pairs
    candidates.extend(reciprocal_pairs(blocked_candidates,inventory))
    if not candidates:
        return {'status':'no_candidate'}
    c=max(candidates,key=lambda x:(x.get('retained_count',0),bool(x.get('arbitration')),x.get('mode')=='saved_peer',
                                   x['state'].get('updated_at',''),x['state']['slug']))
    old,topic,progress,hold=(c[k] for k in ('state','topic','progress','hold'))
    slug=old['slug']
    shared_pool=c.get('mode')=='shared_pool'
    full=c.get('mode')=='full' or shared_pool
    from grouping_full_restoration import ADMISSION,prepare_full_progress
    marker_key=ADMISSION if full else MARKER
    failure=None
    arbitration=c.get('arbitration')
    try:
        if arbitration:
            checked,dispositions=screen([{**topic,'intent_selected_products':c['selected']}],inventory,arbitration=arbitration)
        else:
            checked,dispositions=screen([{**topic,'intent_selected_products':c['selected']}],inventory)
        if checked:
            validate_receipt(checked[0])
        elif snapshot()!=inventory or not dispositions:
            failure='intent inventory changed or response incomplete'
    except IntentScreenError as exc:
        checked,dispositions=[],[]
        failure=str(exc)
    # CAS before any mutation: exact same job and evidence that was screened.
    if (load_job(slug)!=old or read_artifact(slug,'topic.json',{})!=topic
            or read_artifact(slug,'product-search-progress.json',{})!=progress
            or read_artifact(slug,'product-hold.json',{})!=hold):
        return {'status':'stale','slug':slug}
    if arbitration:
        from grouping_recovery_peer_arbitration import peer_unchanged
        if not peer_unchanged(arbitration,load_job,read_artifact) or snapshot()!=inventory:
            return {'status':'stale','slug':slug}
    receipt={'old_state':old,'hold_sha256':digest(hold),'snapshot_sha256':digest(c.get('original_progress') if full else {k:v for k,v in progress.items() if k!=MARKER}),
             'excluded_asins':c['shared_pool']['excluded'] if shared_pool else (c['excluded'] if full else hold['excluded_asins']),'intent':(checked or dispositions or [{}])[0].get('purchase_intent_receipt'),
             'prior_discard':old.get('discard_reason'),'at':_iso()}
    baseline=c.get('original_progress') if full else progress
    if arbitration:
        receipt['peer_arbitration']=arbitration
        if shared_pool and not c.get('blocked_marker') and (failure or not checked):
            # Preserve both states and original verified evidence. Only a
            # temporary semantic failure may retry; never loop a negative.
            proof={'status':'intent_unavailable' if failure else 'not_admitted','at':_iso(),
                   'peer_arbitration':arbitration,'intent':receipt['intent']}
            if failure:proof['retry_after']=(datetime.now(timezone.utc)+timedelta(minutes=5)).isoformat()
            write_artifact(slug,'product-search-progress.json',{**progress,SHARED_MARKER:proof})
            return {'status':proof['status'],'slug':slug}
        if failure or not checked:
            # Preserve both original holds and the reciprocal proof. Do not
            # issue repeated evaluations for the same completed arbitration.
            blocked=dict(c['blocked_marker'])
            if failure:
                blocked['arbitration_retry_after']=(datetime.now(timezone.utc)+timedelta(minutes=5)).isoformat()
            else:
                blocked['arbitration_attempt']={'at':_iso(),'proof':arbitration,'result':receipt['intent']}
            write_artifact(slug,'product-search-progress.json',{**progress,marker_key:blocked})
            return {'status':'intent_unavailable' if failure else 'not_admitted','slug':slug}
    if failure:
        # Do not repeatedly call a failed intent provider between normal
        # ticks. This diagnostic does not reopen the old job.
        write_artifact(slug,'product-search-progress.json',{**baseline,marker_key:{**receipt,'status':'intent_unavailable',
            'retry_after':(datetime.now(timezone.utc)+timedelta(minutes=5)).isoformat(),'reason':failure[:500]}})
        return {'status':'intent_unavailable','slug':slug}
    if not checked:
        # Record once; no status/decision change and no product work.
        write_artifact(slug,'product-search-progress.json',{**baseline,marker_key:{**receipt,'status':'not_admitted'}})
        return {'status':'not_admitted','slug':slug}
    # Only now re-enter the existing Product stage; no new search, task,
    # worker, slot, or approval. Preserve the old hold receipt for audit.
    prepared=prepare_shared_pool(c,receipt,read_artifact,write_artifact) if shared_pool else (prepare_full_progress(c,receipt) if full else {**progress,MARKER:{**receipt,'status':'admitted'}})
    write_artifact(slug,'topic.json',checked[0])
    write_artifact(slug,'product-search-progress.json',prepared)
    state={**old,'status':'ACTIVE','current_stage':'WRITER_PENDING','next_retry_at':_iso(),
           'discard_reason':None,'last_failure_code':'GROUPING_SNAPSHOT_REOPENED'}
    _save_state(state,event='GROUPING_SNAPSHOT_REOPENED',detail={'intent':receipt['intent'],'hold_sha256':receipt['hold_sha256']})
    return {'status':'admitted','slug':slug,'verified':c['retained_count']}
