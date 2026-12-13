"""Validate sealed product and evidence repairs on the existing unpublished review."""
from comparison_acceptance import digest, evidence_content
from editorial_plan_review import validate_receipt
from independent_quality_gate import require_receipts
from payload_schema import match_refs, validate_payload, validate_evidence
from product_image_audit import valid_image_receipt
from qa_certification import certify

def validate(item, state, previous_decision, old_payload, old_evidence, request, *, reviewer_role):
    s=state.get('slug')
    identity=(s,state.get('category'),old_evidence.get('canonical_url'))
    if (reviewer_role!='coo' or item.get('scope')!='BU-002'
            or item.get('producer_kind')!='sellemy-prepublish'
            or state.get('source')!='runtime' or state.get('status')!='ACTIVE'
            or state.get('current_stage')!='COO_REVIEW_PENDING'
            or state.get('published_commit') or previous_decision is not None):
        raise ValueError('not an open unpublished Sellemy COO review')
    if (s!=item.get('slug') or request['review_id']!=item['id'] or state.get('review_id')!=item['id']
            or state['updated_at']!=request['job_revision']
            or digest(old_payload)!=item['artifact_sha256']
            or digest(evidence_content(old_evidence))!=item['evidence_sha256']):
        raise ValueError('revision or existing proof changed')
    payload,evidence=request['payload'],request['evidence']
    if identity!=(evidence.get('slug'),evidence.get('category'),evidence.get('canonical_url')) or (
            payload.get('slug'),payload.get('category'))!=identity[:2]:
        raise ValueError('article identity changed')
    validate_payload(payload)
    validate_evidence(evidence)
    match_refs(payload,evidence)
    before=[(x['ref'],x['id'],x['product_refs']) if 'ref' in x else (x['id'],x['product_refs']) for x in old_payload['comparison_groups']]
    after=[(x['ref'],x['id'],x['product_refs']) if 'ref' in x else (x['id'],x['product_refs']) for x in payload['comparison_groups']]
    if before!=after:
        raise ValueError('group or slot assignment changed')
    old={x['ref']:x for x in old_evidence['products']}
    new={x['ref']:x for x in evidence['products']}
    if len(old)!=6 or len(new)!=6 or old.keys()!=new.keys():
        raise ValueError('six exact product slots required')
    refs={ref for ref in old if old[ref]!=new[ref]}
    if not refs or refs!=set(request['replace_refs']):
        raise ValueError('undeclared replacement or unrelated evidence edit')
    for ref in refs:
        product=new[ref]
        if product.get('provisional') or not any(x.get('verified') is True and str(x.get('excerpt') or '').strip() for x in product.get('sources') or []):
            raise ValueError('verified replacement source required')
        if old[ref]['asin']==product['asin'] and any(old[ref].get(k)!=product.get(k) for k in set(old[ref])|set(product) if k not in ('sources','provisional')):
            raise ValueError('an evidence-only repair cannot change product identity')
    if len({x['asin'] for x in new.values()})!=6:
        raise ValueError('repeated ASIN')
    ph,eh=digest(payload),digest(evidence_content(evidence))
    if (ph,eh)!=(request['payload_sha256'],request['evidence_sha256']):
        raise ValueError('new proof changed')
    acceptance=request['acceptance'];qa=request['qa'];plan=request['plan']
    if (acceptance.get('payload_sha256'),acceptance.get('evidence_sha256'))!=(ph,eh):
        raise ValueError('product and article QA version did not match')
    if plan.get('evidence_hash')!=eh or validate_receipt(plan,payload,request['plan_review']):
        raise ValueError('independent planning QA missing or stale')
    require_receipts(payload,evidence,acceptance,request['independent_receipts'])
    certification=certify(payload,evidence,qa,acceptance)
    return {'base_article_sha256':item['artifact_sha256'],'base_evidence_sha256':item['evidence_sha256'],
            'payload_sha256':ph,'evidence_sha256':eh,'approved_payload':payload,
            'replacement_refs':sorted(refs),'qa_certification':certification}

def prepare_from_review(item, state, previous_decision, edited, decision, *, reviewer_role):
    """Accept only the exact stored packet on the same authenticated review."""
    import re
    import growth_recovery as jobs
    from coo_review_product_apply import PACK
    if (reviewer_role != 'coo' or decision != '承認' or not isinstance(edited,dict)
            or set(edited) != {'replacementPacketSha256'}
            or not isinstance(edited['replacementPacketSha256'], str)
            or not re.fullmatch(r'[a-f0-9]{64}', edited['replacementPacketSha256'])):
        raise ValueError('invalid COO replacement approval')
    s=state['slug']
    if item.get('scope') != 'BU-002' or item.get('producer_kind') != 'sellemy-prepublish' or item.get('slug') != s:
        raise ValueError('replacement scope mismatch')
    packet=jobs.read_artifact(s,PACK)
    if not isinstance(packet,dict) or digest(packet)!=edited['replacementPacketSha256']:
        raise ValueError('stored replacement packet missing or changed')
    files={'product-image-audit.json','payload.json','evidence.json','selection.json','qa.json','acceptance.json','qa-certification.json',
           'editorial-plan.json','editorial-plan-review.json','independent-quality-receipts.json'}
    new=packet.get('artifacts') or {}; bases=packet.get('base_artifacts') or {}
    if set(new)!=files or set(bases)!=files or any(digest(jobs.read_artifact(s,n))!=bases[n] for n in files):
        raise ValueError('current source artifacts changed')
    p,e=new['payload.json'],new['evidence.json']
    if not valid_image_receipt(new['product-image-audit.json'],e['products']):
        raise ValueError('exact product image QA missing or stale')
    if new['selection.json']!=e.get('selection'):
        raise ValueError('selection and evidence mismatch')
    old_e=jobs.read_artifact(s,'evidence.json')
    if any(old_e.get(k)!=e.get(k) for k in set(old_e)|set(e) if k not in ('products','selection','product_acceptance')):
        raise ValueError('unrelated evidence metadata changed')
    request={'review_id':packet['review_id'],'job_revision':packet['revision'],
             'replace_refs':packet['replace_refs'],'payload':p,'evidence':e,
             'payload_sha256':digest(p),'evidence_sha256':digest(evidence_content(e)),
             'qa':new['qa.json'],'acceptance':new['acceptance.json'],'plan':new['editorial-plan.json'],
             'plan_review':new['editorial-plan-review.json'],'independent_receipts':new['independent-quality-receipts.json']}
    result=validate(item,state,previous_decision,jobs.read_artifact(s,'payload.json'),old_e,request,reviewer_role=reviewer_role)
    if result['qa_certification']!=new['qa-certification.json']:
        raise ValueError('stored QA certification changed')
    return {**result,'replacement_packet_sha256':digest(packet)}
