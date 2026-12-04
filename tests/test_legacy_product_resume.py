import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'pipeline'))
import growth_recovery as g
import legacy_article_recovery as r
from candidate_first import collect
from role_stage_exec import _inspect


@pytest.fixture
def failed(tmp_path, monkeypatch):
    monkeypatch.setattr(g, 'JOBS_ROOT', tmp_path / 'jobs')
    monkeypatch.setattr(g, 'EVENTS_PATH', tmp_path / 'events.jsonl')
    monkeypatch.setattr(r, 'live_baseline_available', lambda slug, category: True)
    slug = 'actual-existing-article'
    old = g._save_state({'slug': slug, 'category':'gadget', 'source':'legacy_repair',
                        'current_stage':'PRODUCT_FAILED', 'status':'FAILED',
                        'last_failure_code':'UNCHANGED_PRODUCT_SEARCH', 'published_commit':'prior-live-commit',
                        'consecutive_quality_failures':10, 'quality_ng_by_gate':{'writer':2,'product':8}},
                       event='PRODUCT_NO_PROGRESS_FAILED')
    g.write_artifact(slug, r.MARKER, {'phase':'regular_repair'})
    g.write_artifact(slug, 'topic.json', {'slug':slug, 'category':'gadget',
                                          'product_theme':'照明', 'query':'卓上照明',
                                          'discovery_queries':['充電式照明']})
    g.write_artifact(slug, 'product-attempt-fingerprint.json', {'signature':'a'*64})
    g.write_artifact(slug, 'product-search-progress.json', {
        'candidates':[], 'excluded_asins':['ZZZZZZZZZZ'], 'queries':[{'query':'小型ランプ'}]})
    g.write_artifact(slug, 'product-blocker.json', {'needs_product_reselection':True})
    return slug, old, {'job_revision':old['updated_at'], 'failure_signature':'a'*64,
                       'reason':'変更した検索語で根拠を取得', 'discovery_queries':['読書灯', 'デスクライト']}


@pytest.mark.parametrize('with_evidence',[False,True])
def test_existing_product_failure_returns_to_normal_product(failed, with_evidence):
    slug, old, request = failed
    if with_evidence:
        g.write_artifact(slug, 'evidence.json', {'original':True})
    history = (g.job_dir(slug)/'history.jsonl').read_bytes()
    state = r.resume_terminal_product_search(slug, request)
    assert (state['status'], state['current_stage']) == ('ACTIVE','WRITER_PENDING')
    assert state['published_commit'] == old['published_commit']
    assert state['quality_ng_by_gate'] == {'writer':2,'product':0}
    assert state['consecutive_quality_failures'] == 0
    assert (g.job_dir(slug)/'history.jsonl').read_bytes().startswith(history)
    assert bool(g.read_artifact(slug, 'evidence.json', {})) == with_evidence
    assert not state.get('review_id')
    assert _inspect(slug, cache_only=False)['action'] == 'product'
    progress = g.read_artifact(slug, 'product-search-progress.json')
    assert progress['excluded_asins'] == ['ZZZZZZZZZZ'] and not progress['reuse_previous_products']
    seen = []
    def search(topic, **kwargs):
        seen.append(topic['query'])
        return []
    collect(g.read_artifact(slug, 'topic.json'), search=search,
            verify=None, dedupe=None, cache_only=True)
    assert seen == request['discovery_queries']
    with pytest.raises(ValueError, match='terminal legacy'):
        r.resume_terminal_product_search(slug, request)


@pytest.mark.parametrize('kind',['unchanged','past','old_revision','wrong_fingerprint',
                                  'not_published','other_source','missing_topic','unrelated_failure'])
def test_invalid_request_does_not_change_case(failed, monkeypatch, kind):
    slug, old, request = failed
    if kind in ('unchanged','past'):
        request['discovery_queries'] = ['充電式照明' if kind=='unchanged' else '小型ランプ']
    elif kind=='old_revision':
        request['job_revision']='old'
    elif kind=='wrong_fingerprint':
        request['failure_signature']='b'*64
    elif kind=='not_published':
        monkeypatch.setattr(r, 'live_baseline_available', lambda *args: False)
    elif kind=='missing_topic':
        g.write_artifact(slug, 'topic.json', {})
    elif kind=='unrelated_failure':
        g._atomic_json(g.state_path(slug), {**old,'last_failure_code':'SOMETHING_ELSE'})
    else:
        g._atomic_json(g.state_path(slug), {**old,'source':'runtime'})
    before = g.state_path(slug).read_bytes()
    with pytest.raises(ValueError):
        r.resume_terminal_product_search(slug, request)
    assert g.state_path(slug).read_bytes() == before
    assert not g.read_artifact(slug, 'legacy-product-recovery.json', {})


def test_interrupted_handoff_can_replay_same_exact_request(failed):
    slug, old, request = failed
    real = r.write_artifact
    def interrupt(slug, name, value):
        if name == 'product-search-progress.json':
            raise OSError('interrupted')
        return real(slug, name, value)
    with patch('legacy_article_recovery.write_artifact', side_effect=interrupt), pytest.raises(OSError):
        r.resume_terminal_product_search(slug, request)
    assert g.load_job(slug)==old
    with pytest.raises(ValueError, match='different Product recovery input'):
        r.resume_terminal_product_search(slug, {**request,'reason':'different'})
    assert r.resume_terminal_product_search(slug, request)['status']=='ACTIVE'


def test_ordinary_collection_still_starts_with_theme():
    seen=[]
    def search(topic, **kwargs):
        seen.append(topic['query'])
        return []
    collect({'product_theme':'照明','discovery_queries':['読書灯']},
            search=search, verify=None, dedupe=None, cache_only=True)
    assert seen==['照明','読書灯']
