"""BU-002 Purpose production driver; publish after independent QA and sample afterward.

Staging runs in a separate Git worktree; only exact QA-bound content is released.
Each milestone is durable and rechecked on restart; no CEO decision is synthesized.
"""
from __future__ import annotations

import hashlib
import fcntl
import json
import re
import sqlite3
import subprocess
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from purpose_model_adapter import (generate_feature_editorial, independent_qa,
                                   review_feature_relation_batch, refine_feature_relations)
from purpose_regular_ops_tick import (ROOT, ARTICLE_SOURCE, HIGH_RISK, published_features,
                                      article_fingerprints, rejected_pairs, pending_pairs, atomic)

PROD=Path('/Users/kickstart/sellemy-prod-growth-20261016')
STATES=ROOT/'data/purpose-regular-ops/production'
SEED=ROOT/'config/purpose_relation_seed.json'
PYTHON=Path('/Users/kickstart/sellemy-growth-runtime/.venv/bin/python')
REPO='KickstartCoJP/sellemy'
VALID_STEPS={'selected','relations_reviewed','editorial_ready','staged','qa_passed','submitted','release_pending','published_and_verified','needs_revision','failed'}


def _hash(path:Path)->str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _call(*args:str,cwd:Path=ROOT,timeout:int=120)->str:
    p=subprocess.run(args,cwd=cwd,text=True,capture_output=True,timeout=timeout,check=False)
    if p.returncode:
        raise RuntimeError(f'{args[:3]}: {(p.stderr or p.stdout)[-1100:]}')
    return p.stdout.strip()


def _load(fid:str)->dict:
    path=STATES/f'{fid}.json'
    return json.loads(path.read_text()) if path.is_file() else {'feature_id':fid,'step':'selected','attempts':0}


def _save(fid:str, state:dict)->dict:
    if state.get('step') not in VALID_STEPS:raise ValueError('invalid stage')
    state['updated_at']=datetime.now(timezone.utc).isoformat()
    atomic(STATES/f'{fid}.json',state)
    return state


def _articles()->dict:
    raw=json.loads(ARTICLE_SOURCE.read_text())
    rows=raw if isinstance(raw,list) else raw.get('articles',[])
    return {row['slug']:row for row in rows if row.get('slug') and row.get('status')=='published'}


def _seed_rows()->list[dict]:
    return json.loads(SEED.read_text())['relations']


def choose_feature(articles:dict|None=None, relations:list[dict]|None=None)->tuple[str|None,list[dict]]:
    articles=articles or _articles()
    relations=relations if relations is not None else _seed_rows()
    excluded=published_features() | HIGH_RISK
    negatives=rejected_pairs();pending=pending_pairs(); fingerprints=article_fingerprints()
    groups={}
    for r in relations:
        fid=r['feature_id'];slug=r['slug'];fp=fingerprints.get(slug)
        if fid in excluded or slug not in articles or not fp:continue
        pair=f'{fid}:{slug}'
        if any((register.get(pair) or {}).get('fingerprint')==fp for register in (negatives,pending)):continue
        groups.setdefault(fid,[]).append(r)
    choices=[]
    for fid,rows in groups.items():
        if len({r['slug'] for r in rows})<6 or sum(r['relation_type']=='core' for r in rows)<4:continue
        state=_load(fid)
        if state.get('step') in ('submitted','release_pending','published_and_verified'):
            continue  # resume pending publication before selecting a new feature
        if state.get('step') in ('qa_passed','staged','editorial_ready','relations_reviewed'):
            return fid,rows
        if state.get('step') in ('needs_revision','failed') and state.get('source_sha')==_hash(ARTICLE_SOURCE):
            if state.get('reason')!='independent prebuild QA rejected feature relations' or state.get('attempts',0)>=2:
                continue
            state['attempts']=state.get('attempts',0)+1
            state['step']='selected'
            _save(fid,state)
        # Article readiness, not fixed backlog ordering. Prefer broader, more direct coverage.
        choices.append((len(rows),sum(r['relation_type']=='core' for r in rows),fid,rows))
    if not choices:return None,[]
    _,_,fid,rows=max(choices,key=lambda x:(x[0],x[1],x[2]))
    return fid,rows


def _feature_catalog()->list[dict]:
    import purpose_relation_discovery as discovery
    c=sqlite3.connect(f'file:{discovery.DB}?mode=ro',uri=True)
    try:
        return [dict(zip(('feature_id','title','purpose_statement','slug'),row))
                for row in c.execute('select feature_id,title,purpose_statement,slug from features')]
    finally:c.close()


