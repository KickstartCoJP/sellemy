import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'pipeline'))
import growth_recovery as g
import legacy_article_recovery as r
from comparison_acceptance import digest, evidence_content
from role_stage_exec import _inspect
from tests.fixtures import valid_evidence


@pytest.fixture
def ended(tmp_path,monkeypatch):
    monkeypatch.setattr(g,'JOBS_ROOT',tmp_path/'jobs')
    monkeypatch.setattr(g,'EVENTS_PATH',tmp_path/'events.jsonl')
    monkeypatch.setattr(r,'live_baseline_available',lambda *args: True)
    monkeypatch.setattr('comparison_acceptance.product_issues',lambda x: [])
    e=valid_evidence()
    s=e['slug']
    why='p3 is a different product class'
    d={'stage':'writer','failure_code':'WRITER_BLOCKED'}
    j=g._save_state(dict(slug=s,category=e['category'],source='legacy_repair',status='FAILED',
                         current_stage='WRITER_FAILED',published_commit='published-prior',
                         last_failure_code='WRITER_BLOCKED', last_failure_reason=why,
                         consecutive_quality_failures=10),
                    event='STAGE_FAILED',detail=d)
    b={'needs_product_reselection':True,'reasons':[why]}
    g.write_artifact(s,r.MARKER,{'phase':'regular_repair'})
    g.write_artifact(s,'writer-blocked.json',b)
    g.write_artifact(s,'evidence.json',e)
    g.write_artifact(s,'payload.json',{'old':'draft'})
    return s,j,e,b,dict(job_revision=j['updated_at'],writer_rejection_digest=digest(b),evidence_digest=digest(e))


def test_legacy_writer_return_uses_existing_product_verifier(ended):
    s,j,e,b,req=ended
    history=(g.job_dir(s)/'history.jsonl').read_bytes()
    saved=r.resume_terminal_writer_product_return(s,req)
    assert saved['published_commit']==j['published_commit']
    assert saved['consecutive_quality_failures']==0 and not saved.get('review_id')
    assert _inspect(s,cache_only=False)['action']=='product'
    m=g.read_artifact(s,'product-qa-remediation.json')
    assert m['writer_review_pending'] is True and m['writer_refs']==['p3']
    assert m['writer_evidence_sha256']==digest(evidence_content(e))
    assert g.read_artifact(s,'payload.json')=={'old':'draft'} and g.read_artifact(s,'evidence.json')==e
    assert (g.job_dir(s)/'history.jsonl').read_bytes().startswith(history)
    with pytest.raises(ValueError,match='terminal Writer'):
        r.resume_terminal_writer_product_return(s,req)


@pytest.mark.parametrize('case',['ordinary','wrong_version','bad_evidence','stale_writer_output','writer_only','owner_case','missing_history'])
def test_other_cases_never_reopen(ended,case):
    s,j,e,b,req=ended
    if case=='ordinary': g._atomic_json(g.state_path(s),{**j,'source':'runtime'})
    elif case=='wrong_version': req['job_revision']='stale'
    elif case=='bad_evidence': req['evidence_digest']='stale'
    elif case in ('stale_writer_output','writer_only'):
        b['reasons']=['p4 stale output'] if case=='stale_writer_output' else j['last_failure_reason']
        b['needs_product_reselection']=case!='writer_only'
        g.write_artifact(s,'writer-blocked.json',b); req['writer_rejection_digest']=digest(b)
    elif case=='owner_case':g.write_artifact(s,'owner-quality-case.json',{'case_state':'AWAITING_OWNER_ANALYSIS'})
    else:(g.job_dir(s)/'history.jsonl').write_text('')
    before=g.state_path(s).read_bytes()
    with pytest.raises(ValueError):
        r.resume_terminal_writer_product_return(s,req)
    assert g.state_path(s).read_bytes()==before
    assert not g.read_artifact(s,'legacy-writer-product-return.json',{})


def test_partial_resume_replays_without_a_second_job(ended):
    s,j,e,b,req=ended
    old=r.write_artifact
    def interrupt(slug,name,data):
        if name=='product-blocker.json': raise OSError('interrupted')
        return old(slug,name,data)
    with patch('legacy_article_recovery.write_artifact',side_effect=interrupt),pytest.raises(OSError):
        r.resume_terminal_writer_product_return(s,req)
    assert g.load_job(s)==j
    assert r.resume_terminal_writer_product_return(s,req)['status']=='ACTIVE'
