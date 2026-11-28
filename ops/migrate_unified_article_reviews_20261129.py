"""One-time, coordinated cutover. Never imported by the runtime.

Run only with all review writers stopped under the OS cutover contract.
The same procedure is exercised against a copied DB and copied job metadata.
The canonical DB receives original decisions, not newly invented authorizations.
"""
from __future__ import annotations
import argparse, hashlib, json, os, sqlite3, sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'pipeline'))
from comparison_acceptance import digest,evidence_content,TEXT_EDIT_FIELDS,GROUP_EDIT_FIELDS,PRODUCT_EDIT_FIELDS
from growth_recovery import _atomic_json

WAIT={'COO_REVIEW_PENDING','CHAT_REVIEW_PENDING','CEO_REVIEW_PENDING'}
READY={'EYECATCH_PENDING','OWNER_EYECATCH_PENDING','PUBLISH_PENDING','CEO_EDIT_QA_PENDING'}
APPROVE_EVENTS={'CEO_EDIT_EXACT_VERSION_APPROVED','COO_EXACT_VERSION_CERTIFIED','CEO_EXACT_VERSION_APPROVED','CEO_EDIT_APPROVED_QA_PENDING','CEO_EXACT_APPROVAL_RESTORED_AFTER_EDITORIAL_HINT_CHANGE'}
DECISION_EVENTS=APPROVE_EVENTS|{'CEO_REVIEW_REOPENED_ON_CEO_DIRECTION','CEO_REWORK_REQUESTED','CEO_REJECTED','COO_EXACT_VERSION_REWORK','COO_EXACT_VERSION_RETIRED'}
LEGACY_FILES={'chat-publish-approval.json','ceo-review-decision.json','coo-review-decision.json','ceo-edited-approval.json'}

def read(p,default=None):
    return json.loads(p.read_text()) if p.is_file() else default

def packed(v):
    return json.dumps(v,ensure_ascii=False,sort_keys=True,separators=(',',':'))

def path_id(source):
    return 'unified:history-'+hashlib.sha256(source.encode()).hexdigest()

def insert_exact(db,rid,meta,decision,role,at,detail,archived,identity=None,handoff=None):
    values=(packed(meta),decision,handoff,at,role,identity,None,archived,packed(detail))
    old=db.execute('SELECT exact_payload,decision,handoff,decided_at,reviewer_role,reviewer_identity,submitted_at,archived,decision_data FROM submissions WHERE review_id=?',(rid,)).fetchone()
    if old:
        if tuple(old)!=values:raise ValueError('historical row conflict '+rid)
        return False
    db.execute('INSERT INTO submissions(review_id,exact_payload,decision,handoff,decided_at,reviewer_role,reviewer_identity,submitted_at,archived,decision_data) VALUES(?,?,?,?,?,?,?,?,?,?)',(rid,*values))
    return True