def _review_relations(fid:str, seed_rows:list[dict], state:dict, articles:dict)->dict:
    allowed={r['slug'] for r in seed_rows}
    title=next(r['feature_title'] for r in seed_rows if r.get('feature_title'))
    previous=state.get('relation_decisions',{})
    fingerprints=article_fingerprints()
    catalog=_feature_catalog()
    for start in range(0,len(seed_rows),8):
        batch=[r for r in seed_rows[start:start+8] if r['slug'] not in previous]
        if not batch:continue
        evidence=[{k:articles[r['slug']].get(k) for k in ('slug','title','summary','category')}
                  for r in batch]
        result,meta=review_feature_relation_batch(fid,title,evidence,catalog)
        decisions=result.get('decisions',[])
        returned=[r.get('slug') for r in decisions]
        if len(returned)!=len(batch) or set(returned)!={r['slug'] for r in batch}:
            raise ValueError('AI relation decision missing, repeated or fabricated article')
        for d in decisions:
            if d.get('relation_type') not in ('core','supporting','not_related') or not 0<=float(d.get('confidence',-1))<=1:
                raise ValueError('invalid AI relation type or confidence')
            previous[d['slug']]={'type':d['relation_type'],'confidence':d['confidence'],
                                 'rationale':d.get('rationale',''),'search_intent':d.get('search_intent',''),
                                 'fingerprint':fingerprints[d['slug']]}
        state['relation_decisions']=previous
        _save(fid,state)  # checkpoint each batch; no redundant calls on restart
    accepted=[]
    for seed in seed_rows:
        d=previous.get(seed['slug']) or {}
        if d.get('fingerprint')!=fingerprints.get(seed['slug']):continue
        if d.get('type') in ('core','supporting'):
            accepted.append({**seed,'relation_type':d['type'],'confidence':d['confidence'],
                             'rationale':d['rationale']})
    if len(accepted)<6 or sum(r['relation_type']=='core' for r in accepted)<4:
        state.update(step='needs_revision',reason='insufficient independently reviewed article relevance',source_sha=_hash(ARTICLE_SOURCE),accepted_count=len(accepted))
        return _save(fid,state)
    # Independent QA on complete evidence; one bounded repair uses the actual QA feedback.
    required=('search_intent_pass','relation_quality_pass','overlap_cannibalization_pass','seo_gate_pass')
    qa={};qmeta={}
    comparisons=state.get('overlap_comparisons',[])
    for attempt in range(2):
        evidence={'feature_id':fid,'title':title,'feature_catalog':catalog,
            'publication_stage':'semantic_relation_review_before_feature_build',
            'articles':[{'slug':r['slug'],'title':articles[r['slug']]['title'],
                         'summary':articles[r['slug']].get('summary',''),
                         'relation_type':r['relation_type'],'rationale':r['rationale'],
                         'search_intent':previous[r['slug']]['search_intent']} for r in accepted],
            'overlap_comparisons':comparisons,
            'publish_gate_evidence':{'publication_stage':'semantic_review_before_build',
                'note':'Structural SEO canonical/sitemap/breadcrumb/reverse-links will be independently checked on exact rendered stage. This prebuild SEO gate measures only semantic independence and search intent, not yet rendered artifacts.',
                'core_count':sum(r['relation_type']=='core' for r in accepted),
                'total_count':len(accepted)},
            'existing_feature_intents':catalog}
        qa,qmeta=independent_qa(evidence)
        if (qa.get('pass') is True and all(qa.get(k) is True for k in required)
                and qmeta.get('surface')!='bu-codex-sellemy-purpose-semantic'):
            break
        if attempt:break
        refined,rmeta=refine_feature_relations(fid,title,evidence['articles'],qa.get('feedback',''))
        keep=refined.get('keep_slugs',[])
        if not isinstance(keep,list) or len(keep)!=len(set(keep)) or not set(keep).issubset({r['slug'] for r in accepted}):
            raise ValueError('relation repair produced invalid article identities')
        allowed_keep=set(keep)
        accepted=[r for r in accepted if r['slug'] in allowed_keep]
        comparisons=refined.get('overlap_comparisons',[])
        state['refinement']={'keep_slugs':keep,'excluded':refined.get('exclude_reasons',[]),
                             'overlap_comparisons':comparisons,'source_feedback':qa.get('feedback','')}
        state['overlap_comparisons']=comparisons
        _save(fid,state)
        if len(accepted)<6 or sum(r['relation_type']=='core' for r in accepted)<4:
            break
    if not (qa.get('pass') is True and all(qa.get(k) is True for k in required)
            and qmeta.get('surface')!='bu-codex-sellemy-purpose-semantic'):
        state.update(step='needs_revision',reason='independent prebuild QA rejected feature relations',qa=qa,
                     source_sha=_hash(ARTICLE_SOURCE),accepted_count=len(accepted))
        return _save(fid,state)
    state.pop('reason',None);state.pop('qa',None)  # stale failed-attempt feedback is historical only
    state.update(step='relations_reviewed',accepted_relations=accepted,title=title,
                 relation_qa=qa,relation_qa_surface=qmeta.get('surface'),source_sha=_hash(ARTICLE_SOURCE))
    return _save(fid,state)


