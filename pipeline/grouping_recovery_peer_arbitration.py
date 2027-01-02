"""Deterministic arbitration of reciprocal pre-review duplicate holds.

Never removes a published or reviewed incumbent. Both sides must already have
a current reciprocal semantic hold receipt, the same concrete product theme,
and multiple identical verified, eligible products. The representative still
needs the ordinary full-universe semantic screen and all later quality gates.
"""
from comparison_acceptance import digest

def reciprocal_pairs(candidates, inventory):
    """Return representative candidates and exact peer evidence, without writes."""
    by_slug={c['state']['slug']:c for c in candidates}
    indexed={r['slug']:r for r in inventory}
    result=[]
    for slug,c in by_slug.items():
        st=c['state']; m=c.get('blocked_marker') or {}; i=m.get('intent') or {}
        peer=i.get('incumbent_slug'); other=by_slug.get(peer)
        if other is None or not peer or peer==slug:continue
        om=other.get('blocked_marker') or {}; oi=om.get('intent') or {}
        if any(r.get('source')!='runtime' or (r.get('status'),r.get('current_stage'))!=('ACTIVE','PRODUCT_HOLD')
               or r.get('review_id') or r.get('published_commit') or r.get('provider_retry')
               for r in (st,other['state'])):continue
        if (m.get('status')!='not_admitted' or om.get('status')!='not_admitted'
                or i.get('verdict') not in ('same','uncertain') or oi.get('verdict') not in ('same','uncertain')
                or oi.get('incumbent_slug')!=slug
                or c.get('topic',{}).get('product_theme')!=other.get('topic',{}).get('product_theme')
                or not c.get('topic',{}).get('product_theme')
                or c['topic'].get('category')!=other['topic'].get('category')):
            continue
        if any(indexed.get(s,{}).get('source')!='active' for s in (slug,peer)):continue
        if any((v.get('restoration') or {}).get('schema')!='grouping-full-restoration/v1' for v in (c,other)):continue
        shared=sorted({p['asin'] for p in c.get('selected',[])} & {p['asin'] for p in other.get('selected',[])})
        if len(shared)<2:continue
        # Stable ordering; prefer the greatest verified checkpoint.
        rank=lambda v:(v.get('retained_count',0),v.get('mode')=='saved_peer',v['state']['slug'])
        if rank(c)<=rank(other):continue
        proof={'peer_slug':peer,'peer_inventory_sha256':digest(indexed[peer]),
               'peer_state_sha256':digest(other['state']),'peer_progress_sha256':digest(other['progress']),
               'peer_hold_sha256':digest(other['hold']),'peer_topic_sha256':digest(other['topic']),
               'peer_restoration_sha256':digest(other['restoration']),
               'candidate_blocked_marker_sha256':digest(m),'peer_blocked_marker_sha256':digest(om),
               'shared_verified_asins':shared}
        # When both exact reciprocal snapshots already contain a complete
        # verified complement, use that evidence before asking Product for
        # another paid or remote retrieval. The full semantic screen still
        # sees the union and all other catalog/active intents.
        from grouping_verified_peer_pool import verified_union
        combo=verified_union(c['progress'],c['hold'],other['progress'],other['hold'])
        if combo:
            result.append({**c,'arbitration':proof,'mode':'shared_pool',
                           'original_progress':c['progress'],'shared_pool':combo,
                           'retained_count':len(combo['pool']),
                           'selected':[{'asin':x['asin'],'title':str(x.get('amazon_title') or '')[:160]} for x in combo['pool']]})
        else:
            result.append({**c,'arbitration':proof})
    return result


def peer_unchanged(proof, load, read):
    """CAS the coalesced peer's complete evidence before admitting the winner."""
    peer=proof['peer_slug']
    st=load(peer)
    if not st or digest(st)!=proof['peer_state_sha256']:return False
    if (read(peer,'evidence.json',{}) or {}).get('products') or read(peer,'payload.json',{}) or read(peer,'ceo-review-decision.json',{}):return False
    if digest(read(peer,'grouping-full-restoration.json',{}) or {})!=proof['peer_restoration_sha256']:return False
    for name,key in (('topic.json','peer_topic_sha256'),('product-search-progress.json','peer_progress_sha256'),('product-hold.json','peer_hold_sha256')):
        if digest(read(peer,name,{}) or {})!=proof[key]:return False
    return True
