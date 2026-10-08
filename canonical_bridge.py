"""Read-only canonical Task/Event read-back and authorized event append via existing OS Writer.
Does not create tasks, mutate CEO decisions, publish, or schedule new jobs.
"""
from __future__ import annotations
import argparse, hashlib, json, sys
from pathlib import Path

OS_ROOT=Path('/Users/kickstart/ai-management-os')
UNIT='short'
EXPECTED_PROJECT='BU-002'

def _canonical():
    # Read native canonical file under existing Writer library, no cloned Task ledger.
    if not (OS_ROOT/'ai_management_os/task_files.py').is_file():
        raise RuntimeError('canonical writer library unavailable')
    if str(OS_ROOT) not in sys.path:sys.path.insert(0,str(OS_ROOT))
    from ai_management_os.local.store import LocalCanonicalStore, DEFAULT_DB_PATH
    from ai_management_os.task_files import TaskFiles
    store=LocalCanonicalStore(DEFAULT_DB_PATH,initialize=False)
    return TaskFiles(store.path.parent/'tasks',members=store)

def read_binding(task_id: str, *, tasks=None):
    source=tasks or _canonical()
    state=source.read(task_id)
    current=state['latest']
    if current is None:raise RuntimeError('canonical task has no events')
    return {'task_id':state['task']['task_id'],'project_id':state['task'].get('project_id'),'status':current['status'],
            'record_hash':current['record_hash'],'message_id':current['message_id'],
            'owner_role_id':state['task']['task_owner_role_id'],
            'responsibility_role_id':current['role_id']}

def append_stage_evidence(task_id: str, *, job_id: str, stage: str, artifact_sha256: str,
                          actor_role_id: str, expected_record_hash: str, tasks=None):
    if not job_id or not stage or not all(c.isalnum() or c in '-_' for c in job_id+stage):
        raise ValueError('invalid job/stage identity')
    if len(artifact_sha256)!=64 or any(c not in '0123456789abcdef' for c in artifact_sha256):
        raise ValueError('artifact digest required')
    source=tasks or _canonical()
    binding=read_binding(task_id,tasks=source)
    if binding['project_id']!=EXPECTED_PROJECT:
        raise RuntimeError('cross-unit canonical task not writable')
    if binding['record_hash']!=expected_record_hash:
        raise RuntimeError('stale canonical generation; fresh read required')
    if binding['status'] in {'completed','killed','user_decision_required','external_wait'}:
        raise RuntimeError('canonical task is terminal or waiting; do not bypass CEO or other wait')
    if actor_role_id!=binding['responsibility_role_id']:
        raise RuntimeError('stage actor must be current responsible role')
    digest=hashlib.sha256((UNIT+'|'+task_id+'|'+job_id+'|'+stage+'|'+artifact_sha256).encode()).hexdigest()
    message_id='UNITSTAGE-'+digest
    event=source.append(task_id=task_id,message_id=message_id,
                actor_role_id=actor_role_id,role_id=actor_role_id,status='in_progress',
                expected_record_hash=expected_record_hash,
                detail={'unit_runtime_stage':{'unit':UNIT,'job_id':job_id,'stage':stage,
                       'artifact_sha256':artifact_sha256,'source':'independent_unit_runtime'},
                        'project_completed':False})
    checked=read_binding(task_id,tasks=source)
    if checked['message_id']!=message_id or checked['record_hash']!=event['record_hash']:
        raise RuntimeError('canonical read-back mismatch')
    return {'event_id':message_id,'record_hash':checked['record_hash'],'verified':True}

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('action',choices=['status','append-stage'])
    ap.add_argument('--task-id',required=True)
    ap.add_argument('--job-id');ap.add_argument('--stage');ap.add_argument('--artifact-sha256')
    ap.add_argument('--actor-role-id');ap.add_argument('--expected-record-hash')
    args=ap.parse_args()
    if args.action=='status':out=read_binding(args.task_id)
    else:
        if not all((args.job_id,args.stage,args.artifact_sha256,args.actor_role_id,args.expected_record_hash)):
            raise ValueError('all append-stage fields required')
        out=append_stage_evidence(args.task_id,job_id=args.job_id,stage=args.stage,
               artifact_sha256=args.artifact_sha256,actor_role_id=args.actor_role_id,
               expected_record_hash=args.expected_record_hash)
    print(json.dumps(out,ensure_ascii=False))
if __name__=='__main__':main()