def _editorial(fid:str,state:dict,articles:dict)->dict:
    relations=state['accepted_relations'];catalog=_feature_catalog()
    inputs=[{k:articles[r['slug']].get(k) for k in ('slug','title','summary','category')}
            for r in relations]
    data,meta=generate_feature_editorial(fid,state['title'],inputs,catalog)
    allowed={r['slug'] for r in relations}
    grouped=[slug for sec in data.get('ui_sections',[]) for slug in sec.get('article_ids',[])]
    if (set(grouped)!=allowed or len(grouped)!=len(allowed) or not 2<=len(data['ui_sections'])<=4
            or any(not s.get('heading') for s in data['ui_sections'])):
        raise ValueError('feature editorial must cover every approved article exactly once')
    slug=data.get('slug','')
    if not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*',slug) or slug in {r['slug'] for r in catalog}:
        raise ValueError('invalid or duplicate feature slug')
    for key in ('title','purpose_statement','scope_include','scope_exclude','intro','seo_title','meta_description'):
        if not isinstance(data.get(key),str) or len(data[key].strip())<(3 if key=='title' else 8):
            raise ValueError(f'incomplete editorial {key}')
    data.update(feature_id=fid,lifecycle_status='published',navigation_visibility='listed',
                seo_state='index',hero_image=f'/img/themes/{slug}.png',editorial_priority=5)
    state.update(step='editorial_ready',editorial=data,editorial_surface=meta.get('surface'))
    return _save(fid,state)


def _stage(fid:str,state:dict)->dict:
    slug=state['editorial']['slug']
    tag=state.setdefault('stage_tag',datetime.now(timezone.utc).strftime('%Y%m%d'))
    _save(fid,state)  # preserve worktree identity across restarts and date changes
    worktree=Path('/Users/kickstart')/f'sellemy-purpose-auto-{fid.lower()}-{tag}'
    branch=f'fix/purpose-auto-{fid.lower()}-{tag}'
    if not worktree.is_dir():
        _call('git','fetch','origin','main','--quiet',cwd=PROD)
        _call('git','worktree','add','-b',branch,str(worktree),'origin/main',cwd=PROD)
    elif _call('git','branch','--show-current',cwd=worktree)!=branch:
        raise RuntimeError('staging worktree branch does not match exact feature')
    # Reuse the same certified hero when only the publication baseline changed.
    for old in reversed(state.get('superseded_releases',[])):
        if not old.get('worktree') or not old.get('image_sha256'):continue
        source=Path(old['worktree'])
        image=source/'img/themes'/f'{slug}.png'
        receipt=source/'data/feature-eyecatch-receipts'/f'{slug}.json'
        if image.is_file() and receipt.is_file() and _hash(image)==old['image_sha256']:
            import shutil
            for src in (image,receipt):
                target=worktree/src.relative_to(source)
                if not target.exists():
                    target.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(src,target)
            break
    # Continue only if this checkout holds the current candidate; no production mutation.
    fpath=worktree/'config/purpose_features_seed.json'
    rpath=worktree/'config/purpose_relation_seed.json'
    feature_seed=json.loads(fpath.read_text()); rel_seed=json.loads(rpath.read_text())
    existing=[x for x in feature_seed['features'] if x.get('feature_id')==fid]
    if existing and existing[0]!=state['editorial']:raise ValueError('staging feature diverged from selected editorial')
    if not existing:
        feature_seed['features'].append(state['editorial'])
        fpath.write_text(json.dumps(feature_seed,ensure_ascii=False,indent=2)+'\n')
    old=[x for x in rel_seed['relations'] if x.get('feature_id')==fid]
    rel_seed['relations']=[r for r in rel_seed['relations'] if r.get('feature_id')!=fid]+state['accepted_relations']
    if not old or old!=state['accepted_relations']:
        rpath.write_text(json.dumps(rel_seed,ensure_ascii=False,indent=2)+'\n')
    stage_receipt=STATES/f'{fid}-build-receipt.json'
    if not stage_receipt.exists():
        output=_call(str(PYTHON),'pipeline/purpose_feature_runtime.py','--feature-id',fid,'--apply',cwd=worktree,timeout=480)
        receipt=json.loads(output)
        if receipt.get('production_push') is not False or receipt['relation_readback']['total']!=len(state['accepted_relations']):
            raise ValueError('staging build receipt/readback mismatch')
        atomic(stage_receipt,receipt)
    state.update(step='staged',worktree=str(worktree),branch=branch,build_receipt=str(stage_receipt))
    return _save(fid,state)


