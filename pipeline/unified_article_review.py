"""Sellemy consumes the single CEO review registry. No independent approval entry."""
from __future__ import annotations
import json,os,re,sqlite3,sys
from pathlib import Path
from comparison_acceptance import digest,evidence_content,TEXT_EDIT_FIELDS,GROUP_EDIT_FIELDS,PRODUCT_EDIT_FIELDS
from payload_schema import validate_payload
from growth_recovery import (load_job,read_artifact,write_artifact,set_stage,
                             record_review_product_rejection)
TEXT_FIELDS=TEXT_EDIT_FIELDS
GROUP_FIELDS=GROUP_EDIT_FIELDS
PRODUCT_FIELDS=PRODUCT_EDIT_FIELDS
WRITER_REVIEW_PREFIX='unified:BU002-writer-'


def _registry():
    root=Path(os.environ.get('SELLEMY_AI_OS_ROOT','/Users/kickstart/ai-management-os'))
    if str(root) not in sys.path:sys.path.insert(0,str(root))
    from ai_management_os.local import unified_ceo_review
    canonical=Path(os.environ.get('SELLEMY_AI_OS_CANONICAL_ROOT',str(Path.home()/'Library/Application Support/AIManagementOS/canonical')))
    if os.environ.get('PYTEST_CURRENT_TEST') and canonical.resolve()==(Path.home()/'Library/Application Support/AIManagementOS/canonical').resolve():
        raise RuntimeError('isolated review registry required for tests')
    return unified_ceo_review,canonical


def prepare_edit(original,edited):
    if edited is None:return original
    if not isinstance(edited, dict) or not edited:
        raise ValueError('edited article fields required')
    unknown = set(edited) - set(TEXT_FIELDS) - {'comparison_groups', 'products'}
    if unknown:
        raise ValueError(f'unsupported edit fields: {sorted(unknown)}')
    revised = dict(original)
    for key in TEXT_FIELDS:
        if key in edited:
            value = edited[key]
            if not isinstance(value, str) or len(value) > 30000:
                raise ValueError(f'invalid edit: {key}')
            revised[key] = value
    for list_key, allowed in (('comparison_groups', GROUP_FIELDS), ('products', PRODUCT_FIELDS)):
        if list_key not in edited:
            continue
        group_edits = edited[list_key]
        if not isinstance(group_edits, list) or len(group_edits) != len(original[list_key]):
            raise ValueError(f'wrong {list_key} count')
        updated = []
        for previous, changes in zip(original[list_key], group_edits):
            if not isinstance(changes, dict) or set(changes) - set(allowed):
                raise ValueError(f'illegal {list_key} edit')
            for field, value in changes.items():
                if not isinstance(value, str) or len(value) > 30000:
                    raise ValueError(f'invalid {list_key}.{field}')
            updated.append({**previous, **changes})
        revised[list_key] = updated
    validate_payload(revised)
    return revised


def _job_gate(state, item):
    if (item.get('scope')!='BU-002' or item.get('producer_kind')!='sellemy-prepublish'
        or state.get('status')!='ACTIVE' or state.get('slug')!=item.get('slug')):
        raise ValueError('not an active matching article review')
    old=(state.get('current_stage')=='COO_REVIEW_PENDING' and not state.get('review_id'))
    rid=state.get('review_id') or ''
    fresh=(state.get('current_stage')=='COO_REVIEW_PENDING' and rid.startswith(WRITER_REVIEW_PREFIX))
    bound=((state.get('current_stage')=='CEO_REVIEW_PENDING' or fresh) and rid==item.get('id'))
    if not old and not bound:
        raise ValueError('review version is not the active job')
    return old or fresh


