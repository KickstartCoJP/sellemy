"""BU-002 Purpose staged-production driver; the CEO release gate remains external.

Never writes the deployed DB or production site. Staging runs in a new Git worktree.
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
from purpose_regular_ops_tick import (ROOT, STATE_ROOT, ARTICLE_SOURCE, HIGH_RISK, published_features,
                                      article_fingerprints, rejected_pairs, pending_pairs, atomic)

PROD=Path('/Users/kickstart/sellemy-prod-growth-20261016')
STATES=STATE_ROOT/'data/purpose-regular-ops/production'
SEED=ROOT/'config/purpose_relation_seed.json'
PYTHON=Path('/Users/kickstart/sellemy-growth-runtime/.venv/bin/python')
REPO='KickstartCoJP/sellemy'
VALID_STEPS={'selected','relations_reviewed','editorial_ready','staged','qa_passed','submitted','published_and_verified','needs_revision','failed'}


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
        if state.get('step') in ('submitted','published_and_verified'):
            continue  # CEO review must not block other independent features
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
    atomic(receipt,{'feature_id':fid,'page_sha256':_hash(page),'image_sha256':_hash(image),
                    'passed':True,'qa':qa,'surface':meta.get('surface'),'reverse_links':reverse})
    state.pop('reason',None);state.pop('qa',None)
    state.update(step='qa_passed',rendered_qa=str(receipt),page_sha256=_hash(page),
                 image_sha256=_hash(image))
    return _save(fid,state)


def _commit_staged_feature(fid:str,state:dict,worktree:Path,changed:list[str])->None:
    contract_path=f'change-contracts/{state.get("stage_tag",datetime.now(timezone.utc).strftime("%Y%m%d"))}-purpose-auto-{fid.lower()}.json'
    contract={'schema':'kickstart-change-contract/v1',
              'task_id':'TASK-BU002-PURPOSE-PRODUCTION-IMPLEMENT-20261007-001',
              'instruction_ref':'CEO-CHAT-20261201-PURPOSE-FULL-E2E-REPAIR',
              'instruction':'Produce an independently QA-approved Purpose feature and submit exactly to the unified CEO staging review; no unapproved publication.',
              'implementer':'sellemy-purpose-runtime',
              'canonical_refs':['60 特集構造','CEO 2026-12-01 Purpose completion instruction'],
              'allowed_paths':sorted(changed+[contract_path]),
              'preserved_rules':['Existing published features and SEO pages unchanged except adding approved links',
                                 'No unrelated BU or general runtime modifications',
                                 'CEO staging approval required before publication'],
              'acceptance_tests':['tests/test_purpose_auto_feature_'+fid.lower().replace('ph-','')+'.py']}
    # One feature-specific acceptance test is mandatory before committing anything.
    test_path=contract['acceptance_tests'][0]
    slug=state['editorial']['slug']
    test=("import json,sqlite3,unittest\nfrom pathlib import Path\n"
          "class FeatureTest(unittest.TestCase):\n"
          " def test_exact_feature(self):\n"
          "  root=Path(__file__).resolve().parents[1]\n"
          f"  fid={fid!r};slug={slug!r}\n"
          "  with sqlite3.connect(root/'data/sellemy.db') as c:\n"
          "   n=c.execute('select count(*) from article_feature_relations where feature_id=? and active=1',(fid,)).fetchone()[0]\n"
          "  self.assertGreaterEqual(n,6)\n"
          "  h=(root/'themes'/f'{slug}.html').read_text()\n"
          "  self.assertEqual(h.count('class=\"feature-article-card\"'),n)\n"
          "  self.assertIn(f'https://www.sellemy.jp/themes/{slug}.html',(root/'sitemap.xml').read_text())\n"
          "  self.assertTrue((root/'img/themes'/f'{slug}.png').is_file())\n")
    (worktree/test_path).write_text(test)
    contract['allowed_paths']=sorted(set(contract['allowed_paths']+[test_path]))
    (worktree/contract_path).write_text(json.dumps(contract,ensure_ascii=False,indent=2)+'\n')
    _call('git','add','--',contract_path,test_path,cwd=worktree)
    _call(str(PYTHON),'-m','unittest',test_path.replace('/','.')[:-3],cwd=worktree,timeout=60)
    _call('git','diff','--cached','--check',cwd=worktree)
    _call('git','commit','-m',f'Stage Purpose feature {fid} for CEO review',cwd=worktree,timeout=120)
    _call(str(PYTHON),'ops/change_contract_gate.py','--base','origin/main',
          '--head','HEAD','--destination','refs/heads/pr',cwd=worktree,timeout=90)

def _submit(fid:str,state:dict)->dict:
    worktree=Path(state['worktree']);slug=state['editorial']['slug'];branch=state['branch']
    if _hash(worktree/'themes'/f'{slug}.html')!=state['page_sha256']:
        raise ValueError('QA-approved page bytes changed')
    if not state.get('pr_number'):
        _call('git','add','--','config/purpose_features_seed.json','config/purpose_relation_seed.json',
              'data/sellemy.db','themes','index.html','sitemap.xml','img/themes',
              'article',cwd=worktree,timeout=90)
        changed=_call('git','diff','--cached','--name-only',cwd=worktree).splitlines()
        if not changed:
            # Recovery after a successful commit and interrupted PR creation.
            subject=_call('git','log','-1','--format=%s',cwd=worktree)
            if subject!=f'Stage Purpose feature {fid} for CEO review':
                raise ValueError('staged feature has no changes or recoverable commit')
            _call(str(PYTHON),'ops/change_contract_gate.py','--base','origin/main',
                  '--head','HEAD','--destination','refs/heads/pr',cwd=worktree,timeout=90)
        else:
            _commit_staged_feature(fid,state,worktree,changed)
        _call('git','push','-u','origin',branch,cwd=worktree,timeout=180)
        try:
            pr=json.loads(_call('gh','pr','view',branch,'--repo',REPO,'--json','number,url',cwd=worktree))
        except RuntimeError:
            _call('gh','pr','create','--repo',REPO,'--base','main','--head',branch,
                '--title',f'Purpose feature: {state["editorial"]["title"]} ({fid})',
                '--body',f'Independently reviewed {len(state["accepted_relations"])} article relations; staged HTML/hero/reverse links/SEO. CEO staging approval required.',
                '--label','ceo-staging',cwd=worktree,timeout=120)
            pr=json.loads(_call('gh','pr','view',branch,'--repo',REPO,'--json','number,url',cwd=worktree))
        state['pr_number']=pr['number'];state['pr_url']=pr['url'];state['commit_sha']=_call('git','rev-parse','HEAD',cwd=worktree)
        _save(fid,state)
    # The exact staged PR must pass the existing contract CI before a ready review.
    checks=json.loads(_call('gh','pr','view',str(state['pr_number']),'--repo',REPO,
                            '--json','statusCheckRollup',cwd=worktree)).get('statusCheckRollup') or []
    contract=[check for check in checks if check.get('name')=='change-contract']
    if not contract or any(check.get('conclusion') is None for check in contract):
        return _save(fid,{**state,'step':'qa_passed','ci_status':'pending'})
    if any(check.get('conclusion')!='SUCCESS' for check in contract):
        return _save(fid,{**state,'step':'needs_revision','reason':'change-contract CI failed',
                          'ci_checks':contract,'source_sha':_hash(ARTICLE_SOURCE)})
    # Review must match exact pushed SHA and can be submitted only once.
    submission_id=f'sellemy-purpose-auto-{fid.lower()}-pr{state["pr_number"]}-{state["commit_sha"]}'
    import sys
    sys.path.insert(0,'/Users/kickstart/ai-management-os')
    from ai_management_os.local.ceo_review_producer import publish
    pub=publish(submission_id,scope='BU-002',producer_kind='staging-release',
                promotion_backend='sellemy-github',pr_number=state['pr_number'],
                commit_sha=state['commit_sha'],ready=True,
                title=f'Sellemy特集「{state["editorial"]["title"]}」公開前レビュー',
                summary=f'{len(state["accepted_relations"])}記事を掲載。独立QA合格済み。承認後に既存の公開経路で本番反映。',
                links=[{'label':'完成特集の変更内容・レビュー','url':state['pr_url']}],
                facts=[f'特集ID：{fid}',f'制作記事数：{len(state["accepted_relations"])}',f'独立QA済みHTML SHA256：{state["page_sha256"]}'])
    state.update(step='submitted',submission_id=submission_id,review_id=pub.get('review_id') or 'unified:'+submission_id)
    return _save(fid,state)


def verify_published(fid:str,state:dict)->dict:
    if fid not in published_features():return state
    slug=state['editorial']['slug']
    import sys, urllib.request
    sys.path.insert(0,'/Users/kickstart/ai-management-os')
    from ai_management_os.local.store import DEFAULT_DB_PATH
    from ai_management_os.local.unified_ceo_review import status,read_one
    root=DEFAULT_DB_PATH.parent
    record=status(root,state['review_id']);item=read_one(root,state['review_id'])
    if (record['decision']!='承認' or record['reviewer_role']!='ceo' or not record['reviewer_identity']
        or record['archived'] or item.get('scope')!='BU-002' or item.get('producer_kind')!='staging-release'
        or item.get('pr_number')!=state['pr_number'] or item.get('commit_sha')!=state['commit_sha']):
        raise ValueError('exact authenticated CEO prepublication approval absent')
    pr=json.loads(_call('gh','pr','view',str(state['pr_number']),'--repo',REPO,
                        '--json','state,headRefOid,mergeCommit',cwd=PROD))
    if pr['state']!='MERGED' or pr['headRefOid']!=state['commit_sha'] or not pr.get('mergeCommit'):
        raise ValueError('exact approved PR has not merged')
    url=f'https://www.sellemy.jp/themes/{slug}.html'
    with urllib.request.urlopen(url,timeout=12) as response:
        body=response.read()
        if response.status!=200 or hashlib.sha256(body).hexdigest()!=state['page_sha256']:
            raise ValueError('exact production published page not read back')
    state.update(step='published_and_verified',live_url=url,published_commit=pr['mergeCommit']['oid'],
                 published_verified_at=state.get('published_verified_at') or datetime.now(timezone.utc).isoformat())
    return _save(fid,state)


def _dispatch_samples()->None:
    """Stable completed groups of ten verified features; no publication gate."""
    import importlib.util
    spec=importlib.util.spec_from_file_location('_purpose_postpublish_sampler',PROD/'pipeline/postpublish_ceo_sampling.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    select_reviews=module.select_reviews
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



def tick()->dict:
    STATES.mkdir(parents=True,exist_ok=True)
    with (STATES/'.production.lock').open('a+') as lk:
        fcntl.flock(lk.fileno(),fcntl.LOCK_EX)
        try:return _tick_locked()
        finally:fcntl.flock(lk.fileno(),fcntl.LOCK_UN)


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


def _closed_unapproved_submission(state:dict)->bool:
    # Never infer permission from a closed PR. Only an exact, archived,
    # undecided record and a closed (not merged) PR may be restaged.
    if not all(state.get(k) for k in ('review_id','pr_number','commit_sha')):return False
    import sys
    sys.path.insert(0,'/Users/kickstart/ai-management-os')
    from ai_management_os.local.store import DEFAULT_DB_PATH
    from ai_management_os.local.unified_ceo_review import status,read_one
    root=DEFAULT_DB_PATH.parent
    record=status(root,state['review_id'])
    item=read_one(root,state['review_id'])
    if not record['archived'] or record['decision'] is not None:return False
    if (item.get('scope'),item.get('producer_kind'),item.get('pr_number'),item.get('commit_sha')) != ('BU-002','staging-release',state['pr_number'],state['commit_sha']):
        raise ValueError('archived review identity mismatch')
    pr=json.loads(_call('gh','pr','view',str(state['pr_number']),'--repo',REPO,
                        '--json','state,headRefOid',cwd=PROD))
    return pr['state']=='CLOSED' and pr['headRefOid']==state['commit_sha']


def _tick_locked()->dict:
    try:_dispatch_samples()
    except Exception as exc:print('Purpose postpublish review delivery deferred: '+str(exc)[:300])
    for p in sorted(STATES.glob('PH-*.json')) if STATES.is_dir() else []:
        state=json.loads(p.read_text())
        if state.get('step')=='submitted' and state['feature_id'] in published_features():
            result=verify_published(state['feature_id'],state)
            try:_dispatch_samples()
            except Exception as exc:print('Purpose postpublish review delivery deferred: '+str(exc)[:300])
            return result
    # Feature releases modify the same DB, sitemap and feature index. Never stage
    # another feature against an unmerged baseline while one awaits CEO review.
    pending=[]
    for file in sorted(STATES.glob('PH-*.json')) if STATES.is_dir() else []:
        prior=json.loads(file.read_text())
        if prior.get('step')=='submitted' and prior.get('feature_id') not in published_features():
            if _closed_unapproved_submission(prior):
                # An archived review cannot be approved. Rebuild against the
                # current main; keep all prior QA receipts as history only.
                restored=_fresh_stage(prior['feature_id'],prior)
                fid=prior['feature_id']
                staged=_stage(fid,restored)
                qa=_qa_staged(fid,staged)
                return _submit(fid,qa) if qa['step']=='qa_passed' else qa
            pending.append({'feature_id':prior['feature_id'],'pr_number':prior.get('pr_number')})
    if pending:
        return {'status':'awaiting_prior_ceo_feature_release','pending_reviews':pending}
    articles=_articles()
    fid,seed_rows=choose_feature(articles)
    if not fid:return {'status':'no_ready_feature','production_features':len(published_features())}
    state=_load(fid)
    if fid in published_features() and state.get('editorial'):return verify_published(fid,state)
    if state['step']=='submitted':return {'status':'awaiting_authenticated_ceo_review',**state}
    if state['step']=='selected':state=_review_relations(fid,seed_rows,state,articles)
    if state['step']=='relations_reviewed':state=_editorial(fid,state,articles)
    if state['step']=='editorial_ready':state=_stage(fid,state)
    if state['step']=='staged':state=_qa_staged(fid,state)
    if state['step']=='qa_passed':state=_submit(fid,state)
    return state