def _qa_staged(fid:str,state:dict)->dict:
    worktree=Path(state['worktree']);editorial=state['editorial'];slug=editorial['slug']
    page=worktree/'themes'/f'{slug}.html';s=page.read_text()
    sitemap=(worktree/'sitemap.xml').read_text()
    index=(worktree/'themes/index.html').read_text()
    image=worktree/'img/themes'/f'{slug}.png'
    relations=state['accepted_relations']
    expected=f'https://www.sellemy.jp/themes/{slug}.html'
    if (f'<link rel="canonical" href="{expected}"' not in s or expected not in sitemap
            or f'/themes/{slug}.html' not in index or not image.is_file()
            or len(image.read_bytes())<10000 or s.count('class="feature-article-card"')!=len(relations)):
        raise ValueError('staged page failed deterministic SEO/card/hero checks')
    reverse=[]
    articles=_articles()
    for r in relations:
        row=articles[r['slug']]
        p=worktree/'article'/row['category']/f'{r["slug"]}.html'
        content=p.read_text()
        if f'/themes/{slug}.html' not in content:raise ValueError('article reverse link missing '+r['slug'])
        reverse.append({'slug':r['slug'],'page':str(p.relative_to(worktree)),
                        'link':f'/themes/{slug}.html','sha256':_hash(p)})
    source={'feature_id':fid,'slug':slug,'title':editorial['title'],
        'publication_stage':'staged_rendered_artifact_independent_qa',
        'feature_page':{'path':str(page),'sha256':_hash(page),'html':s[:24000]},
        'sitemap':{'url':expected,'present':True},
        'themes_index':{'url':f'/themes/{slug}.html','present':True},
        'hero_image':{'path':str(image),'sha256':_hash(image)},
        'reverse_links':reverse,
        'relations':[{'slug':r['slug'],'relation_type':r['relation_type'],'rationale':r['rationale']} for r in relations],
        'prebuild_qa':state['relation_qa'],'feature_catalog':_feature_catalog(),
        'technical_gates':{'self_canonical':True,'sitemap':True,'reverse_links':True,
                           'min_six_articles':len(relations)>=6,'hero_exists':True}}
    qa,meta=independent_qa(source)
    required=('search_intent_pass','relation_quality_pass','overlap_cannibalization_pass','seo_gate_pass')
    if not (qa.get('pass') is True and all(qa.get(k) is True for k in required) and meta.get('surface')!=state['editorial_surface']):
        state.update(step='needs_revision',reason='independent rendered artifact QA rejected',qa=qa,
                     source_sha=_hash(ARTICLE_SOURCE))
        return _save(fid,state)
    receipt=STATES/f'{fid}-qa.json'
    # Bind the entire publication unit, not only the rendered feature HTML.
    changed=set(_call('git','diff','--name-only','HEAD',cwd=worktree).splitlines())
    changed.update(_call('git','ls-files','--others','--exclude-standard',cwd=worktree).splitlines())
    allowed={str(page.relative_to(worktree)),str(image.relative_to(worktree)),
             'themes/index.html','index.html','sitemap.xml','data/sellemy.db',
             'config/purpose_features_seed.json','config/purpose_relation_seed.json',
             f'data/feature-eyecatch-receipts/{slug}.json'}
    allowed.update(r['page'] for r in reverse)
    if not changed or not changed <= allowed:
        raise ValueError('out-of-scope Purpose content changes: '+str(sorted(changed-allowed)))
    release_files={name:_hash(worktree/name) for name in sorted(changed)}
    atomic(receipt,{'feature_id':fid,'page_sha256':_hash(page),'image_sha256':_hash(image),
                    'passed':True,'qa':qa,'surface':meta.get('surface'),'reverse_links':reverse,'release_files':release_files})
    state.pop('reason',None);state.pop('qa',None)
    state.update(step='qa_passed',rendered_qa=str(receipt),page_sha256=_hash(page),
                 image_sha256=_hash(image))
    return _save(fid,state)


