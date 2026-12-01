from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
ARTICLES = ROOT / 'json' / 'articles.json'
SEED = ROOT / 'config' / 'purpose_relation_seed.json'
PRODUCTION_ROOT = Path('/Users/kickstart/sellemy-prod-growth-20261016')
DB = PRODUCTION_ROOT / 'data' / 'sellemy.db'
FEATURE_SEED = PRODUCTION_ROOT / 'config' / 'purpose_features_seed.json'
REVIEW_STATE = ROOT / 'config' / 'purpose_relation_review_state.json'
DEFAULT_OUT = Path.home() / 'Library/Application Support/Sellemy/purpose-discovery/latest.json'
CANDIDATE_CACHE = DEFAULT_OUT.with_name('purpose-candidate-ranking-cache.json')
MODEL_BATCH_SIZE = 20

TOKEN_RE = re.compile(r'[a-z0-9]+', re.I)
STOP = {'6','picks','pick','selection','top','best','for','the','and','with','of','to','in','a','an','recommendations','choices'}


def tokens(text: str) -> list[str]:
    out=[]
    for t in TOKEN_RE.findall((text or '').lower().replace('_','-')):
        if len(t) < 2 or t in STOP: continue
        out.append(t)
    return out


def article_text(row: dict[str, Any]) -> str:
    return ' '.join(str(row.get(k) or '') for k in ('slug','title','summary','category'))


def load_articles() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    raw=json.loads(ARTICLES.read_text(encoding='utf-8'))
    rows=raw if isinstance(raw,list) else raw.get('articles',[])
    published=[r for r in rows if r.get('status')=='published']
    source={
        'path': str(ARTICLES),
        'sha256': hashlib.sha256(ARTICLES.read_bytes()).hexdigest(),
        'mtime_utc': datetime.fromtimestamp(ARTICLES.stat().st_mtime, timezone.utc).isoformat(),
        'published_article_count': len(published),
        'total_article_count': len(rows),
    }
    return published,source


def cosine(a: Counter[str], b: Counter[str]) -> float:
    common=set(a)&set(b)
    dot=sum(a[k]*b[k] for k in common)
    na=math.sqrt(sum(v*v for v in a.values())); nb=math.sqrt(sum(v*v for v in b.values()))
    return dot/(na*nb) if na and nb else 0.0


def build_feature_profiles(seed_relations: list[dict[str, Any]], by_slug: dict[str,dict[str,Any]]) -> dict[str,dict[str,Any]]:
    grouped=defaultdict(list); titles={}
    for rel in seed_relations:
        grouped[rel['feature_id']].append(rel); titles[rel['feature_id']]=rel['feature_title']
    raw_profiles={}
    token_feature_frequency=Counter()
    for fid,rels in grouped.items():
        core=Counter(); supporting=Counter(); docs=[]
        for rel in rels:
            row=by_slug.get(rel['slug'],{})
            bag=Counter(tokens(article_text(row) or rel['slug']))
            weight=2.0 if rel.get('relation_type')=='core' else 1.0
            for k,v in bag.items():
                (core if rel.get('relation_type')=='core' else supporting)[k]+=v*weight
            docs.append(rel['slug'])
        combined=core.copy(); combined.update(supporting)
        raw_profiles[fid]={'title':titles[fid],'vector':combined,'seed_slugs':set(docs)}
        for token in combined:
            token_feature_frequency[token]+=1
    feature_count=max(1,len(raw_profiles))
    profiles={}
    for fid,p in raw_profiles.items():
        weighted=Counter()
        for token,value in p['vector'].items():
            # Terms shared by many unrelated features carry little discovery value.
            idf=math.log((feature_count+1)/(token_feature_frequency[token]+1))+1.0
            weighted[token]=value*idf
        profiles[fid]={**p,'vector':weighted}
    return profiles