def prepare_result(item,decision,edited):
    if decision not in ('承認','否認','差戻し'):raise ValueError('invalid article decision')
    slug=item['slug'];state=load_job(slug)
    if isinstance(edited,dict) and 'replacementPacketSha256' in edited:
        from ai_management_os.local.review_execution import _current
        registry,root=_registry()
        current=_current.get()
        req=current[2].get('request',{}) if current else {}
        if (not current or Path(current[0]).resolve()!=Path(root).resolve() or current[1]!=item['id']
                or (req.get('reviewer_role'),req.get('reviewer_identity'))!=('coo','mac-studio:sellemy-delegate')
                or req.get('decision')!=decision or req.get('body',{}).get('editedSellemy')!=edited):
            raise ValueError('authenticated COO replacement execution required')
        from coo_review_product_prepare import prepare_from_review
        return prepare_from_review(item,state,registry.status(root,item['id'])['decision'],edited,decision,reviewer_role='coo')
    legacy=_job_gate(state,item)
    original=read_artifact(slug,'payload.json');evidence=read_artifact(slug,'evidence.json')
    evidence_sha=digest(evidence_content(evidence))
    if digest(original)!=item['artifact_sha256']:raise ValueError('reviewed article changed')
    if legacy:
        registry,root=_registry()
        matching=[r['id'] for r in registry.items(root)
                  if r.get('scope')=='BU-002' and r.get('producer_kind')=='sellemy-prepublish' and r.get('slug')==slug]
        if matching!=[item['id']]:raise ValueError('existing article review is not unique')
        from qa_certification import require_certification
        certification=read_artifact(slug,'qa-certification.json')
        require_certification(certification,original,evidence,read_artifact(slug,'qa.json'),read_artifact(slug,'acceptance.json'))
        allowed=(None,evidence_sha) if not state.get('review_id') else (evidence_sha,)
        if item.get('evidence_sha256') not in allowed:raise ValueError('reviewed evidence changed')
    elif evidence_sha!=item.get('evidence_sha256'):
        raise ValueError('reviewed evidence changed')
    if decision!='承認' and edited is not None:raise ValueError('editing requires approval')
    revised=prepare_edit(original,edited)
    data={'payload_sha256':digest(revised),'evidence_sha256':evidence_sha,'approved_payload':revised if decision=='承認' else None}
    if legacy:data['existing_qa_certification_sha256']=digest(certification)
    return data

def _decision(review_id):
    registry,root=_registry()
    item=registry.read_one(root,review_id);record=registry.status(root,review_id)
    if item.get('scope')!='BU-002' or item.get('producer_kind')!='sellemy-prepublish':raise ValueError('not a Sellemy article review')
    if record.get('archived') or record.get('decision') not in ('承認','否認','差戻し') or record.get('reviewer_role') not in ('ceo','coo'):
        raise ValueError('canonical review decision missing')
    return item,record


def _product_return(handoff, evidence):
    # Keep existing free-text returns in Writer. A leading explicit instruction
    # from the authenticated article reviewer identifies exact frozen slots.
    match=re.match(r'^\[商品再選定:(p[1-6](?:,p[1-6])*)\]\s+(.+)', handoff, re.DOTALL)
    if not match or not match[2].strip():
        return []
    known={p.get('ref') for p in evidence.get('products', []) if p.get('asin')}
    refs=list(dict.fromkeys(match[1].split(',')))
    return refs if set(refs)<=known else []


def coo_returned_slugs(rows):
    """Match historical automated retries to their exact returned review."""
    candidates={r['review_id']:r['slug'] for r in rows
                if r.get('source')=='runtime' and r.get('status')=='ACTIVE'
                and r.get('current_stage') in {'WRITER_PENDING','QA_FAILED','PLANNING_PENDING','PLANNING_HOLD','PRODUCT_HOLD','STATE_HOLD'}
                and str(r.get('review_id') or '').startswith('unified:')}
    if not candidates:return set()
    registry,root=_registry()
    path=registry._database(root)
    if not path.is_file():return set(candidates.values())
    try:
        with sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True) as db:
            returned=db.execute("""SELECT review_id, json_extract(exact_payload,'$.slug')
              FROM submissions WHERE archived=0 AND decision='差戻し'
              AND reviewer_role IN ('coo','ceo')
              AND json_extract(exact_payload,'$.scope')='BU-002'
              AND json_extract(exact_payload,'$.producer_kind')='sellemy-prepublish'""").fetchall()
    except sqlite3.Error:
        return set(candidates.values())
    return {slug for rid,slug in returned if candidates.get(rid)==slug}