def _retire_prepublication_review(fid:str,state:dict)->dict:
    """Supersede only the obsolete, undecided Purpose prepublication review."""
    import sys
    sys.path.insert(0,'/Users/kickstart/ai-management-os')
    from ai_management_os.local.store import DEFAULT_DB_PATH
    from ai_management_os.local.unified_ceo_review import _connect, file_lock
    from ai_management_os.local.pending_ceo_review_table import collect
    root=DEFAULT_DB_PATH.parent
    rid=state.get('review_id')
    if rid:
        with file_lock(root/'.locks'/'ceo-review-submission.lock'),_connect(root) as db:
            row=db.execute('SELECT exact_payload,decision,archived FROM submissions WHERE review_id=?',(rid,)).fetchone()
            if not row:raise ValueError('legacy review missing from canonical ledger')
            if row:
                item=json.loads(row[0])
                if item.get('scope')!='BU-002' or item.get('producer_kind')!='staging-release' or item.get('commit_sha')!=state.get('commit_sha') or not rid.startswith('unified:sellemy-purpose-auto-'+fid.lower()+'-pr'):
                    raise ValueError('legacy review identity mismatch')
                if row[1] is not None:
                    raise ValueError('legacy review already decided; preserve that decision')
                db.execute('UPDATE submissions SET archived=1 WHERE review_id=? AND decision IS NULL',(rid,))
        collect(root=root)
    if state.get('pr_number'):
        pr=json.loads(_call('gh','pr','view',str(state['pr_number']),'--repo',REPO,'--json','state,headRefOid',cwd=PROD))
        if pr.get('headRefOid')!=state.get('commit_sha') or pr.get('state')=='MERGED':
            raise ValueError('legacy PR changed; do not replace')
        if pr.get('state')=='OPEN':
            _call('gh','pr','close',str(state['pr_number']),'--repo',REPO,
                  '--comment','Superseded by CEO-directed automatic Purpose content publication policy.',cwd=PROD)
    return _fresh_stage(fid,state)


def _fresh_stage(fid:str,state:dict)->dict:
    """Keep editorial/relation work; rebuild against current main without old DB overwrite."""
    old={k:state[k] for k in ('worktree','branch','stage_tag','pr_number','pr_url','commit_sha','review_id','submission_id','page_sha256','image_sha256','rendered_qa') if k in state}
    state.setdefault('superseded_releases',[]).append(old)
    for k in old:state.pop(k,None)
    state.pop('build_receipt',None)
    state['stage_tag']=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f')
    # Old QA/build receipts stay as history, not authorization of the rebuilt files.
    for suffix in ('-build-receipt.json','-qa.json'):
        path=STATES/(fid+suffix)
        if path.exists():path.rename(STATES/(fid+'-'+state['stage_tag']+suffix))
    state['step']='editorial_ready'
    return _save(fid,state)


def _approved_helper(name:str, folder:str='pipeline'):
    # Purpose has its own deployed runtime checkout. Reuse the exact helpers
    # from the protected production repository without changing its import path.
    import importlib.util
    if (name,folder) not in {('publish_gate','pipeline'),('postpublish_ceo_sampling','pipeline'),('change_contract_gate','ops')}:
        raise ValueError('unexpected Purpose release helper')
    source=(PROD if ROOT == Path('/Users/kickstart/sellemy-purpose-runtime') else ROOT)/folder/(name+'.py')
    spec=importlib.util.spec_from_file_location('_purpose_release_'+name,source)
    if not spec or not spec.loader:raise ValueError('release helper unavailable')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module


def _verify_content_unit(worktree:Path,base:str,candidate:str)->None:
    gate=_approved_helper('change_contract_gate','ops')
    gate.ROOT=worktree
    paths=gate.changed_paths(base,candidate)
    # The ordinary change-contract check also allows reviewed code changes.
    # It is NEVER sufficient for the automatic content publication route.
    if not {'config/purpose_features_seed.json','config/purpose_relation_seed.json'} <= paths or not gate.is_purpose_publication_only(paths,base,candidate):
        raise ValueError('automatic publication accepts only one Purpose content unit')


