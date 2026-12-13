from copy import deepcopy
from pathlib import Path
from unittest.mock import patch
import json,os,sqlite3
import pytest
from ai_management_os.local import review_execution as x
from comparison_acceptance import digest,evidence_content
from qa_certification import certify
from renderer import render_article
import growth_recovery as g
from tests.fixtures import valid_evidence,valid_payload
import unified_article_review as u, coo_review_product_apply as ap, coo_review_product_prepare as v
from ai_management_os.local import unified_ceo_review as reg
def reject(f,needle):
    try:f()
    except (ValueError,PermissionError) as error:assert needle in str(error),(needle,str(error));return
    raise AssertionError('unexpected pass: '+needle)
def harness(tmp,case,fail_at):
    root=tmp/case; native=root/'native'; registry=root/'registry'
    os.environ['SELLEMY_AI_OS_CANONICAL_ROOT']=str(registry)
    p,e=valid_payload(),valid_evidence(); s=p['slug']; category=p['category']
    e.update(slug=s,category=category,canonical_url=f'https://www.sellemy.jp/article/{category}/{s}.html')
    e.setdefault('selection',{'fixture':True})
    eh=lambda z:digest(evidence_content(z))
    old_hashes=(digest(p),eh(e))
    rid=reg.submit(registry,submission_id='BU002-writer-exact-replacement-fixture',scope='BU-002',producer_kind='sellemy-prepublish',slug=s,artifact_sha256=old_hashes[0],evidence_sha256=old_hashes[1])['review_id']
    item=reg.read_one(registry,rid)
    state=dict(slug=s,category=category,review_id=rid,updated_at='fixture-rev',status='ACTIVE',current_stage='COO_REVIEW_PENDING',source='runtime')
    with patch.multiple(g,STATE_ROOT=native,JOBS_ROOT=native/'jobs',EVENTS_PATH=native/'events.jsonl',EXECUTION_EVENTS_PATH=native/'executions.jsonl'):
        g.write_artifact(s,'state.json',state)
        p1,e1=deepcopy(p),deepcopy(e); p1['products'][2]['h3']='隔離テスト代替商品'
        e1['products'][2].update(sources=[{'verified':True,'excerpt':'isolated verified source'}],provisional=False,asin='B000REPL03',product_id='AMZ-B000REPL03',image_url='https://m.media-amazon.com/images/I/fixture-after.jpg', amazon_url='https://www.amazon.co.jp/dp/B000REPL03')
        if case=='evidence-only':
            e1=deepcopy(e)
            e1['products'][2].update(sources=[{'verified':True,'excerpt':'isolated refined source'}],provisional=False)
        if case=='cross-item':
            e1['products'][3]['brand']='unrelated change'
        qa={'overall_pass':True}; plan={'evidence_hash':eh(e1)}; review={'fixture':True}
        olda={'review':{'status':'ACCEPTED'},'payload_sha256':digest(p),'evidence_sha256':eh(e)}
        newa={**olda,'payload_sha256':digest(p1),'evidence_sha256':eh(e1)}
        old={'product-image-audit.json':{'fixture':'old'},'payload.json':p,'evidence.json':e,'selection.json':e['selection'],'acceptance.json':olda,'qa.json':qa,'qa-certification.json':certify(p,e,qa,olda),'editorial-plan.json':{'evidence_hash':eh(e)},'editorial-plan-review.json':review,'independent-quality-receipts.json':{'fixture':'old'}}
        new={**old,'product-image-audit.json':{'fixture':'new'},'payload.json':p1,'evidence.json':e1,'acceptance.json':newa,'qa-certification.json':certify(p1,e1,qa,newa),'editorial-plan.json':plan,'independent-quality-receipts.json':{'fixture':True}}
        for n,raw in old.items():g.write_artifact(s,n,raw)
        packet={'review_id':rid,'revision':state['updated_at'],'replace_refs':['p3'],'base_artifacts':{n:digest(d) for n,d in old.items()},'artifacts':new}
        req={'review_id':rid,'job_revision':state['updated_at'],'replace_refs':['p3'],'payload':p1,'evidence':e1,'payload_sha256':digest(p1),'evidence_sha256':eh(e1),'qa':qa,'acceptance':newa,'plan':plan,'plan_review':review,'independent_receipts':{'fixture':True}}
        def require(pf,ef,a,receipts):
            if receipts!={'fixture':True} or (digest(pf),eh(ef),a)!=(digest(p1),eh(e1),newa):raise ValueError('invalid isolated receipts')
        with patch.object(v,'require_receipts',require),patch.object(v,'validate_receipt',lambda *_:[]),patch.object(ap,'require_receipts',require),patch.object(v,'valid_image_receipt',lambda a,p: a=={'fixture':'new'}),patch.object(ap,'valid_image_receipt',lambda a,p:a=={'fixture':'new'}):
            if case=='cross-item':
                reject(lambda:v.validate(item,state,None,p,e,req,reviewer_role='coo'),'undeclared replacement')
                return
            d=v.validate(item,state,None,p,e,req,reviewer_role='coo');d['replacement_packet_sha256']=digest(packet)
            g.write_artifact(s,ap.PACK,packet)
            reject(lambda:u.apply_result(rid),'canonical review decision missing')
            if case in ('normal','native-resume','evidence-only'):
                body={'editedSellemy':{'replacementPacketSha256':digest(packet)}}
                def through(data=body, actor='coo', identity='mac-studio:sellemy-delegate'):
                    return x.execute(registry,rid,'承認','isolated test only',data,reviewer_role=actor,reviewer_identity=identity,dispatch=lambda i,r:x.dispatch_native(registry,rid,i,r))
                reject(lambda:through(actor='ceo',identity='portal:private-owner'),'authenticated COO replacement execution required')
                reject(lambda:through(identity='other-delegate'),'authenticated COO replacement execution required')
                reject(lambda:through({'editedSellemy':{**body['editedSellemy'],'h1':'some edit'}}),'invalid COO replacement approval')
                reject(lambda:through({'editedSellemy':{'replacementPacketSha256':'9'*64}}),'stored replacement packet missing or changed')
                assert not reg.status(registry,rid).get('decision')
                mixed=deepcopy(packet)
                mixed['artifacts']['evidence.json']['amazon_tag']='different'
                g.write_artifact(s,ap.PACK,mixed)
                reject(lambda:through({'editedSellemy':{'replacementPacketSha256':digest(mixed)}}),'unrelated evidence metadata changed')
                assert not reg.status(registry,rid).get('decision')
                g.write_artifact(s,ap.PACK,packet)
                if case=='native-resume':
                    write=g.write_artifact
                    def interrupt(slug,name,value):
                        write(slug,name,value)
                        if name=='evidence.json':raise OSError('interrupted after canonical approval')
                    with patch.object(g,'write_artifact',interrupt):
                        with pytest.raises(OSError,match='interrupted'):through()
                    assert reg.status(registry,rid)['decision']=='承認' and g.load_job(s)['current_stage']=='COO_REVIEW_PENDING'
                    assert x.recover_recorded(registry)==[{'review_id':rid,'completed':True}]
                else:
                    result=through()
                    assert result['native_result']['ok'] and reg.status(registry,rid)['decision']=='承認'
                assert x._read(registry,rid)['state']=='completed'
            else:
                reg.decide(registry,rid,'承認','isolated test only',reviewer_role='coo',reviewer_identity='mac-studio:sellemy-delegate',decision_data=d)
                reject(lambda:u.publication_review(s,payload=p,evidence=e),'canonical approval does not match')
            if case=='stale':
                g.write_artifact(s,'payload.json',{**p,'summary':'out of band'})
                reject(lambda:u.apply_result(rid),'former review proof changed')
                assert not g.read_artifact(s,ap.MARK);return
            if case=='tampered':
                g.write_artifact(s,ap.PACK,{**packet,'revision':'tampered'})
                reject(lambda:u.apply_result(rid),'packet missing or changed')
                assert not g.read_artifact(s,ap.MARK);return
            if fail_at:
                write=g.write_artifact; oldstage=g.set_stage
                def failure(s,n,value):
                    result=write(s,n,value)
                    if n==fail_at:raise OSError('isolated interruption')
                    return result
                def failstage(*a,**kw):
                    ret=oldstage(*a,**kw)
                    if fail_at=='stage':raise OSError('isolated interruption')
                    return ret
                with patch.object(g,'write_artifact',failure),patch.object(g,'set_stage',failstage):
                    try:u.apply_result(rid)
                    except OSError as ex:assert str(ex)=='isolated interruption'
                    else:raise AssertionError('injection did not occur')
                if fail_at!='stage':
                    assert g.load_job(s)['current_stage']=='COO_REVIEW_PENDING'
                    currentp=g.read_artifact(s,'payload.json'); currente=g.read_artifact(s,'evidence.json')
                    if (digest(currentp),eh(currente))!=old_hashes and (digest(currentp),eh(currente))!=(digest(p1),eh(e1)):
                        reject(lambda:u.publication_review(s,payload=currentp,evidence=currente),'canonical approval does not match')
            assert u.apply_result(rid)['ok'] and g.load_job(s)['current_stage']=='EYECATCH_PENDING'
            actual=g.read_artifact(s,'evidence.json')
            if case=='evidence-only':
                assert actual['products'][2]['asin']==e['products'][2]['asin']
                assert actual['products'][2]['sources']!=e['products'][2].get('sources')
                assert u.publication_review(s,payload=g.read_artifact(s,'payload.json'),evidence=actual)['review_id']==rid
                return
            assert actual['products'][2]['image_url'].endswith('fixture-after.jpg') and actual['products'][2]['amazon_url'].endswith('B000REPL03')
            assert u.publication_review(s,payload=g.read_artifact(s,'payload.json'),evidence=actual)['review_id']==rid
            html=render_article(g.read_artifact(s,'payload.json'),actual)
            card=html.split('data-asin="B000REPL03"',1)[1].split('</div></div>',1)[0]
            assert all(z in card for z in ['fixture-after.jpg','隔離テスト代替商品','/dp/B000REPL03'])
            assert '/dp/'+e['products'][2]['asin'] not in html
            assert reg.read_one(registry,rid)==item
            with sqlite3.connect(reg._database(registry).resolve().as_uri()+'?mode=ro',uri=True) as db:
                assert db.execute('SELECT review_id FROM submissions').fetchall()==[(rid,)]
            reject(lambda:u.publication_review(s,payload=p,evidence=e),'canonical approval does not match')
            assert u.apply_result(rid)['already_applied']
            assert sum(x['event']=='UNIFIED_REVIEW_RESULT_APPLIED' for x in map(json.loads,(g.job_dir(s)/'history.jsonl').read_text().splitlines()))==1
@pytest.mark.parametrize('name,fail',[('normal',None),('native-resume',None),('evidence-only',None),('cross-item',None),('mark',ap.MARK),('evidence','evidence.json'),('payload','payload.json'),('stage','stage'),('stale',None),('tampered',None)])
def test_exact_original_review_applies_and_resumes(tmp_path,monkeypatch,name,fail):
    monkeypatch.setenv('SELLEMY_REVIEW_PIPELINE',str(Path(__file__).resolve().parents[1]/'pipeline'))
    monkeypatch.setenv('SELLEMY_AI_OS_CANONICAL_ROOT',str(tmp_path/'unused'))
    harness(tmp_path,name,fail)