def apply_result(review_id):
    item,record=_decision(review_id)
    if (record.get('decision_data') or {}).get('replacement_packet_sha256'):
        from coo_review_product_apply import apply
        return apply(item,record)
    slug=item['slug'];state=load_job(slug)
    target={'承認':'EYECATCH_PENDING','差戻し':'QA_FAILED','否認':'STATE_HOLD'}[record['decision']]
    handoff=record.get('handoff') or ''
    evidence=read_artifact(slug,'evidence.json')
    manual=record['decision']=='差戻し' and state.get('source')=='runtime'
    if manual:target='STATE_HOLD'
    refs=_product_return(handoff,evidence or {}) if record['decision']=='差戻し' and not manual else []
    if refs:
        target='WRITER_PENDING'  # Existing Product intake is selected by the blocker artifact.
    if (state.get('review_id')==review_id
        and (state.get('current_stage')==target or (record['decision']=='承認' and state.get('current_stage') in ('PUBLISH_PENDING','PUBLISHED')))):
        return {'ok':True,'already_applied':True,'slug':slug}
    legacy=_job_gate(state,item)
    data=record.get('decision_data') or {};payload=read_artifact(slug,'payload.json')
    if digest(evidence_content(evidence))!=data.get('evidence_sha256'):raise ValueError('decision evidence changed')
    if legacy:
        cert=read_artifact(slug,'qa-certification.json')
        if (not isinstance(cert,dict) or digest(cert)!=data.get('existing_qa_certification_sha256')
            or cert.get('payload_sha256')!=item['artifact_sha256'] or cert.get('evidence_sha256')!=data['evidence_sha256']
            or cert.get('qa_sha256')!=digest(read_artifact(slug,'qa.json'))
            or cert.get('acceptance_sha256')!=digest(read_artifact(slug,'acceptance.json'))):
            raise ValueError('original certification changed')
    if record['decision']=='承認':
        revised=data.get('approved_payload')
        if not isinstance(revised,dict) or digest(revised)!=data.get('payload_sha256'):raise ValueError('approved payload unavailable')
        if digest(payload) not in (item['artifact_sha256'],data['payload_sha256']):raise ValueError('article changed after review')
        if digest(payload)!=data['payload_sha256']:write_artifact(slug,'payload.json',revised)
    else:
        if digest(payload)!=item['artifact_sha256']:raise ValueError('article changed after review')
        if record['decision']=='差戻し' and not manual:
            write_artifact(slug,'gate-feedback.json',{'ceo_rework':handoff})
            if refs:
                record_review_product_rejection(slug,evidence,refs,handoff)
    detail={'review_id':review_id,'decided_by':record['reviewer_role']}
    if manual:detail['recovery_owner']='coo'
    set_stage(slug,target,event='UNIFIED_REVIEW_RESULT_APPLIED',detail=detail,
              resume_review_id=review_id,expected_review_stage=state['current_stage'])
    return {'ok':True,'slug':slug,'next':target}


def require_article_approval(slug,*,payload,evidence):
    rid=load_job(slug).get('review_id')
    if not isinstance(rid,str):raise ValueError('canonical review ID missing')
    item,record=_decision(rid);data=record.get('decision_data') or {}
    if item.get('slug')!=slug or record['decision']!='承認' or data.get('payload_sha256')!=digest(payload) or data.get('evidence_sha256')!=digest(evidence_content(evidence)) or digest(data.get('approved_payload'))!=digest(payload):
        raise ValueError('canonical approval does not match publication data')
    return record


def submit_article(slug,payload,evidence,review_id):
    registry,root=_registry();ph=digest(payload);eh=digest(evidence_content(evidence))
    editable={k:str(payload.get(k) or '') for k in TEXT_FIELDS}
    editable['comparison_groups']=[{k:str(g.get(k) or '') for k in GROUP_FIELDS} for g in payload['comparison_groups']]
    editable['products']=[{k:str(p.get(k) or '') for k in PRODUCT_FIELDS} for p in payload['products']]
    return registry.submit(root,submission_id=review_id.removeprefix('unified:'),scope='BU-002',slug=slug,artifact_sha256=ph,evidence_sha256=eh,review_type='公開前CEO承認',title='Sellemy公開前承認｜'+payload['h1'],summary='Sellemy公開前CEOレビュー',source_role_id='sellemy-ops',producer_kind='sellemy-prepublish',editable_article=editable,links=[{'label':'未公開原稿プレビュー','url':'/ceo-review-assets/sellemy-prepublish/'+slug+'/'+ph[:12]+'.html'}])