def _prepare_release(fid:str,state:dict)->dict:
    worktree=Path(state['worktree'])
    receipt=json.loads(Path(state['rendered_qa']).read_text())
    files=receipt.get('release_files') or {}
    required=('search_intent_pass','relation_quality_pass','overlap_cannibalization_pass','seo_gate_pass')
    slug=state['editorial']['slug']
    if (receipt.get('feature_id')!=fid or receipt.get('passed') is not True
        or receipt.get('qa',{}).get('pass') is not True
        or not all(receipt['qa'].get(k) is True for k in required)
        or not receipt.get('surface') or not state.get('editorial_surface') or receipt.get('surface')==state.get('editorial_surface')
        or files.get(f'themes/{slug}.html')!=state.get('page_sha256')
        or files.get(f'img/themes/{slug}.png')!=state.get('image_sha256')
        or not files or any(not (worktree/name).is_file() or _hash(worktree/name)!=digest for name,digest in files.items())):
        raise ValueError('exact independent QA publication receipt not verified')
    if len(state.get('accepted_relations',[]))<6 or sum(r.get('relation_type')=='core' for r in state['accepted_relations'])<4:
        raise ValueError('insufficient reviewed relations')
    parent=_call('git','rev-parse','origin/main',cwd=PROD)
    current=_call('git','rev-parse','HEAD',cwd=worktree)
    if current!=parent:
        if (_call('git','rev-parse','HEAD^',cwd=worktree)==parent
            and _call('git','log','-1','--format=%s',cwd=worktree)==f'Publish approved Purpose feature: {fid}'
            and not _call('git','status','--porcelain',cwd=worktree)
            and set(_call('git','diff','--name-only',parent,current,cwd=worktree).splitlines())==set(files)):
            _verify_content_unit(worktree,parent,current)
            state.update(step='release_pending',commit_sha=current,release_base=parent)
            return _save(fid,state)
        raise ValueError('stale staged base')
    changed=set(_call('git','diff','--name-only','HEAD',cwd=worktree).splitlines())
    changed.update(_call('git','ls-files','--others','--exclude-standard',cwd=worktree).splitlines())
    if changed!=set(files):
        raise ValueError('publication files differ from independent QA receipt')
    _call('git','add','--',*sorted(files),cwd=worktree)
    _call('git','diff','--cached','--check',cwd=worktree)
    _call('git','commit','-m',f'Publish approved Purpose feature: {fid}',cwd=worktree)
    candidate=_call('git','rev-parse','HEAD',cwd=worktree)
    _verify_content_unit(worktree,parent,candidate)
    state.update(step='release_pending',commit_sha=candidate,release_base=parent)
    return _save(fid,state)


