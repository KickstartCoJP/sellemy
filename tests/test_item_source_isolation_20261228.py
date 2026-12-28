"""Isolated production queue and mandatory evidence regression fixtures."""
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

import pytest

import growth_recovery as gr
import growth_runtime as rt
import product_sources as ps
from test_production_independent_acceptance_20261207 import isolated
from test_production_routing_20261207 import _common_dispatch

NOW = datetime(2026, 12, 28, 7, tzinfo=timezone.utc)
ASIN = 'B012345678'
OTHER = 'B087654321'
REASON = 'mandatory Amazon review-status source unavailable for '


def make_job(slug):
    return gr.create_job(topic={'slug': slug, 'category': 'dailygoods',
                                'candidate_first': True},
                         evidence={'slug': slug, 'products': []},
                         selection={}, planning_provider=None, viability_probes=[])


def failure(slug, asin=ASIN):
    before = gr.role_failure_snapshot(slug)
    return gr.handle_role_failure('product', slug,
        ps.SourceTemporarilyUnavailable(REASON + asin, asin=asin), before=before)


def queue():
    reply = _common_dispatch('state_queue', request={'lane': 'production'})
    assert reply['ok'], reply
    return reply['result']


def test_mandatory_item_error_is_not_verified_absence(isolated):
    url = 'https://www.amazon.co.jp/dp/' + ASIN
    with patch.object(ps.requests, 'get', return_value=Mock(
            status_code=503, url=url, text='unavailable')), \
         patch.object(ps, '_fetch_item_via_browser', return_value=None):
        with pytest.raises(ps.SourceTemporarilyUnavailable) as err:
            ps.fetch_amazon_item_source(ASIN, 'Example item', review_status=True)
    assert err.value.asin == ASIN
    assert str(err.value) == REASON + ASIN


def test_twenty_single_item_failures_keep_checkpoint_and_unrelated_job(isolated, monkeypatch):
    clock = [NOW]
    monkeypatch.setattr(gr, 'utcnow', lambda: clock[0])
    make_job('affected')
    progress = {'fresh_in_progress': True, 'complete': False,
                'resume_stage': 'product', 'candidates': [],
                'raw_candidates': [{'asin': ASIN}]}
    gr.write_artifact('affected', 'product-search-progress.json', progress)
    for n in range(20):
        clock[0] = NOW + timedelta(minutes=5*n)
        failure('affected')
    row = gr.load_job('affected')
    assert row['provider_retry'] == {
        'role': 'product', 'scope': 'item', 'asin': ASIN,
        'failed_at': clock[0].isoformat()}
    assert row['runtime_retries']['product'] == 20
    assert row['retry_count_by_stage']['writer'] == 0
    assert row['status'] == 'ACTIVE' and row['current_stage'] == 'WRITER_PENDING'
    assert row.get('review_id') is None
    assert gr.read_artifact('affected', 'evidence.json')['products'] == []
    assert gr.read_artifact('affected', 'product-search-progress.json') == progress
    make_job('unrelated')
    assert queue()['provider_wait_roles'] == []
    assert queue()['eligible']['slug'] == 'unrelated'
    assert gr.defer_if_provider_waiting('affected', 'product')
    assert not gr.defer_if_provider_waiting('unrelated', 'product')
    assert gr.load_job('affected') == row
    clock[0] += timedelta(minutes=5)
    assert not gr.defer_if_provider_waiting('affected', 'product')


def test_legacy_live_shape_uses_local_wait_without_state_rewrite(isolated, monkeypatch):
    monkeypatch.setattr(gr, 'utcnow', lambda: NOW)
    make_job('legacy-shape')
    row = gr.load_job('legacy-shape')
    row.update(provider_retry={'role': 'product', 'failed_at': NOW.isoformat()},
               next_retry_at=(NOW+timedelta(minutes=5)).isoformat(),
               last_failure_code='PROVIDER_TEMPORARILY_UNAVAILABLE',
               last_failure_reason='SourceTemporarilyUnavailable: '+REASON+ASIN)
    gr._atomic_json(gr.state_path('legacy-shape'), row)
    assert queue()['provider_wait_roles'] == []
    assert queue()['eligible'] is None
    assert gr.defer_if_provider_waiting('legacy-shape', 'product')
    assert gr.load_job('legacy-shape') == row