def article_fingerprint(row: dict[str, Any]) -> str:
    payload={k:row.get(k) for k in ('slug','title','summary','category')}
    return hashlib.sha256(json.dumps(payload,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def load_negative_review_state() -> dict[str,str]:
    if not REVIEW_STATE.is_file():
        return {}
    raw=json.loads(REVIEW_STATE.read_text(encoding='utf-8'))
    rows=raw.get('rejected_articles',[]) if isinstance(raw,dict) else []
    return {str(r.get('slug')):str(r.get('article_fingerprint')) for r in rows if r.get('slug') and r.get('article_fingerprint')}



def load_reviewed_relations(seed_relations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Use DB as SoT for migrated Features; keep reviewed seed for unmigrated Features."""
    if not DB.is_file():
        raise FileNotFoundError(f'production Sellemy feature DB missing: {DB}')
    conn=sqlite3.connect(f'file:{DB}?mode=ro', uri=True)
    try:
        tables={r[0] for r in conn.execute("select name from sqlite_master where type='table'")}
        if not {'features','articles','article_feature_relations'} <= tables:
            raise ValueError('production Sellemy feature schema incomplete')
        migrated={r[0] for r in conn.execute('select feature_id from features')}
        kept=[{**r, '_source':'reviewed_seed'} for r in seed_relations if r.get('feature_id') not in migrated]
        sql=(
            'SELECT f.feature_id,f.title,a.article_id,a.slug,a.title,r.relation_type,r.confidence,r.rationale '
            'FROM article_feature_relations r '
            'JOIN features f ON f.feature_id=r.feature_id '
            'JOIN articles a ON a.article_id=r.article_id '
            'WHERE r.active=1 ORDER BY f.feature_id,r.display_order,a.slug'
        )
        db_rows=conn.execute(sql).fetchall()
        db_rel=[{
            'feature_id':row[0],'feature_title':row[1],'article_id':row[2],'slug':row[3],'article_title':row[4],
            'relation_type':row[5],'confidence':row[6],'rationale':row[7],'_source':'reviewed_db'
        } for row in db_rows]
        return kept + db_rel
    finally:
        conn.close()

def run(*, output: Path=DEFAULT_OUT, article_source: Path | None = None) -> dict[str,Any]:
    global ARTICLES
    if article_source is not None:
        article_source=Path(article_source).resolve()
        if not article_source.is_file():raise FileNotFoundError("canonical Growth article projection unavailable")
        ARTICLES=article_source
    published,source=load_articles(); by_slug={r.get('slug'):r for r in published if r.get('slug')}
    seed=json.loads(SEED.read_text(encoding='utf-8'))
    seed_relations=load_reviewed_relations(seed.get('relations',[]))
    profiles=build_feature_profiles(seed_relations,by_slug)
    negative_review=load_negative_review_state()
    relations=[]; seen=set()
    # Preserve reviewed baseline exactly when the article still exists.
    for rel in seed_relations:
        if rel.get('slug') not in by_slug: continue
        item={k:rel.get(k) for k in ('feature_id','feature_title','article_id','slug','article_title','relation_type','confidence','rationale')}
        item['source']=rel.get('_source','reviewed_seed'); relations.append(item); seen.add((item['feature_id'],item['slug']))
    seed_slugs={r.get('slug') for r in seed_relations}
    feature_seed=json.loads(FEATURE_SEED.read_text(encoding='utf-8'))
    feature_meta={str(row.get('feature_id')):row for row in feature_seed.get('features',[]) if row.get('feature_id')}
    feature_catalog=[]
    for fid,p in sorted(profiles.items()):
        meta=feature_meta.get(fid,{})
        rels=[r for r in seed_relations if r.get('feature_id')==fid]
        core_samples=[r.get('article_title') or r.get('slug') for r in rels if r.get('relation_type')=='core'][:6]
        supporting_samples=[r.get('article_title') or r.get('slug') for r in rels if r.get('relation_type')=='supporting'][:4]
        feature_catalog.append({
            'feature_id':fid,'title':p['title'],
            'purpose_statement':meta.get('purpose_statement'),
            'scope_include':meta.get('scope_include'),'scope_exclude':meta.get('scope_exclude'),
            'reviewed_core_examples':core_samples,'reviewed_supporting_examples':supporting_samples,
        })
    catalog_hash=hashlib.sha256(json.dumps(feature_catalog,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    try:
        cache=json.loads(CANDIDATE_CACHE.read_text(encoding='utf-8')) if CANDIDATE_CACHE.is_file() else {}
    except (OSError,ValueError,TypeError):
        cache={}
    cached_rows=cache.get('articles',{}) if cache.get('catalog_hash')==catalog_hash else {}
    suppressed_rejected=[]
    candidates=[]
    pending=[]
    for slug,row in by_slug.items():
        if slug in seed_slugs: continue
        reviewed_fingerprint=negative_review.get(slug)
        if reviewed_fingerprint and reviewed_fingerprint==article_fingerprint(row):
            suppressed_rejected.append(slug); continue
        fingerprint=article_fingerprint(row)
        cached=cached_rows.get(slug)
        if isinstance(cached,dict) and cached.get('fingerprint')==fingerprint and isinstance(cached.get('candidates'),list):
            model_rows=[{'slug':slug,'candidates':cached['candidates']}]
        else:
            pending.append({'slug':slug,'fingerprint':fingerprint,'article':{k:row.get(k) for k in ('slug','title','summary','category')}})
            continue
        for model_row in model_rows:
            for c in model_row['candidates'][:3]:
                fid=str(c.get('feature_id') or '')
                score=float(c.get('score') or 0)
                relation=str(c.get('proposed_relation_type') or 'supporting')
                if fid not in profiles or score < 0.50 or relation not in {'core','supporting'}: continue
                candidates.append({'feature_id':fid,'feature_title':profiles[fid]['title'],'article_id':row.get('id') or row.get('article_id') or slug,
                    'slug':slug,'article_title':row.get('title') or slug,'score':round(min(1.0,score),4),'margin_to_second':None,
                    'candidate_state':'semantic_review','proposed_relation_type':relation,
                    'rationale':str(c.get('rationale') or 'model semantic candidate ranking'),'candidate_source':'gpt-6-sol'})
    model_calls=0
    if pending:
        from purpose_model_adapter import candidate_ranking
        for offset in range(0,len(pending),MODEL_BATCH_SIZE):
            batch=pending[offset:offset+MODEL_BATCH_SIZE]
            ranking_output,metadata=candidate_ranking([x['article'] for x in batch],feature_catalog)
            model_calls+=1
            returned={str(x.get('slug')):x for x in ranking_output.get('articles',[]) if isinstance(x,dict)}
            for item in batch:
                slug=item['slug']; row=by_slug[slug]; result=returned.get(slug,{})
                valid=[]
                for c in (result.get('candidates') or [])[:3]:
                    fid=str(c.get('feature_id') or '')
                    try: score=float(c.get('score') or 0)
                    except (TypeError,ValueError): score=0.0
                    relation=str(c.get('proposed_relation_type') or 'supporting')
                    if fid not in profiles or score < 0.50 or relation not in {'core','supporting'}: continue
                    compact={'feature_id':fid,'score':round(min(1.0,score),4),'proposed_relation_type':relation,
                             'rationale':str(c.get('rationale') or 'model semantic candidate ranking')}
                    valid.append(compact)
                    candidates.append({'feature_id':fid,'feature_title':profiles[fid]['title'],'article_id':row.get('id') or row.get('article_id') or slug,
                        'slug':slug,'article_title':row.get('title') or slug,'score':compact['score'],'margin_to_second':None,
                        'candidate_state':'semantic_review','proposed_relation_type':relation,'rationale':compact['rationale'],
                        'candidate_source':'gpt-6-sol'})
                cached_rows[slug]={'fingerprint':item['fingerprint'],'candidates':valid}
        CANDIDATE_CACHE.parent.mkdir(parents=True,exist_ok=True)
        CANDIDATE_CACHE.write_text(json.dumps({'schema':'sellemy-purpose-candidate-ranking-cache/v1','catalog_hash':catalog_hash,'articles':cached_rows},ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    per_feature=[]
    feature_slugs=defaultdict(set)
    for r in relations: feature_slugs[r['feature_id']].add(r['slug'])
    for fid,p in profiles.items():
        rs=[r for r in relations if r['feature_id']==fid]
        core=sum(r['relation_type']=='core' for r in rs); supporting=sum(r['relation_type']=='supporting' for r in rs)
        total=len({r['slug'] for r in rs})
        per_feature.append({'feature_id':fid,'title':p['title'],'core_count':core,'supporting_count':supporting,'total_count':total,
                            'quantity_gate':'PASS' if core>=4 and total>=6 else 'FAIL'})
    mapped={r['slug'] for r in relations}; published_slugs=set(by_slug)
    overlaps=[]
    fids=sorted(feature_slugs)
    for i,a in enumerate(fids):
        for b in fids[i+1:]:
            shared=sorted(feature_slugs[a]&feature_slugs[b])
            if shared:
                overlaps.append({'feature_a':a,'feature_b':b,'shared_count':len(shared),'shared_slugs':shared[:20]})
    overlaps.sort(key=lambda x:(-x['shared_count'],x['feature_a'],x['feature_b']))
    semantic_by_slug=defaultdict(list)
    for candidate in candidates:
        if candidate['candidate_state']=='semantic_review':
            semantic_by_slug[candidate['slug']].append(candidate)
    semantic_review_queue=[]
    for slug,items in sorted(semantic_by_slug.items()):
        ranked=sorted(items,key=lambda x:-x['score'])[:3]
        semantic_review_queue.append({
            'slug':slug,
            'article_title':ranked[0]['article_title'],
            'candidate_count':len(items),
            'candidates':[{k:r.get(k) for k in ('feature_id','feature_title','score','margin_to_second','proposed_relation_type','rationale')} for r in ranked],
        })

    result={
        'schema':'sellemy-purpose-relation-discovery/v1','generated_at':datetime.now(timezone.utc).isoformat(),
        'source_snapshot':source,'mode':'read_only_model_ranked','production_write':False,
        'local_processing':{
            'reviewed_seed_relations':sum(r.get('source')=='reviewed_seed' for r in relations),
            'negative_review_state_count':len(negative_review),
            'negative_review_suppressed_count':len(suppressed_rejected),
            'auto_relations':0,
            'candidate_ranking_provider':'codex',
            'candidate_ranking_model':'gpt-6-sol',
            'candidate_ranking_model_calls':model_calls,
            'candidate_ranking_cache_hits':max(0,len(by_slug)-len(seed_slugs)-len(suppressed_rejected)-len(pending)),
            'semantic_review_candidates':sum(c['candidate_state']=='semantic_review' for c in candidates),
            'semantic_review_unique_articles':len(semantic_review_queue),
            'local_scan_reduction_percent':round((1-len(semantic_review_queue)/max(1,len(published)))*100,1),
            'rule':'reviewed baseline preserved; unmapped/changed articles are ranked semantically against the full existing Purpose catalog by GPT-6 Sol; ranked candidates still require independent semantic review',
        },
        'global':{
            'published_article_count':len(published),'relation_count':len(relations),'mapped_article_count':len(mapped),
            'orphan_count':len(published_slugs-mapped),'candidate_feature_count':len(profiles),
            'quantity_gate_pass_feature_count':sum(x['quantity_gate']=='PASS' for x in per_feature),
            'semantic_review_candidate_count':sum(c['candidate_state']=='semantic_review' for c in candidates),
        },
        'per_feature':sorted(per_feature,key=lambda x:x['feature_id']),
        'orphans':sorted(published_slugs-mapped),
        'suppressed_rejected_articles':sorted(suppressed_rejected),
        'overlap_summary':overlaps[:20],
        'semantic_review_queue':semantic_review_queue,
        'new_article_candidates':sorted(candidates,key=lambda x:(x['slug'],-x['score'],x['feature_id'])),
        'relations':relations,
        'next_gate':'Only semantic_review candidates and high-overlap/cannibalization cases need model/human semantic review. No production Relation write or publish is authorized by this report.'
    }
    output.parent.mkdir(parents=True,exist_ok=True)
    tmp=output.with_suffix(output.suffix+'.tmp'); tmp.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8'); tmp.replace(output)
    return result


def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--output',type=Path,default=DEFAULT_OUT)
    ap.add_argument('--article-source',type=Path,default=None,help='Read current published article projection from Growth Runtime')
    ap.add_argument('--semantic-review-output',type=Path,default=None,help='Run dedicated Semantic Review and Independent QA (read-only)')
    args=ap.parse_args()
    r=run(output=args.output,article_source=args.article_source)
    result={'source_snapshot':r['source_snapshot'],'global':r['global'],'local_processing':r['local_processing'],'output':str(args.output)}
    if args.semantic_review_output is not None:
        from purpose_semantic_stage import review_discovery, _write
        if args.semantic_review_output.resolve()==args.output.resolve():raise ValueError('review output cannot overwrite discovery report')
        checked=review_discovery(r)
        _write(args.semantic_review_output,checked)
        result['semantic_review_output']=str(args.semantic_review_output)
        result['semantic_review_candidates']=checked['candidate_count']
        result['production_write']=False
    print(json.dumps(result,ensure_ascii=False))

if __name__=='__main__': main()