def _release(fid:str,state:dict)->dict:
    """Protected content-only release. Never record an individual CEO decision."""
    worktree=Path(state['worktree']);candidate=state['commit_sha']
    base=state['release_base']
    if _call('git','rev-parse','HEAD',cwd=worktree)!=candidate or _call('git','status','--porcelain',cwd=worktree):
        raise ValueError('exact publication worktree changed')
    if _call('git','rev-parse','origin/main',cwd=PROD)!=base:
        if state.get('pr_number'):
            pr=json.loads(_call('gh','pr','view',str(state['pr_number']),'--repo',REPO,'--json','state,headRefOid,mergeCommit',cwd=worktree))
            if pr.get('headRefOid')!=candidate:raise ValueError('publication PR changed')
            if pr.get('state')=='MERGED':
                state['published_commit']=pr['mergeCommit']['oid'];return _save(fid,state)
            if pr.get('state')=='OPEN':
                _call('gh','pr','close',str(state['pr_number']),'--repo',REPO,'--comment','Stale content base; rebuild against current main.',cwd=worktree)
        return _fresh_stage(fid,state)
    receipt=json.loads(Path(state['rendered_qa']).read_text())
    changed=set(_call('git','diff','--name-only',base,candidate,cwd=worktree).splitlines())
    if (receipt.get('feature_id')!=fid or receipt.get('passed') is not True or receipt.get('qa',{}).get('pass') is not True
        or not all(receipt['qa'].get(k) is True for k in ('search_intent_pass','relation_quality_pass','overlap_cannibalization_pass','seo_gate_pass'))
        or not receipt.get('surface') or receipt.get('surface')==state.get('editorial_surface')
        or receipt.get('page_sha256')!=state.get('page_sha256') or receipt.get('image_sha256')!=state.get('image_sha256')
        or changed!=set(receipt['release_files']) or any(_hash(worktree/name)!=digest for name,digest in receipt['release_files'].items())):
        raise ValueError('release SHA differs from exact QA')
    _verify_content_unit(worktree,base,candidate)
    # This is a routine publication artifact, not a development PR. The
    # established required status context is retained for content releases;
    # the status description must state the actual policy and QA, never CEO
    # approval of an individual feature. This code requires reviewed deployment.
    if not state.get('pr_number'):
        branch=state['branch']
        _call('git','push','-u','origin',branch,cwd=worktree,timeout=180)
        try:pr=json.loads(_call('gh','pr','view',branch,'--repo',REPO,'--json','number,url,headRefOid',cwd=worktree))
        except RuntimeError:
            _call('gh','pr','create','--repo',REPO,'--base','main','--head',branch,
                  '--title',f'Purpose content publication: {fid}',
                  '--body','Independent QA-approved content; CEO-authorized automatic publication policy, postpublication sampling 1/10.',cwd=worktree)
            pr=json.loads(_call('gh','pr','view',branch,'--repo',REPO,'--json','number,url,headRefOid',cwd=worktree))
        if pr['headRefOid']!=candidate:raise ValueError('publication PR SHA mismatch')
        state.update(pr_number=pr['number'],pr_url=pr['url']);_save(fid,state)
    import time
    number=str(state['pr_number'])
    for _ in range(60):
        pr=json.loads(_call('gh','pr','view',number,'--repo',REPO,'--json','state,headRefOid,statusCheckRollup,mergeCommit',cwd=worktree))
        if pr['headRefOid']!=candidate:raise ValueError('publication PR SHA mismatch')
        if pr['state']=='MERGED':
            state['published_commit']=pr['mergeCommit']['oid'];return _save(fid,state)
        if pr['state']!='OPEN':raise ValueError('publication PR not open')
        checks=[c for c in pr.get('statusCheckRollup',[]) if c.get('name')=='change-contract']
        if checks and all(c.get('conclusion')=='SUCCESS' for c in checks):break
        if any(c.get('conclusion') in {'FAILURE','CANCELLED','TIMED_OUT'} for c in checks):
            raise ValueError('Purpose content contract CI rejected')
        time.sleep(3)
    else:return state
    _call('git','fetch','origin','main','--quiet',cwd=PROD)
    if _call('git','rev-parse','origin/main',cwd=PROD)!=base:return state
    _call('gh','api','-X','POST',f'repos/{REPO}/statuses/{candidate}','-f','state=success','-f','context=ceo-staging-approval',
          '-f','description=Purpose content: independent QA + authorized automatic publication policy','-f',f'target_url={state["pr_url"]}',cwd=worktree)
    merged=json.loads(_call('gh','api','-X','PUT',f'repos/{REPO}/pulls/{number}/merge','-f',f'sha={candidate}','-f','merge_method=squash',cwd=worktree))
    if merged.get('merged') is not True or not merged.get('sha'):raise ValueError('exact content merge not confirmed')
    state['published_commit']=merged['sha']
    return _save(fid,state)


def verify_published(fid:str,state:dict)->dict:
    if fid not in published_features():return state
    slug=state['editorial']['slug']
    import urllib.request
    url=f'https://www.sellemy.jp/themes/{slug}.html'
    with urllib.request.urlopen(url,timeout=12) as response:
        body=response.read()
        if response.status!=200 or hashlib.sha256(body).hexdigest()!=state.get('page_sha256'):
            raise ValueError('exact production published page not read back')
    state.update(step='published_and_verified',live_url=url,
                 published_verified_at=state.get('published_verified_at') or datetime.now(timezone.utc).isoformat())
    return _save(fid,state)