def test_same_asin_in_multiple_jobs_does_not_prove_shared_outage(isolated, monkeypatch):
    monkeypatch.setattr(gr, 'utcnow', lambda: NOW)
    for slug in ('first', 'second'):
        make_job(slug)
        failure(slug)
    assert queue()['provider_wait_roles'] == []
    make_job('other')
    assert queue()['eligible']['slug'] == 'other'


def test_distinct_item_failure_windows_retain_shared_backoff(isolated, monkeypatch):
    clock = [NOW]
    monkeypatch.setattr(gr, 'utcnow', lambda: clock[0])
    make_job('first'); failure('first')
    clock[0] += timedelta(minutes=2)
    make_job('second'); failure('second', OTHER)
    make_job('other')
    assert queue()['provider_wait_roles'] == ['product']
    assert queue()['eligible'] is None
    first = gr.load_job('first')
    assert gr.defer_if_provider_waiting('first', 'product')
    assert gr.load_job('first') == first
    assert gr.defer_if_provider_waiting('other', 'product')
    assert gr.load_job('other')['runtime_retries'].get('product', 0) == 0
    clock[0] = NOW + timedelta(minutes=5)
    assert gr.provider_wait_roles(gr.all_jobs()) == {'product'}
    clock[0] = NOW + timedelta(minutes=7)
    assert gr.provider_wait_roles(gr.all_jobs()) == set()
    assert not gr.defer_if_provider_waiting('other', 'product')


@pytest.mark.parametrize('reason', [
    'Amazon search provider disconnected',
    'mandatory manufacturer search unavailable',
    'mandatory Amazon review-status source unavailable for invalid',
    'unrelated error mentions ' + ASIN,
])
def test_unknown_or_explicit_shared_failure_remains_role_wide(isolated, monkeypatch, reason):
    monkeypatch.setattr(gr, 'utcnow', lambda: NOW)
    make_job('first')
    gr.handle_role_failure('product', 'first',
                           ps.SourceTemporarilyUnavailable(reason),
                           before=gr.role_failure_snapshot('first'))
    make_job('other')
    assert queue()['provider_wait_roles'] == ['product']
    assert queue()['eligible'] is None
    assert gr.defer_if_provider_waiting('other', 'product')


def test_scheduled_runtime_uses_actual_queue_and_preserves_review_path(isolated, monkeypatch):
    monkeypatch.setattr(gr, 'utcnow', lambda: NOW)
    make_job('affected')
    failure('affected')
    before = gr.load_job('affected')
    calls = []
    def dispatch(role, slug='', **kw):
        request = kw.get('request') or {}
        calls.append((role, slug))
        if role == 'recovery':
            return {}
        if role == 'state_queue':
            return queue()
        if role == 'scheduler':
            assert request['operation'] == 'admit_scheduled'
            return {'allowed': True, 'slot': '16:00',
                    'receipt': {'admission_id': 'fixture::16:00'}}
        if role == 'planning':
            return {'candidates': [{'slug': 'unrelated', 'category': 'dailygoods'}], 'provider': {}}
        if role == 'fresh_create':
            assert request['admission']['receipt']['admission_id'] == 'fixture::16:00'
            make_job('unrelated')
            return {'slug': 'unrelated'}
        if role == 'planning_commit':
            return {'planning_committed': True}
        if role == 'inspect':
            assert slug == 'unrelated'
            return {'action': 'coo_review' if gr.load_job(slug)['current_stage']=='COO_REVIEW_PENDING' else 'writer'}
        if role == 'review_reset':
            return {'review_authorizations_revoked': True}
        if role == 'writer':
            return {'writer_ready': True}
        if role == 'reviewer':
            gr.set_stage(slug, 'COO_REVIEW_PENDING')
            return {'review_passed': True}
        raise AssertionError(role)
    with patch.object(rt, 'execute_role', side_effect=dispatch), patch.object(rt, 'require_publishing_enabled'):
        result = rt.run(publish=True, scheduled=True, lane='production', report_path=None)
    assert result['status'] == 'awaiting_coo_final_review' and not result['published']
    assert calls == [('recovery',''), ('state_queue',''), ('scheduler',''),
                     ('planning',''), ('fresh_create',''), ('planning_commit','unrelated'),
                     ('inspect','unrelated'), ('review_reset','unrelated'),
                     ('writer','unrelated'), ('reviewer','unrelated'), ('inspect','unrelated')]
    assert gr.load_job('affected') == before
    assert gr.load_job('unrelated')['current_stage'] == 'COO_REVIEW_PENDING'