def migrate(db_path,jobs,*,remove_files=False):
    planned=[];state_updates=[];counts={'pending':0,'approved_inflight':0,'history_events':0,'history_evidence':0,'removed_files':0}
    with sqlite3.connect(db_path,timeout=30) as db:
        db.execute('BEGIN IMMEDIATE')
        rows=db.execute('SELECT review_id,exact_payload,decision,archived FROM submissions').fetchall()
        pending={}
        for rid,raw,decision,archived in rows:
            m=json.loads(raw)
            if m.get('producer_kind')=='sellemy-prepublish' and not archived and decision is None:
                pending.setdefault(m['slug'],[]).append((rid,m))
        consumed=set()
        for f in sorted(jobs.glob('*/state.json')):
            state=read(f);slug=state['slug'];stage=state['current_stage'];folder=f.parent
            payload=read(folder/'payload.json');evidence=read(folder/'evidence.json')
            hist=[json.loads(line) for line in (folder/'history.jsonl').read_text().splitlines() if line.strip()] if (folder/'history.jsonl').exists() else []
            events=[ev for ev in hist if ev.get('event') in DECISION_EVENTS]
            for ev in events:
                # Revocations and incomplete old approvals are preserved as evidence,
                # not usable publication authorizations.
                kind=ev['event'];role=(ev.get('detail') or {}).get('reviewer_role')
                verdict=('承認' if kind in APPROVE_EVENTS and kind!='CEO_EDIT_APPROVED_QA_PENDING' else
                         '差戻し' if kind in {'CEO_REWORK_REQUESTED','COO_EXACT_VERSION_REWORK'} else
                         '否認' if kind in {'CEO_REJECTED','COO_EXACT_VERSION_RETIRED'} else None)
                rid=path_id('sellemy-job-event|'+slug+'|'+digest(ev))
                meta={'id':rid,'scope':'BU-002','slug':slug,'source_kind':'sellemy-job-event','historical':True,'source_receipt':ev}
                counts['history_events']+=int(insert_exact(db,rid,meta,verdict,role,ev.get('at') if verdict else None,{},1))
            if stage in WAIT:
                if not isinstance(payload,dict) or not isinstance(evidence,dict):raise ValueError('missing pending artifacts '+slug)
                ph=digest(payload);eh=digest(evidence_content(evidence))
                matches=[(rid,m) for rid,m in pending.get(slug,[]) if m.get('artifact_sha256')==ph]
                if len(matches)!=1:raise ValueError('pending mapping ambiguous '+slug)
                rid,m=matches[0];qa=read(folder/'qa-certification.json',{}) or {}
                if qa.get('payload_sha256')!=ph or qa.get('evidence_sha256')!=eh or qa.get('passed') is not True:
                    raise ValueError('pending evidence not bound by original QA '+slug)
                if m.get('evidence_sha256') not in (None,eh):raise ValueError('pending evidence mismatch '+slug)
                m['evidence_sha256']=eh
                m['editable_article']={k:str(payload.get(k) or '') for k in TEXT_EDIT_FIELDS}
                m['editable_article']['comparison_groups']=[{k:str(x.get(k) or '') for k in GROUP_EDIT_FIELDS} for x in payload['comparison_groups']]
                m['editable_article']['products']=[{k:str(x.get(k) or '') for k in PRODUCT_EDIT_FIELDS} for x in payload['products']]
                db.execute('UPDATE submissions SET exact_payload=? WHERE review_id=? AND decision IS NULL AND archived=0',(packed(m),rid))
                state_updates.append((f,{**state,'current_stage':'CEO_REVIEW_PENDING','review_id':rid}));consumed.add(rid);counts['pending']+=1
            elif stage in READY:
                if not isinstance(payload,dict) or not isinstance(evidence,dict):raise ValueError('missing approved artifacts '+slug)
                ph=digest(payload);eh=digest(evidence_content(evidence));receipt=read(folder/'chat-publish-approval.json',{}) or {}
                existing=state.get('review_id')
                prior=db.execute('SELECT exact_payload,decision,reviewer_role,archived,decision_data FROM submissions WHERE review_id=?',(existing,)).fetchone() if existing else None
                if prior:
                    meta=json.loads(prior[0]);data=json.loads(prior[4] or '{}')
                    if meta.get('slug')!=slug or meta.get('scope')!='BU-002' or meta.get('producer_kind')!='sellemy-prepublish' or prior[1]!='承認' or prior[2] not in ('ceo','coo') or prior[3] or data.get('payload_sha256')!=ph or data.get('evidence_sha256')!=eh or digest(data.get('approved_payload'))!=ph:
                        raise ValueError('existing canonical approval mismatch '+slug)
                    counts['approved_inflight']+=1
                else:
                    if receipt.get('decision')!='CERTIFIED' or receipt.get('publish_allowed') is not True or receipt.get('payload_sha256')!=ph or receipt.get('evidence_sha256')!=eh:
                        raise ValueError('no exact existing approval '+slug)
                    role=receipt.get('reviewer_role') or 'ceo'
                    ev=events[-1] if events else {}
                    detail=ev.get('detail') or {}
                    if ev.get('event') not in APPROVE_EVENTS or detail.get('approved_sha256',detail.get('payload_sha256'))!=ph or detail.get('reviewer_role',role)!=role or role not in ('ceo','coo') or not ev.get('at'):
                        raise ValueError('approval event missing or superseded '+slug)
                    rid='unified:BU002-MIGRATED-'+digest({'slug':slug,'approval_event':ev,'receipt':receipt})
                    meta={'schema':'ceo-review-submission/v2','id':rid,'kind':'unified-review','scope':'BU-002','producer_kind':'sellemy-prepublish','slug':slug,'artifact_sha256':ph,'evidence_sha256':eh,'source_role_id':'sellemy-ops','title':'Migrated existing exact article approval','migration_source':{'receipt':receipt,'event':ev}}
                    data={'approved_payload':payload,'payload_sha256':ph,'evidence_sha256':eh}
                    # Preserve the source role and time. No invented authenticated login.
                    insert_exact(db,rid,meta,'承認',role,ev['at'],data,0,handoff=receipt.get('reason'))
                    state_updates.append((f,{**state,'review_id':rid,'current_stage':'EYECATCH_PENDING' if stage=='CEO_EDIT_QA_PENDING' else stage}));counts['approved_inflight']+=1
            for path in sorted(folder.rglob('*.json')):
                is_legacy=path.name in LEGACY_FILES or path.name.startswith('ceo-edited-approval-before-reopen-')
                if not is_legacy and 'acceptance' not in path.name:continue
                obj=read(path)
                if not is_legacy and not (isinstance(obj,dict) and obj.get('reviewer')=='human_approved_text_edit'):continue
                if obj:
                    relative=str(path.relative_to(jobs));rid=path_id('sellemy-receipt|'+relative+'|'+digest(obj))
                    meta={'id':rid,'scope':'BU-002','slug':slug,'source_kind':'sellemy-legacy-receipt','historical':True,'source_reference':relative,'source_receipt':obj}
                    counts['history_evidence']+=int(insert_exact(db,rid,meta,None,None,None,{},1))
                planned.append(path)
        if set(rid for pairs in pending.values() for rid,_ in pairs)!=consumed:
            raise ValueError('unmatched pending registry entries; stop cutover')
        db.commit()
    # Only after all original data are committed. The coordinator keeps the
    # production freeze until state pointers and source deletion are verified.
    for path,state in state_updates:_atomic_json(path,state)
    if remove_files:
        for path in planned:path.unlink();counts['removed_files']+=1
    counts['old_files']=len(planned)
    counts['mapped_jobs']=len(state_updates)
    return counts

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--db',type=Path,required=True);parser.add_argument('--jobs',type=Path,required=True)
    parser.add_argument('--remove-files',action='store_true')
    parser.add_argument('--isolated-copy',action='store_true',required=True,help='Use only a copy during verification. Production application belongs to coordinated CEO-approved cutover.')
    a=parser.parse_args()
    canonical=Path.home()/'Library/Application Support'
    if a.db.resolve().is_relative_to(canonical.resolve()) or a.jobs.resolve().is_relative_to(canonical.resolve()):
        raise SystemExit('production paths forbidden in standalone dry-run')
    print(json.dumps(migrate(a.db,a.jobs,remove_files=a.remove_files),ensure_ascii=False))