def _submit_certified_writer(state):
    slug=state['slug'];rid=state['review_id']
    payload=read_artifact(slug,'payload.json');evidence=read_artifact(slug,'evidence.json')
    from qa_certification import require_certification
    from comparison_acceptance import verified_excerpt_issues
    if state.get('source') == 'runtime' and not state.get('published_commit'):
        if gaps := verified_excerpt_issues(evidence):
            raise ValueError('fresh review verified product evidence missing: ' + '; '.join(gaps))
    require_certification(read_artifact(slug,'qa-certification.json'),payload,evidence,
                          read_artifact(slug,'qa.json'),read_artifact(slug,'acceptance.json'))
    registry,root=_registry()
    if any(r.get('slug')==slug and r.get('scope')=='BU-002'
           and r.get('producer_kind')=='sellemy-prepublish' and r['id']!=rid for r in registry.items(root)):
        raise ValueError('another article version is already under review')
    submit_article(slug,payload,evidence,rid)


def _record_registered_arrival(state,item,record):
    # Project the immutable submission, not the retry time or edited draft.
    rid=item.get('id')
    if (not isinstance(rid,str) or item.get('slug')!=state['slug'] or item.get('scope')!='BU-002'
            or item.get('producer_kind')!='sellemy-prepublish' or rid!=record.get('review_id')
            or item.get('artifact_sha256')!=record.get('artifact_sha256')):
        raise ValueError('review arrival identity mismatch')
    from adaptive_publish import AdaptivePublishController
    from growth_recovery import ROOT,job_dir
    from datetime import datetime
    source=state.get('source')
    # A job may later become a legacy repair. Its earlier genuine new-topic
    # arrival must keep the source that existed at registration.
    if source!='runtime':
        path=job_dir(state['slug'])/'history.jsonl'
        if path.is_file():
            submitted=datetime.fromisoformat(record['submitted_at'])
            bindings=[]
            for line in path.read_text().splitlines():
                try:
                    event=json.loads(line)
                    kind=event.get('event')
                    origin=(event.get('detail') or {}).get('source') if kind=='JOB_CREATED' else 'legacy_repair' if kind=='LEGACY_THEME_ONLY_SOURCE_BOUND' else None
                    at=datetime.fromisoformat(event['at'])
                    if origin and at<=submitted:bindings.append((at,origin))
                except (ValueError,TypeError,KeyError):
                    continue
            if bindings:source=max(bindings)[1]
    AdaptivePublishController(ROOT).record_ceo_review_arrival(state['slug'],item['artifact_sha256'],
        source=source,review_id=rid,submitted_at=record['submitted_at'])


def _recover_registered_arrivals(registry,root,rows,errors):
    """Recover omitted registry projections without holding the decision lock.

    A prior review may already have been returned and superseded. The registry
    retains its immutable arrival, so current review_id alone is insufficient.
    """
    from adaptive_publish import AdaptivePublishController
    from growth_recovery import ROOT
    from datetime import datetime
    from zoneinfo import ZoneInfo
    controller=AdaptivePublishController(ROOT)
    existing=controller.feedback()
    known={row.get('review_id') for row in existing if row.get('review_id')}
    zone=ZoneInfo(controller.config.get('timezone','Asia/Tokyo'))
    historical=set()
    for row in existing:
        if row.get('evaluation_basis')!='ceo_review_arrival' or row.get('review_id'):
            continue
        try:
            historical.add((row['slug'],row['payload_sha256'],datetime.fromisoformat(row['evaluated_at']).astimezone(zone).date()))
        except (ValueError,KeyError,TypeError):
            continue
    path=registry._database(root)
    if not path.is_file():return known
    states={row['slug']:row for row in rows}
    with sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True) as db:
        submissions=db.execute("""SELECT review_id, exact_payload, submitted_at FROM submissions
            WHERE review_id LIKE 'unified:BU002-writer-%'
            AND json_extract(exact_payload,'$.scope')='BU-002'
            AND json_extract(exact_payload,'$.producer_kind')='sellemy-prepublish'
            ORDER BY submitted_at,review_id""").fetchall()
    for rid,raw,submitted in submissions:
        if rid in known:continue
        item=None
        try:
            item=json.loads(raw)
            state=states.get(item['slug'])
            if not state:continue
            key=(item['slug'],item['artifact_sha256'],datetime.fromisoformat(submitted).astimezone(zone).date())
            if key in historical:
                known.add(rid)
                continue
            _record_registered_arrival(state,item,{'review_id':rid,'artifact_sha256':item['artifact_sha256'],'submitted_at':submitted})
            known.add(rid)
        except Exception as exc:
            errors.append({'slug':item.get('slug','') if isinstance(item,dict) else '', 'error':'review arrival projection: '+str(exc)})
    return known