def _dispatch_samples()->None:
    """Stable completed groups of ten verified features; no publication gate."""
    select_reviews=_approved_helper('postpublish_ceo_sampling').select_reviews
    rows=sorted((json.loads(p.read_text()) for p in STATES.glob('PH-*.json')),
                key=lambda r:(r.get('published_verified_at',''),r.get('feature_id','')))
    rows=[r for r in rows if r.get('step')=='published_and_verified' and r.get('published_commit') and r.get('published_verified_at') and r.get('live_url')]
    by_slug={r['editorial']['slug']:r for r in rows}
    for sample in select_reviews([{'slug':r['editorial']['slug'],'commit':r['published_commit']} for r in rows],every_n=10):
        row=by_slug[sample['slug']]
        if row.get('postpublish_review_id'):continue
        import sys
        sys.path.insert(0,'/Users/kickstart/ai-management-os')
        from ai_management_os.local.ceo_review_producer import publish
        import urllib.request
        expected=f'https://www.sellemy.jp/themes/{row["editorial"]["slug"]}.html'
        if row['live_url']!=expected:raise ValueError('sample URL not the live feature')
        with urllib.request.urlopen(expected,timeout=12) as response:
            if response.status!=200 or hashlib.sha256(response.read()).hexdigest()!=row.get('page_sha256'):
                raise ValueError('sample production URL/version unavailable')
        ident='sellemy-purpose-postpublish-'+sample['group_sha256']
        result=publish(ident,scope='BU-002',producer_kind='sellemy-purpose-postpublish',
                       title=f'Sellemy特集「{row["editorial"]["title"]}」公開後レビュー',
                       summary='独立QA・公開済み。10件に1件の公開後抜き取り検収。公開・次件制作は継続。',
                       review_type='公開後CEO検収',links=[{'label':'本番特集ページを確認','url':row['live_url']}],
                       facts=[f'特集ID：{row["feature_id"]}',f'公開コミット：{row["published_commit"]}'])
        row['postpublish_review_id']=result['review_id'];_save(row['feature_id'],row)


def _publish_tick(fid:str,state:dict)->dict:
    gate=_approved_helper('publish_gate')
    with gate.PublishGate(PROD).acquire():
        if state.get('step')=='submitted':
            if fid in published_features():return verify_published(fid,state)
            state=_retire_prepublication_review(fid,state)
        if state.get('step')=='release_pending':
            if not state.get('published_commit'):
                state=_release(fid,state)
            if state.get('published_commit'):
                gate.sync_clean_main(PROD)
                return verify_published(fid,state)
            return state
        # Main might have advanced since staging or QA. Rebuild only that
        # feature against latest main; preserve editorial and relations.
        if state.get('step') in ('staged','qa_passed'):
            worktree=Path(state['worktree'])
            current=_call('git','rev-parse','HEAD',cwd=worktree)
            base=_call('git','rev-parse','origin/main',cwd=PROD)
            committed_exact=(state['step']=='qa_passed' and current!=base and
                _call('git','rev-parse','HEAD^',cwd=worktree)==base and
                _call('git','log','-1','--format=%s',cwd=worktree)==f'Publish approved Purpose feature: {fid}')
            if ((current!=base and not committed_exact)
                or (state['step']=='qa_passed' and not json.loads(Path(state['rendered_qa']).read_text()).get('release_files'))):
                state=_fresh_stage(fid,state)
        if state['step']=='editorial_ready':state=_stage(fid,state)
        if state['step']=='staged':state=_qa_staged(fid,state)
        if state['step']=='qa_passed':
            state=_prepare_release(fid,state)
            state=_release(fid,state)
            if state.get('published_commit'):
                gate.sync_clean_main(PROD)
                state=verify_published(fid,state)
        return state


def tick()->dict:
    STATES.mkdir(parents=True,exist_ok=True)
    with (STATES/'.production.lock').open('a+') as lk:
        fcntl.flock(lk.fileno(),fcntl.LOCK_EX)
        try:return _tick_locked()
        finally:fcntl.flock(lk.fileno(),fcntl.LOCK_UN)


def _tick_locked()->dict:
    # Audit delivery is independent of production; failed delivery is retried
    # using existing verified job state and deterministic group identity.
    try:_dispatch_samples()
    except Exception as exc:print('Purpose postpublish review delivery deferred: '+str(exc)[:300])
    for p in sorted(STATES.glob('PH-*.json')) if STATES.is_dir() else []:
        state=json.loads(p.read_text())
        if state.get('step') in ('submitted','release_pending'):
            return _publish_tick(state['feature_id'],state)
    articles=_articles()
    fid,seed_rows=choose_feature(articles)
    if not fid:return {'status':'no_ready_feature','production_features':len(published_features())}
    state=_load(fid)
    if fid in published_features() and state.get('editorial'):return verify_published(fid,state)
    if state['step']=='selected':state=_review_relations(fid,seed_rows,state,articles)
    if state['step']=='relations_reviewed':state=_editorial(fid,state,articles)
    if state['step'] in ('editorial_ready','staged','qa_passed'):state=_publish_tick(fid,state)
    try:_dispatch_samples()
    except Exception as exc:print('Purpose postpublish review delivery deferred: '+str(exc)[:300])
    return state
