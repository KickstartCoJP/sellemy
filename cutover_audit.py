"""Read-only production cutover evidence gate; never enables a deployment.

A successful test suite is insufficient: require exact recorded evidence from external
Task/Event and actual rendered/published asset and CEO review integration.
"""
from __future__ import annotations
import argparse, json
from pathlib import Path

UNIT='short'
REQUIRED={
 'note':('canonical_task_event_e2e','actual_article_cover_e2e','independent_review_e2e','note_dom_qa_e2e','ceo_review_bridge_e2e','recovery_e2e','chatless_scheduler_e2e'),
 'line':('canonical_task_event_e2e','actual_sticker_package_e2e','independent_qa_e2e','ceo_review_bridge_e2e','creators_registration_bridge_e2e','recovery_e2e','chatless_scheduler_e2e'),
 'short':('canonical_task_event_e2e','actual_rendered_video_e2e','perceptual_independent_qa_e2e','ceo_review_bridge_e2e','metadata_publish_bridge_e2e','recovery_e2e','chatless_scheduler_e2e'),
 'purpose':('canonical_task_event_e2e','actual_discovery_review_e2e','independent_qa_e2e','ceo_acceptance_e2e','relation_publish_bridge_e2e','recovery_e2e','chatless_scheduler_e2e')
}
def verify(evidence:dict)->dict:
    checks=[]
    for item in REQUIRED[UNIT]:
        row=evidence.get(item)
        valid=(isinstance(row,dict) and row.get('passed') is True and
               isinstance(row.get('artifact_sha256'),str) and len(row['artifact_sha256'])==64 and
               all(c in '0123456789abcdef' for c in row['artifact_sha256']) and
               isinstance(row.get('canonical_event_id'),str) and bool(row['canonical_event_id']) and
               isinstance(row.get('verified_at'),str) and bool(row['verified_at']))
        checks.append({'name':item,'verified':valid})
    return {'unit':UNIT,'ready':all(x['verified'] for x in checks),'checks':checks}
def main():
    p=argparse.ArgumentParser();p.add_argument('--evidence',type=Path)
    a=p.parse_args()
    evidence=json.loads(a.evidence.read_text()) if a.evidence and a.evidence.is_file() else {}
    result=verify(evidence)
    print(json.dumps(result,ensure_ascii=False,indent=2))
    return 0 if result['ready'] else 2
if __name__=='__main__':raise SystemExit(main())
