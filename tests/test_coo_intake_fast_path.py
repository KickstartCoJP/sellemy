from types import SimpleNamespace

import pytest

import coo_direct_recovery as coo
import growth_recovery as g
import growth_runtime as runtime
from tests.test_coo_direct_recovery import job


def test_dedicated_intake_does_not_poll_or_publish_any_other_work(monkeypatch):
    calls = []
    def role(name, **kw):
        calls.append((name, kw))
        return {'coo_direct_recovery': [{'status': 'submitted'}]}
    monkeypatch.setattr(runtime, 'execute_role', role)
    assert runtime.run(publish=True, lane='coo-review-intake')['coo_direct_recovery'][0]['status'] == 'submitted'
    assert calls == [('state_queue', {'request': {'lane': 'coo-review-intake'}})]
    with pytest.raises(ValueError):
        runtime.run(publish=True, scheduled=True, lane='coo-review-intake')
    assert len(calls) == 1


def test_intake_does_not_take_legacy_input(job):
    slug, state, req, file = job
    coo.stage(slug, req)
    assert coo.consume_pending(only_returned_runtime=True) == ([], set())
    assert g.load_job(slug) == state
    assert file.read_text() == 'original live content'


def test_intake_consumes_exact_return_once_without_publishing(job, monkeypatch):
    slug, state, req, file = job
    file.unlink()
    old = 'unified:BU002-writer-original'
    held = g._save_state({**state, 'source': 'runtime', 'current_stage': 'STATE_HOLD',
                          'published_commit': None, 'review_id': old}, event='FIXTURE')
    reg = SimpleNamespace(
        read_one=lambda root, rid: {'producer_kind':'sellemy-prepublish','scope':'BU-002','slug':slug},
        status=lambda root, rid: {'decision':'差戻し','reviewer_role':'coo','archived':False})
    monkeypatch.setattr('unified_article_review._registry', lambda: (reg, None))
    req = {**req, 'job_revision': held['updated_at'], 'published_commit': None, 'returned_review_id': old}
    coo.stage(slug, req)
    monkeypatch.delenv('SELLEMY_GROWTH_LOCKED')
    assert coo.consume_pending(only_returned_runtime=True) == ([], set())
    monkeypatch.setenv('SELLEMY_GROWTH_LOCKED', '1')
    rows, excluded = coo.consume_pending(only_returned_runtime=True)
    assert not excluded and rows[0]['status'] == 'submitted'
    now = g.load_job(slug)
    assert now['current_stage'] == 'COO_REVIEW_PENDING' and now['review_id'] != old
    assert not file.exists() and now['published_commit'] is None
    assert coo.consume_pending() == ([], set())
    assert coo.consume_pending(only_returned_runtime=True) == ([], set())
    assert g.load_job(slug)['review_id'] == now['review_id']


def test_intake_with_stale_independent_qa_does_not_return_draft_to_review(job, monkeypatch):
    slug, state, req, file = job
    file.unlink()
    old = 'unified:BU002-writer-original'
    held = g._save_state({**state, 'source':'runtime','current_stage':'STATE_HOLD',
                          'published_commit':None,'review_id':old}, event='FIXTURE')
    reg = SimpleNamespace(
        read_one=lambda root, rid: {'producer_kind':'sellemy-prepublish','scope':'BU-002','slug':slug},
        status=lambda root, rid: {'decision':'差戻し','reviewer_role':'coo','archived':False})
    monkeypatch.setattr('unified_article_review._registry', lambda: (reg, None))
    coo.stage(slug, {**req,'job_revision':held['updated_at'],'published_commit':None,'returned_review_id':old})
    def stale(*_):
        raise ValueError('independent QA does not match')
    monkeypatch.setattr(coo, 'require_receipts', stale)
    rows, excluded = coo.consume_pending(only_returned_runtime=True)
    assert not excluded and rows[0]['status'] == 'rejected'
    assert g.load_job(slug) == held and not file.exists()
