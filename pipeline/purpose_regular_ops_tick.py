from __future__ import annotations
import argparse, fcntl, hashlib, json, os, tempfile
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
STATE_ROOT=Path(os.environ.get('SELLEMY_PURPOSE_STATE_ROOT',str(ROOT))).resolve()
DISCOVERY=Path.home()/ 'Library/Application Support/Sellemy/purpose-discovery/latest.json'
ARTICLE_SOURCE=Path('/Users/kickstart/sellemy-prod-growth-20261016/json/articles.json')
GA4=Path.home()/ 'Library/Application Support/Sellemy/analytics/ga4_latest.json'
STATE=STATE_ROOT/'data/purpose-regular-ops/state.json'
LOCK=STATE_ROOT/'data/purpose-regular-ops/tick.lock'
NEGATIVE=STATE_ROOT/'data/purpose-regular-ops/rejected-relations.json'
PENDING=STATE_ROOT/'data/purpose-regular-ops/pending-revisions.json'
BACKLOG=['PH-GROOMING','PH-OUTING','PH-SLEEP','PH-MAKEUP','PH-SUMMER-COMFORT','PH-DRYNESS','PH-SKINCARE']
HIGH_RISK={'PH-DRYNESS','PH-SKINCARE'}

def atomic(path:Path,value:dict):
    path.parent.mkdir(parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(prefix='.purpose-regular-',dir=path.parent)
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as f:
            json.dump(value,f,ensure_ascii=False,indent=2); f.flush(); os.fsync(f.fileno())
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)

def refresh_actuals():
    if not GA4.is_file(): return {'state':'missing','path':str(GA4)}
    x=json.loads(GA4.read_text(encoding='utf-8'))
    rows=[r for r in x.get('pages',[]) if str(r.get('page_path','')).startswith('/themes/') and r.get('page_path')!='/themes/']
    out={'schema':'sellemy-purpose-actuals/v1','source':'GA4','source_generated_at':x.get('generated_at'),'range_days':x.get('range_days'),'features':rows,
         'totals':{'feature_pages':len(rows),'page_views':sum(int(r.get('page_views') or 0) for r in rows),'sessions':sum(int(r.get('sessions') or 0) for r in rows),'affiliate_clicks':sum(int(r.get('affiliate_clicks') or 0) for r in rows)}}
    p=STATE_ROOT/'data/purpose-actuals/latest.json'; atomic(p,out)
    return {'state':'updated','path':str(p),'sha256':hashlib.sha256(p.read_bytes()).hexdigest(),**out['totals']}

def published_features():
    import sqlite3
    # Read the deployed Sellemy DB, not this isolated Purpose checkout's stale copy.
    from purpose_relation_discovery import DB
    con=sqlite3.connect(f'file:{DB}?mode=ro', uri=True)
    try:
        published={r[0] for r in con.execute("select feature_id from features where lifecycle_status='published'")}
    finally:con.close()
    # Static pages and published seed are merged as one CEO-approved PR.
    # Do not rediscover a released feature while its DB rows await the next
    # article publication transaction.
    deployed=Path(DB).parents[1]
    feature_seed=deployed/'config/purpose_features_seed.json'
    if feature_seed.is_file():
        for row in json.loads(feature_seed.read_text()).get('features',[]):
            if (row.get('lifecycle_status')=='published' and
                (deployed/'themes'/f"{row['slug']}.html").is_file()):
                published.add(row['feature_id'])
    return published

def article_fingerprints():
    # Rejections apply to the exact published article content, never its future revisions.
    from purpose_relation_discovery import article_fingerprint
    raw=json.loads(ARTICLE_SOURCE.read_text(encoding='utf-8'))
    rows=raw if isinstance(raw,list) else raw.get('articles',[])
    return {row['slug']:article_fingerprint(row) for row in rows
            if row.get('status')=='published' and row.get('slug')}

def rejected_pairs():
    if not NEGATIVE.is_file():return {}
    raw=json.loads(NEGATIVE.read_text(encoding='utf-8'))
    if raw.get('schema')!='sellemy-purpose-rejected-relations/v1':
        raise ValueError('invalid Purpose negative-review state')
    return dict(raw['pairs'])

