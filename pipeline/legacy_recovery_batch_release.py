"""Explicit, one-off batching of already approved legacy repairs. No scheduler."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
from pathlib import Path

import growth_recovery as jobs
from comparison_acceptance import digest, evidence_content
from publish_gate import PublishGate
from unified_article_review import _registry, publication_review

ROOT = Path(__file__).resolve().parents[1]
OPERATOR_TREE = Path.home() / 'coo-work' / 'tasks'
PROD_TREE = Path.home() / 'sellemy-prod-growth-20261016'
CONTRACT = 'change-contracts/bu002-legacy-recovery-batch-once-20261205.json'
TEST = 'tests/test_legacy_recovery_batch_release.py'
SCRIPT = 'pipeline/legacy_recovery_batch_release.py'
MAX = 8
SHA = re.compile(r'[0-9a-f]{40}')
SLUG = re.compile(r'[a-z0-9]+(?:-[a-z0-9]+)*')


def _git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT, text=True).strip()


def _json(path, obj):
    target = ROOT / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=2) + '\n')


def _file_hash(path):
    return hashlib.sha256((ROOT / path).read_bytes()).hexdigest()


def _inputs(slug, pinned):
    from publish_payload import require_update_identity

    j = jobs.load_job(slug)
    if (j.get('source'), j.get('current_stage'), j.get('status')) != ('legacy_repair','PUBLISH_PENDING','ACTIVE'):
        raise ValueError(f'{slug}: not an active, approved legacy republication')
    if not j.get('published_commit') or j.get('review_id') != pinned.get('review_id'):
        raise ValueError(f'{slug}: changed review or no existing publication')
    p = jobs.read_artifact(slug, 'payload.json')
    e = jobs.read_artifact(slug, 'evidence.json')
    if not isinstance(p,dict) or not isinstance(e,dict):
        raise ValueError(f'{slug}: missing article inputs')
    pd, ed = digest(p), digest(evidence_content(e))
    if (pd, ed) != (pinned.get('payload_sha256'), pinned.get('evidence_sha256')):
        raise ValueError(f'{slug}: approved inputs have changed')
    status = publication_review(slug,payload=p,evidence=e)
    if status.get('reviewer_role') != 'coo':
        raise ValueError(f'{slug}: not a COO-approved article')
    category = j['category']
    if not SLUG.fullmatch(category) or (e.get('slug'),e.get('category'),e.get('canonical_url')) != (
        slug,category,f'https://www.sellemy.jp/article/{category}/{slug}.html'):
        raise ValueError(f'{slug}: article identity mismatch')
    require_update_identity(p,e,root=ROOT)
    return {'slug':slug,'category':category,'review_id':j['review_id'],
            'payload_sha256':pd,'evidence_sha256':ed}


def _scope(slugs, cohort):
    if not 2 <= len(slugs) <= MAX or len(set(slugs)) != len(slugs):
        raise ValueError('select 2 to 8 distinct approved recovery slugs')
    if any(not SLUG.fullmatch(s) or s not in cohort for s in slugs):
        raise ValueError('out of the CEO-reviewed, fixed recovery cohort')
    return [_inputs(s,cohort[s]) for s in slugs]


def _protected_development(approved_sha):
    if not approved_sha or not SHA.fullmatch(approved_sha):
        raise ValueError('CEO-approved staged development commit required')
    registry, root = _registry()
    rid = f'unified:STAGING-GH-{approved_sha}'
    item, status = registry.read_one(root,rid),registry.status(root,rid)
    if (item.get('producer_kind'),item.get('commit_sha'),status.get('decision'),
        status.get('reviewer_role'),bool(status.get('archived'))) != ('staging-release',approved_sha,'承認','ceo',False):
        raise ValueError('fixed development change not CEO-approved')
    for path in (SCRIPT,TEST,CONTRACT):
        if _git('rev-parse',f'{approved_sha}:{path}') != _git('rev-parse',f'HEAD:{path}'):
            raise ValueError(f'reviewed implementation changed: {path}')


def _changes():
    return {line[3:] for line in subprocess.check_output(['git','status','--porcelain=v1','--untracked-files=all'],cwd=ROOT,text=True).splitlines() if line}


def _render(rows):
    from growth_role_business import _expected_update_paths
    from publish_payload import run

    allowed, required = set(), set()
    for row in rows:
        s,c = row['slug'],row['category']
        allowed |= _expected_update_paths(s,c)
        path = f'article/{c}/{s}.html'
        required.add(path)
        jobs.materialize_for_publish(s,ROOT)
        if run(s,apply=True,allow_existing=True,controlled=True).get('applied') is not True:
            raise RuntimeError(f'{s}: existing renderer refused article')
        row['html_sha256'] = _file_hash(path)
    changed = _changes()
    if not required <= changed <= allowed:
        raise ValueError(f'not the exact selected publication unit: {sorted(changed-allowed)}')
    return changed


def _verify_seal(path,rows,changed):
    manifest=json.loads((ROOT/path).read_text())
    if (manifest.get('schema')!='sellemy-legacy-batch-receipt/v1' or manifest.get('articles')!=rows
        or manifest.get('file_sha256')!={p:_file_hash(p) for p in sorted(changed)}):
        raise ValueError('publication fixture differs from exact approved render')


def _seal(rows,changed,approved_sha):
    nonce = digest(rows)[:16]
    path = f'change-contracts/legacy-recovery-publication-{nonce}.json'
    fixture = f'tests/fixtures/legacy-recovery-publication-{nonce}.json'
    _json(fixture,{'schema':'sellemy-legacy-batch-receipt/v1','articles':rows,
                   'file_sha256':{p:_file_hash(p) for p in sorted(changed)}})
    _json(path,{'schema':'kickstart-change-contract/v1','task_id':'TASK-BU002-EDITORIAL-139-RECOVERY-20261115',
                'instruction_ref':'Sentinel_fb9e64bf40588191b039f7e3223b47ec; CEO-reviewed implementation '+approved_sha,
                'instruction':'承認済みの既存記事の復旧分だけをまとめて配信。通常仕様は変更しない。',
                'implementer':'COO / one-off recovery-only publication',
                'canonical_refs':['Sellemy 20 Operating Model','Sellemy 30 Content Production Pipeline'],
                'allowed_paths':sorted(changed|{path,fixture,TEST}),
                'preserved_rules':['Same URLs, exact individual COO approvals and content hashes; no normal production change.'],
                'acceptance_tests':[TEST,fixture]})
    _verify_seal(fixture,rows,changed)
    return changed|{path,fixture}


def _release_batch(candidate,rows,approved_sha):
    """Use the standard protected PR and status, only for exact approved inputs."""
    import time
    from article_release import _gh,_run,REPO,GH,ArticleReleaseError

    if _changes() or _git('rev-parse','HEAD')!=candidate or not SHA.fullmatch(candidate):
        raise ValueError('dirty or changed batch candidate')
    _git('fetch','origin','main','--quiet')
    base=_git('rev-parse','origin/main')
    if _git('rev-parse',candidate+'^')!=base:
        raise ValueError('main advanced before batch release; do not apply a stale aggregate')
    branch=f'article-release/legacy-repair-batch-{candidate[:12]}'
    _run(ROOT,'git','push','origin',f'{candidate}:refs/heads/{branch}')
    titles=', '.join(row['slug'] for row in rows)
    details='\n'.join(f"- {row['slug']}: review {row['review_id']}, HTML SHA-256 {row['html_sha256']}" for row in rows)
    _run(ROOT,GH,'pr','create','--repo',REPO,'--base','main','--head',branch,
         '--title',f'承認済み復旧 {len(rows)}記事のみを一括配信',
         '--body',f'CEO承認済み処理 {approved_sha}。通常運用・設定変更なし。\n\n{titles}\n\n{details}')
    pr=_gh(ROOT,'pr','view',branch,'--repo',REPO,'--json','number,headRefOid,baseRefOid')
    if pr.get('headRefOid')!=candidate or pr.get('baseRefOid')!=base:
        raise ValueError('PR does not point to the exact batch revision')
    number=int(pr['number'])
    cohort=json.loads((ROOT/CONTRACT).read_text())['cohort']
    for row in rows:
        if _inputs(row['slug'],cohort[row['slug']]) != {k:v for k,v in row.items() if k!='html_sha256'}:
            raise ValueError('approval changed before posting candidate evidence')
    _gh(ROOT,'api','-X','POST',f'repos/{REPO}/statuses/{candidate}',
        '-f','state=success','-f','context=ceo-staging-approval',
        '-f','description=Exact individual COO-approved legacy articles; CEO-approved batch runner',
        '-f',f'target_url=https://github.com/{REPO}/pull/{number}')
    deadline=time.monotonic()+180
    while time.monotonic()<deadline:
        pr=_gh(ROOT,'pr','view',str(number),'--repo',REPO,'--json','headRefOid,baseRefOid,statusCheckRollup')
        if pr.get('headRefOid')!=candidate or pr.get('baseRefOid')!=base:
            raise ValueError('batch PR or base changed during checks')
        checks=[c for c in pr.get('statusCheckRollup') or [] if c.get('name')=='change-contract']
        if checks and all(c.get('conclusion')=='SUCCESS' for c in checks):
            break
        if any(c.get('conclusion') in {'FAILURE','CANCELLED','TIMED_OUT'} for c in checks):
            raise ArticleReleaseError('existing change-contract CI rejected batch')
        time.sleep(3)
    else:
        raise ArticleReleaseError('existing change-contract CI did not finish')
    merged=_gh(ROOT,'api','-X','PUT',f'repos/{REPO}/pulls/{number}/merge',
               '-f',f'sha={candidate}','-f','merge_method=squash')
    commit=merged.get('sha')
    if merged.get('merged') is not True or not isinstance(commit,str) or not SHA.fullmatch(commit):
        raise ArticleReleaseError('GitHub did not confirm the exact batch PR merge')
    _git('fetch','origin','main','--quiet')
    if (_git('rev-parse','origin/main') != commit or
            _git('rev-parse',commit+'^{tree}') != _git('rev-parse',candidate+'^{tree}')):
        raise ArticleReleaseError('remote revision or tree changed after merge; reconcile first')
    # Reset only the disposable operator worktree, never the production checkout.
    _git('reset','--hard',commit)
    return commit


def _operate(slugs,apply,approved_sha):
    from production_deploy import verify
    from growth_role_business import _post_publish
    from adaptive_publish import AdaptivePublishController

    if not ROOT.is_relative_to(OPERATOR_TREE) or ROOT == PROD_TREE:
        raise ValueError('use an isolated COO checkout, never the normal production checkout')
    if _git('remote','get-url','origin') != 'https://github.com/KickstartCoJP/sellemy.git' or _changes():
        raise ValueError('isolated exact remote and clean checkout required')
    if not apply:
        c = json.loads((ROOT / CONTRACT).read_text())['cohort']
        rows = _scope(slugs,c)
        print(json.dumps({'preview_only':True,'articles':rows,'files':sorted(_render(rows))},ensure_ascii=False))
        return
    if not approved_sha or not SHA.fullmatch(approved_sha):
        raise ValueError('CEO-approved staged development commit required')
    _git('fetch','origin','main','--quiet')
    _protected_development(approved_sha)
    # Use the same physical mutex as normal publication; never disable or reschedule it.
    with PublishGate(ROOT).acquire():
        if AdaptivePublishController(ROOT).current_state().get('publish_paused'):
            raise ValueError('existing publication pause applies to recovery batch')
        _protected_development(approved_sha)
        c = json.loads((ROOT / CONTRACT).read_text())['cohort']
        rows = _scope(slugs,c)
        changed = _render(rows)
        paths = _seal(rows,changed,approved_sha)
        if _changes() != paths:
            raise ValueError('unexpected batch path')
        _git('add','--',*sorted(paths))
        _git('diff','--cached','--check')
        _git('commit','-m',f'One-off approved legacy recovery publication: {len(slugs)} articles')
        candidate = _git('rev-parse','HEAD')
        for row in rows:
            if _inputs(row['slug'],c[row['slug']]) != {k:v for k,v in row.items() if k!='html_sha256'}:
                raise ValueError('approved batch changed before release')
        commit = _release_batch(candidate,rows,approved_sha)
        # Never re-merge on a readback failure. Failed articles stay on the normal queue.
        print(json.dumps({'merged_candidates':slugs,'commit':commit}),flush=True)
        completed,errors = [],{}
        for i,row in enumerate(rows):
            slug,category = row['slug'],row['category']
            try:
                verify(slug,category,commit,timeout_seconds=420 if i==0 else 30,
                       expected_html_sha256=row['html_sha256'])
                _inputs(slug,c[slug])
                jobs.mark_published(slug,commit)
                jobs.record_execution(slug=slug,role='publish',event_type='success',stage='publish')
                completed.append(slug)
            except Exception as exc:
                errors[slug] = str(exc)
        for slug in completed:
            try:
                _post_publish(AdaptivePublishController(ROOT),{'published':True,'commit':commit},slug,commit)
            except Exception as exc:
                errors[slug + ':postpublish'] = str(exc)
        print(json.dumps({'verified':completed,'errors':errors,'commit':commit},ensure_ascii=False),flush=True)


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    mode=parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--preview',action='store_true')
    mode.add_argument('--apply',action='store_true')
    parser.add_argument('--approved-sha')
    parser.add_argument('slugs',nargs='+')
    args=parser.parse_args()
    _operate(args.slugs,args.apply,args.approved_sha)
