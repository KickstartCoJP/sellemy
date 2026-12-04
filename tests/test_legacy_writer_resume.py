import json
import sys
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
import growth_recovery as r
from comparison_acceptance import digest
from role_stage_exec import _inspect
from tests.fixtures import valid_evidence, valid_payload


@pytest.fixture
def source(tmp_path, monkeypatch):
    monkeypatch.setattr(r, 'STATE_ROOT', tmp_path)
    monkeypatch.setattr(r, 'JOBS_ROOT', tmp_path / 'jobs')
    monkeypatch.setattr(r, 'EVENTS_PATH', tmp_path / 'events.jsonl')
    monkeypatch.setattr(r, 'EXECUTION_EVENTS_PATH', tmp_path / 'execution-events.jsonl')
    monkeypatch.setattr('operating_profile.normal_profile', lambda: True)
    monkeypatch.setattr('comparison_acceptance.product_issues', lambda ev: [] if ev.get('accepted_test_fixture') else ['missing acceptance'])
    e, p = valid_evidence(), valid_payload()
    slug = e['slug']
    for product in e['products']:
        product['sources'] = [{'verified': True, 'url': 'https://example.test/model', 'excerpt': 'fixture evidence'}]
    e['accepted_test_fixture'] = True
    r.create_job(topic={'slug': slug, 'category': e['category']}, evidence=e, selection={},
                 planning_provider={}, viability_probes=[])
    j = r.load_job(slug)
    j.update(source='legacy_repair', published_commit='prior-public-commit')
    r._save_state(j, event='FIXTURE')
    for _ in range(10):
        r.mark_failure(slug, stage='writer', failure_class='role_quality', failure_code='QA', reason='old draft')
    j = r.load_job(slug)
    assert not r.read_artifact(slug, 'owner-quality-case.json', {})
    req = dict(job_revision=j['updated_at'], baseline_evidence_digest=digest(e),
               candidate_evidence_digest=digest(e), candidate_payload_digest=digest(p),
               reason='correct unsupported statement', payload=p)
    return slug, j, e, req


def test_recovery_routes_exact_draft_to_usual_reviewer(source):
    from role_execution_writer import reviewer
    slug, before, e, req = source
    old_history = (r.job_dir(slug) / 'history.jsonl').read_bytes()
    old = r.read_artifact(slug, 'payload.json', None)
    resumed = r.resume_legacy_writer_draft(slug, request=req)
    assert (resumed['status'], resumed['current_stage']) == ('ACTIVE', 'QA_FAILED')
    assert resumed['published_commit'] == before['published_commit']
    assert resumed['consecutive_quality_failures'] == 0
    assert (r.job_dir(slug) / 'history.jsonl').read_bytes().startswith(old_history)
    assert r.read_artifact(slug, 'payload.json', None) == old
    assert r._retry_role(resumed) == _inspect(slug, cache_only=False)['action'] == 'reviewer'
    with patch('recovery_provider_policy.active_policy', return_value={}), \
         patch('semantic_review.independent_review', return_value={'review': {'status': 'ACCEPTED'}}) as judge, \
         patch('role_execution_writer.evaluate_candidate', return_value=('', [], {'overall_pass': True})), \
         patch('editorial_plan_review.independent_plan_review', return_value={'pass': True}), \
         patch('independent_quality_gate.issue_receipts', return_value={'claim': 'mocked'}), \
         patch('role_execution_writer.record_context_quality'), \
         patch('qa_certification.certify', return_value={'fixture': True}), \
         patch('unified_article_review.reconcile_pending', return_value={'errors': []}) as reconcile:
        assert reviewer(slug, {})['review_passed'] is True
    assert judge.call_args.args == (e, req['payload'])
    saved = r.load_job(slug)
    assert saved['current_stage'] == 'COO_REVIEW_PENDING'
    assert saved.get('legacy_writer_recovery_sha256') is None
    assert r.read_artifact(slug, 'payload.json') == req['payload']
    assert reconcile.call_args.args[0][0]['slug'] == slug
    with pytest.raises(ValueError):
        r.resume_legacy_writer_draft(slug, request=req)


@pytest.mark.parametrize('mismatch',['job','incident','missing_incident','evidence','asin','unaccepted','draft','history','other_source'])
def test_recovery_rejects_nonmatching_input_without_mutation(source, mismatch):
    slug, before, e, req = source
    receipt = r.read_artifact(slug, 'ceo-inspection-required.json')
    if mismatch == 'job':
        req['job_revision'] = '2026-01-01T00:00:00+00:00'
    elif mismatch == 'incident':
        receipt['latest_failed_at'] = r._iso(r.utcnow() - timedelta(minutes=2))
        r.write_artifact(slug, 'ceo-inspection-required.json', receipt)
    elif mismatch == 'missing_incident':
        r.write_artifact(slug, 'ceo-inspection-required.json', {})
    elif mismatch == 'evidence':
        req['baseline_evidence_digest'] = 'not-current'
    elif mismatch in ('asin','unaccepted'):
        candidate = json.loads(json.dumps(e))
        if mismatch == 'asin':
            candidate['products'][0]['asin'] = 'Z000000000'
        else:
            candidate['accepted_test_fixture'] = False
        req.update(evidence=candidate, candidate_evidence_digest=digest(candidate))
    elif mismatch == 'draft':
        req['candidate_payload_digest'] = 'not-exact'
    elif mismatch == 'history':
        (r.job_dir(slug) / 'history.jsonl').write_text('')
    elif mismatch == 'other_source':
        r._atomic_json(r.state_path(slug), {**before, 'source': 'runtime'})
    current = r.state_path(slug).read_bytes()
    with pytest.raises(ValueError):
        r.resume_legacy_writer_draft(slug, request=req)
    assert r.state_path(slug).read_bytes() == current
    assert not r.read_artifact(slug, 'legacy-writer-recovery.json', {})


def test_recovery_qa_failure_returns_to_writer_without_approval(source):
    from role_execution_writer import reviewer
    from growth_role_business import GrowthRuntimeError
    slug, _, _, req = source
    r.resume_legacy_writer_draft(slug, request=req)
    with patch('recovery_provider_policy.active_policy', return_value={}), \
         patch('semantic_review.independent_review', return_value={'review': {'status': 'ACCEPTED'}}), \
         patch('role_execution_writer.evaluate_candidate', return_value=('', ['QA reject'], {'overall_pass': False})), \
         pytest.raises(GrowthRuntimeError):
        reviewer(slug, {})
    j = r.load_job(slug)
    assert (j['status'], j['current_stage'], j['consecutive_quality_failures']) == ('ACTIVE', 'QA_FAILED', 1)
    assert j.get('legacy_writer_recovery_sha256') is None
    assert _inspect(slug, cache_only=False)['action'] == 'writer'
    assert not j.get('review_id')


def test_recovery_tamper_does_not_install_draft(source):
    slug, _, _, req = source
    r.resume_legacy_writer_draft(slug, request=req)
    handoff = r.read_artifact(slug, 'legacy-writer-recovery.json')
    handoff['payload']['lead'] = 'tampered'
    r.write_artifact(slug, 'legacy-writer-recovery.json', handoff)
    before = r.read_artifact(slug, 'payload.json', None)
    with pytest.raises(ValueError, match='transfer changed'):
        r.prepare_legacy_writer_review(slug)
    assert r.read_artifact(slug, 'payload.json', None) == before