def pending_pairs():
    if not PENDING.is_file():return {}
    raw=json.loads(PENDING.read_text(encoding='utf-8'))
    if raw.get('schema')!='sellemy-purpose-pending-revisions/v1':
        raise ValueError('invalid Purpose pending-review state')
    return dict(raw['pairs'])

def record_pending_revision(feature_id, reviewed, fingerprints):
    """Defer unchanged QA failures until article/evidence changes; do not mark unrelated."""
    pending=pending_pairs()
    added=[]
    for result in reviewed.get('results',[]):
        slug=result.get('slug')
        if result.get('state')!='needs_revision' or slug not in fingerprints:continue
        decisions=(result.get('semantic_review') or {}).get('decisions') or []
        relevant=[row for row in decisions if row.get('feature_id')==feature_id]
        if len(relevant)!=1 or relevant[0].get('relation_type') not in {'core','supporting'}:continue
        key=f'{feature_id}:{slug}'
        pending[key]={'fingerprint':fingerprints[slug], 'feedback':(result.get('qa') or {}).get('feedback','')}
        added.append(key)
    if added:
        atomic(PENDING,{'schema':'sellemy-purpose-pending-revisions/v1','pairs':pending})
    return added

def record_not_related(feature_id, reviewed, fingerprints):
    """Persist an explicit semantic rejection; QA failures do not reject an article."""
    pairs=rejected_pairs()
    added=[]
    for result in reviewed.get('results',[]):
        slug=result.get('slug')
        decisions=(result.get('semantic_review') or {}).get('decisions') or []
        relevant=[row for row in decisions if row.get('feature_id')==feature_id]
        if len(relevant)!=1 or relevant[0].get('relation_type')!='not_related':continue
        if slug not in fingerprints:continue
        key=f'{feature_id}:{slug}'
        pairs[key]={'fingerprint':fingerprints[slug], 'reason':relevant[0].get('rationale','')}
        added.append(key)
    if added:
        atomic(NEGATIVE,{'schema':'sellemy-purpose-rejected-relations/v1','pairs':pairs})
    return added

def select_next(report):
    published=published_features(); negatives=rejected_pairs(); pending=pending_pairs(); fingerprints=article_fingerprints(); counts={r['feature_id']:r for r in report.get('per_feature',[])}
    for fid in BACKLOG:
        if fid in published or fid in HIGH_RISK: continue
        row=counts.get(fid) or {}
        if row.get('quantity_gate')!='PASS': continue
        options=[]
        for q in report.get('semantic_review_queue',[]):
            for c in q.get('candidates',[]):
                if c.get('feature_id')!=fid: continue
                fingerprint=fingerprints.get(q.get('slug'))
                pair=f'{fid}:{q.get("slug")}'
                if fingerprint and any((record.get(pair) or {}).get('fingerprint')==fingerprint for record in (negatives,pending)):
                    continue
                options.append((float(c.get('score') or 0),{**q,'candidates':[c]}))
        if options:
            return fid,max(options,key=lambda x:x[0])[1]
    return None,None

def run(task_id:str):
    LOCK.parent.mkdir(parents=True,exist_ok=True)
    with LOCK.open('a+') as lk:
        fcntl.flock(lk.fileno(),fcntl.LOCK_EX)
        try:
            from purpose_auto_production import tick as produce
            actual=refresh_actuals()
            # Purpose production never depends on the legacy Task-event bridge.
            # Release authority remains exclusively the authenticated CEO staging PR.
            binding={'status':'scheduled_runtime','task_id':task_id}
            result=produce()
            if result.get('status')=='no_ready_feature':
                from purpose_relation_discovery import run as discover
                report=discover(output=DISCOVERY,article_source=ARTICLE_SOURCE)
            else:
                report=json.loads(DISCOVERY.read_text(encoding='utf-8')) if DISCOVERY.is_file() else {}
            publish={'status':'unified_ceo_github_promotion_only'}
            step=result.get('step',result.get('status','unknown'))
            state={'schema':'sellemy-purpose-regular-ops/v1','task_id':task_id,
                   'status':step,'job':result,'binding':binding,'actual':actual,
                   'discovery_global':report.get('global'),'publish_tick':publish}
            atomic(STATE,state); return state
        finally: fcntl.flock(lk.fileno(),fcntl.LOCK_UN)

def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--task-id',required=True); a=ap.parse_args()
    print(json.dumps(run(a.task_id),ensure_ascii=False,indent=2))
if __name__=='__main__':main()
