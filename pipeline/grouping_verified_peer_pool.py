"""Reuse exact verified product evidence from an already coalesced peer.

The original two recovery records stay intact. No new item search, no re-use
of any rejected/restricted candidate and no bypass of Product or independent QA.
"""
from datetime import datetime,timezone
from comparison_acceptance import digest, has_verified_excerpt
from fresh_review_count import eligible_prior, POLICY
from growth_role_business import dedupe_content_products
from grouping_recovery_peer_arbitration import peer_unchanged

PRIOR='grouping-shared-peer-prior-progress.json'
MARKER='grouping_shared_peer_pool_v1'

def _excluded(progress,hold):
    return (set(progress.get('excluded_asins') or []) | set(hold.get('excluded_asins') or [])
            | set(((progress.get('discovery_trace') or {}).get('restricted_items') or {}).keys()))

def verified_union(progress,hold,peer_progress,peer_hold):
    from product_candidate_registry import is_ng
    excluded=_excluded(progress,hold)|_excluded(peer_progress,peer_hold)
    def eligible(p):
        return (p.get('asin') and p['asin'] not in excluded and not is_ng(p['asin'])
                and eligible_prior(p) and has_verified_excerpt(p) and not p.get('provisional'))
    own=[p for p in progress.get('candidates',[]) if eligible(p)]
    peer=[p for p in peer_progress.get('candidates',[]) if eligible(p)]
    own_ids={p['asin'] for p in own};peer_ids={p['asin'] for p in peer}
    if len(own_ids & peer_ids)<2:return None
    pool=dedupe_content_products(own+[p for p in peer if p['asin'] not in own_ids])[0]
    imported=[p['asin'] for p in pool if p['asin'] not in own_ids]
    if len(pool)<6 or not imported:return None
    return {'pool':pool,'imported':imported,'excluded':sorted(excluded),
            'shared':sorted(own_ids & peer_ids)}

def candidate_from_admitted(row,load,read,inventory):
    """One exact failed shared-persona recovery, not an arbitrary hold."""
    if (row.get('source')!='runtime' or (row.get('status'),row.get('current_stage'))!=('ACTIVE','PRODUCT_HOLD')
            or row.get('last_failure_code')!='PLANNER_GROUPING_NOT_READY'
            or row.get('review_id') or row.get('published_commit') or row.get('provider_retry')):return None
    slug=row['slug'];topic=read(slug,'topic.json',{}) or {}
    p=read(slug,'product-search-progress.json',{}) or {};h=read(slug,'product-hold.json',{}) or {}
    original=p; prepared=None
    mark=p.get(MARKER) or {}
    if mark:
        if mark.get('status')=='intent_unavailable':
            try:
                if datetime.fromisoformat(mark['retry_after'])>datetime.now(timezone.utc):return None
            except (ValueError,KeyError,TypeError):return None
            original={k:v for k,v in p.items() if k!=MARKER}
        else:
            prepared=p.get('grouping_full_recovery_v1') or {}
            if (prepared.get('status')!='admitted' or prepared.get('old_state')!=row
                    or digest({k:v for k,v in p.items() if k!='grouping_full_recovery_v1'})!=prepared.get('prepared_sha256')):
                return None
            original=read(slug,PRIOR,{}) or {}
            if digest(original)!=mark.get('prior_sha256'):return None
    prior=prepared or original.get('grouping_snapshot_recovery_v1') or original.get('grouping_full_recovery_v1') or {}
    proof=prior.get('peer_arbitration')
    if (not proof or prior.get('status')!='admitted'
            or (topic.get('purchase_intent_receipt') or {}).get('coalesced_active_peer')!=proof
            or (read(slug,'grouping-full-restoration.json',{}) or {}).get('schema')!='grouping-full-restoration/v1'
            or p.get('fresh_in_progress') is not True or p.get('complete') is not False
            or h.get('shortage') is not True or h.get('reason')!=row.get('last_failure_reason')
            or h.get('pool_sha256')!=digest(original.get('candidates') or [])
            or (read(slug,'evidence.json',{}) or {}).get('products') or read(slug,'payload.json',{}) or read(slug,'ceo-review-decision.json',{})):
        return None
    if not peer_unchanged(proof,load,read):return None
    peer=proof['peer_slug'];indexed={r['slug']:r for r in inventory}
    if (indexed.get(slug,{}).get('source')!='active' or indexed.get(peer,{}).get('source')!='active'
            or digest(indexed[peer])!=proof['peer_inventory_sha256']):return None
    combined=verified_union(original,h,read(peer,'product-search-progress.json',{}) or {},read(peer,'product-hold.json',{}) or {})
    if not combined:return None
    return {'state':row,'topic':topic,'progress':p,'original_progress':original,'hold':h,'mode':'shared_pool','retained_count':len(combined['pool']),
            'selected':[{'asin':x['asin'],'title':str(x.get('amazon_title') or '')[:160]} for x in combined['pool']],
            'arbitration':proof,'shared_pool':combined}

def prepare(candidate,receipt,read,write):
    """Keep original progress immutable and submit the exact six+ as normal Product."""
    slug=candidate['state']['slug'];old=candidate.get('original_progress',candidate['progress']);combo=candidate['shared_pool']
    prior=read(slug,PRIOR,None)
    if prior is not None and prior!=old:raise ValueError('different prior shared-pool recovery')
    if prior is None:write(slug,PRIOR,old)
    products=combo['pool'];ids={p['asin'] for p in products}
    proof={'imported':combo['imported'],'shared':combo['shared'],'prior_sha256':digest(old)}
    trace={'method':'candidate_first_v1','review_count_policy':POLICY,
           'attempts':[],'review_count_tiers':[],'examined_asins':sorted(ids|set(combo['excluded'])),
           'verification_complete':True,'complete':True,'grouping_shared_peer_pool':proof}
    out={'fresh_in_progress':True,'complete':False,'reuse_previous_products':False,
         'candidates':products,'raw_candidates':products,'done_queries':old.get('done_queries') or [],
         'excluded_asins':combo['excluded'],'discovery_trace':trace,'resume_stage':'product',MARKER:proof}
    return {**out,'grouping_full_recovery_v1':{**receipt,'status':'admitted','prepared_sha256':digest(out)}}