def current_result(slug):
    """Read a result from the registry, never from a local authorization file."""
    rid=load_job(slug).get('review_id')
    if not rid:return {}
    registry,root=_registry()
    item=registry.read_one(root,rid)
    if item.get('slug')!=slug or item.get('scope')!='BU-002':raise ValueError('review identity mismatch')
    return registry.status(root,rid)


def _decided_unbound_ids(registry, root):
    """Read only decisions prepared by the existing certified-article path."""
    path=registry._database(root)
    if not path.is_file():return {}
    with sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True) as db:
        values=db.execute("""SELECT review_id, exact_payload FROM submissions
            WHERE archived=0 AND decision IN ('承認','否認','差戻し')
            AND reviewer_role IN ('ceo','coo')
            AND json_extract(exact_payload,'$.scope')='BU-002'
            AND json_extract(exact_payload,'$.producer_kind')='sellemy-prepublish'
            AND json_type(decision_data,'$.existing_qa_certification_sha256')='text'""").fetchall()
    result={}
    for rid, raw in values:
        item=json.loads(raw)
        result.setdefault(item.get('slug'),[]).append(rid)
    return result


def reconcile_pending(rows=None, *, register_missing=True):
    """Repair the business projection if the process died after a DB decision."""
    from growth_recovery import all_jobs
    result={'applied':[],'errors':[]}
    supplied=all_jobs() if rows is None else rows
    projection_rows=[row for row in supplied if str(row.get('review_id') or '').startswith(WRITER_REVIEW_PREFIX)]
    rows=[row for row in supplied
          if row.get('status')=='ACTIVE'
          and ((row.get('current_stage')=='CEO_REVIEW_PENDING'
                and str(row.get('review_id') or '').startswith('unified:'))
               or (row.get('current_stage')=='COO_REVIEW_PENDING'
                   and (not row.get('review_id') or str(row['review_id']).startswith(WRITER_REVIEW_PREFIX))))]
    if not rows and not projection_rows:return result
    registry,root=_registry()
    from ai_management_os.core.atomic_store import file_lock
    projected=set()
    if projection_rows:
        try:
            projected=_recover_registered_arrivals(registry,root,supplied,result['errors'])
        except Exception as exc:
            result['errors'].append({'slug':'','error':'review arrival projection: '+str(exc)})
    with file_lock(root/'.locks'/'ceo-review-native-decision.lock'):
        unbound=_decided_unbound_ids(registry,root) if any(not row.get('review_id') for row in rows) else {}
        for row in rows:
            slug=row['slug']
            try:
                state=load_job(slug)
                if state.get('status')!='ACTIVE' or state.get('current_stage')!=row['current_stage']:
                    continue
                rid=state.get('review_id')
                if state['current_stage']=='COO_REVIEW_PENDING' and not rid:
                    ids=unbound.get(slug,[])
                    if not ids:continue
                    if len(ids)!=1:raise ValueError('multiple certified decisions for unbound article')
                    rid=ids[0]
                    record=registry.status(root,rid)
                else:
                    if rid!=row['review_id']:continue
                    try: record=current_result(slug)
                    except ValueError as exc:
                        if str(exc)!='review_not_found':raise
                        if rid.startswith(WRITER_REVIEW_PREFIX):
                            _submit_certified_writer(state)
                        elif register_missing:
                            submit_article(slug,read_artifact(slug,'payload.json'),read_artifact(slug,'evidence.json'),rid)
                        else:
                            continue
                        record=current_result(slug)
                if rid.startswith(WRITER_REVIEW_PREFIX) and rid not in projected:
                    try:
                        _record_registered_arrival(state,registry.read_one(root,rid),record)
                        projected.add(rid)
                    except Exception as exc:
                        result['errors'].append({'slug':slug,'error':'review arrival projection: '+str(exc)})
                if record.get('decision') is not None and not record.get('archived'):
                    result['applied'].append(apply_result(rid))
            except Exception as exc:
                result['errors'].append({'slug':slug,'error':str(exc)})
    return result

def publication_review(slug, *, payload, evidence):
    """Publication requires the exact decision in the common registry."""
    return require_article_approval(slug, payload=payload, evidence=evidence)
