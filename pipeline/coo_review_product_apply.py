"""Apply the sealed, independently reviewed product change to the original article job."""
import re
import growth_recovery as jobs
from coo_direct_recovery import _claim
from comparison_acceptance import digest,evidence_content
from independent_quality_gate import require_receipts
from product_image_audit import valid_image_receipt
from qa_certification import require_certification
from payload_schema import match_refs,validate_evidence,validate_payload

PACK='coo-review-replacement-packet.json'
MARK='coo-review-replacement-apply.json'
TARGETS={'EYECATCH_PENDING','PUBLISH_PENDING','PUBLISHED'}

def apply(item,record):
    rid,s=item['id'],item['slug']
    data=record['decision_data']
    if record.get('decision')!='承認' or (record.get('reviewer_role'),record.get('reviewer_identity'))!=('coo','mac-studio:sellemy-delegate') or not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*',s):
        raise ValueError('replacement requires canonical COO approval')
    if item.get('scope')!='BU-002' or item.get('producer_kind')!='sellemy-prepublish' or not rid.startswith('unified:BU002-writer-'):
        raise ValueError('unexpected scope')
    with _claim(s):
        j=jobs.load_job(s)
        packet=jobs.read_artifact(s,PACK)
        if not isinstance(packet,dict) or digest(packet)!=data.get('replacement_packet_sha256'):
            raise ValueError('approved replacement packet missing or changed')
        new=packet['artifacts']; pre=packet['base_artifacts']
        allowed={'payload.json','evidence.json','selection.json','qa.json','acceptance.json','qa-certification.json','editorial-plan.json','editorial-plan-review.json','independent-quality-receipts.json','product-image-audit.json'}
        if set(new)!=allowed or set(pre)!=allowed or packet['review_id']!=rid or j.get('review_id')!=rid:
            raise ValueError('different artifacts or review binding')
        p,e=new['payload.json'],new['evidence.json']
        pa,ev=data['payload_sha256'],data['evidence_sha256']
        old_pa,old_ev=item['artifact_sha256'],item['evidence_sha256']
        if (digest(p),digest(evidence_content(e)),digest(data['approved_payload']))!=(pa,ev,pa) or (data['base_article_sha256'],data['base_evidence_sha256'])!=(old_pa,old_ev):
            raise ValueError('approved payload/evidence hash does not match')
        if (
            (p.get('slug'),p.get('category'))!=(s,j.get('category'))
            or (e.get('slug'),e.get('category'),e.get('canonical_url'))!=(s,j.get('category'),f'https://www.sellemy.jp/article/{j["category"]}/{s}.html')
            or e.get('selection')!=new['selection.json']
            or new['editorial-plan.json'].get('evidence_hash')!=ev
            or j.get('source')!='runtime'
        ):
            raise ValueError('replacement must preserve article and selection bindings')
        validate_payload(p);validate_evidence(e);match_refs(p,e)
        if not valid_image_receipt(new['product-image-audit.json'],e['products']):
            raise ValueError('exact product image QA missing or stale')
        require_receipts(p,e,new['acceptance.json'],new['independent-quality-receipts.json'])
        require_certification(new['qa-certification.json'],p,e,new['qa.json'],new['acceptance.json'])
        mark={'review_id':rid,'packet_sha256':digest(packet)}
        existing=jobs.read_artifact(s,MARK)
        if existing is not None and existing!=mark:
            raise ValueError('different interrupted apply')
        after={n:digest(v) for n,v in new.items()}
        now={n:digest(jobs.read_artifact(s,n)) for n in sorted(new)}
        if j['current_stage'] in TARGETS:
            if existing!=mark or any(now[n]!=after[n] for n in after if n!='evidence.json') or digest(evidence_content(jobs.read_artifact(s,'evidence.json')))!=ev:
                raise ValueError('replacement artifacts changed after apply')
            return {'ok':True,'already_applied':True,'slug':s}
        if j.get('published_commit') or j['current_stage']!='COO_REVIEW_PENDING' or j.get('status')!='ACTIVE' or j['updated_at']!=packet['revision']:
            raise ValueError('current review revision changed')
        if existing is None:
            if now!=pre or digest(jobs.read_artifact(s,'payload.json'))!=old_pa or digest(evidence_content(jobs.read_artifact(s,'evidence.json')))!=old_ev:
                raise ValueError('former review proof changed')
            jobs.write_artifact(s,MARK,mark)
        elif any(now[n] not in (pre[n],after[n]) for n in new):
            raise ValueError('unexpected artifact during resume')
        for n in sorted(new):
            if now[n]!=after[n]:jobs.write_artifact(s,n,new[n])
        for n in new:
            if digest(jobs.read_artifact(s,n))!=after[n]: raise ValueError('artifact readback failed')
        jobs.set_stage(s,'EYECATCH_PENDING',event='UNIFIED_REVIEW_RESULT_APPLIED',detail={'review_id':rid,'decided_by':'coo','replacement_refs':data['replacement_refs']},resume_review_id=rid,expected_review_stage='COO_REVIEW_PENDING')
        return {'ok':True,'slug':s,'next':'EYECATCH_PENDING'}
