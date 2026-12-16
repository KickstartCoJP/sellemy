"""Growth publication must finish after its own durable feedback, not Purpose ranking."""
import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'pipeline'))
import growth_role_business as business
import growth_runtime as runtime
from adaptive_publish import AdaptivePublishController
from role_stage_client import RoleStageFailure

SLUG = 'sample'
COMMIT = '1' * 40
EVENT = 'a' * 64


def controller(tmp_path):
    config = json.loads((ROOT / 'config/adaptive_publish.json').read_text())
    config.pop('target_seed_per_day', None)
    config.pop('target_seed_feedback_count', None)
    config['feedback_task_enabled'] = True
    conf = tmp_path / 'config.json'
    conf.write_text(json.dumps(config))
    return AdaptivePublishController(ROOT, state_dir=tmp_path / 'journal', config_path=conf)


def feedback(red):
    return {'schema_version': 1, 'event_id': EVENT, 'slug': SLUG, 'commit': COMMIT,
            'overall': 'red' if red else 'green',
            'issues': ['post_publish_machine_qa_failed'] if red else [],
            'canonical_feedback_required': red,
            'artifacts': {'html_sha256': 'b' * 64}}


@pytest.mark.parametrize('red', [False, True])
def test_ordinary_publication_returns_durable_journal_and_idempotent_bridge(tmp_path, monkeypatch, red):
    adaptive = controller(tmp_path)
    canonical = tmp_path / 'canonical'
    monkeypatch.setenv('SELLEMY_AI_OS_CANONICAL_ROOT', str(canonical))
    if red:
        task = canonical / 'tasks' / ('TASK-BU002-QUALITY-FEEDBACK-' + EVENT[:16].upper())
        history = task / 'history'
        history.mkdir(parents=True)
        (task / 'task.json').write_text('{}')
        (history / '000000000002.json').write_text(json.dumps({
            'message_id': 'FEEDBACK-BU-002-' + EVENT[:16].upper(), 'status': 'in_progress',
            'detail': {'source_publication_commit': COMMIT, 'source_feedback_event_id': EVENT}}))
    def role(name, slug='', **kwargs):
        if name == 'ceo_reconcile': return {}
        if name == 'scheduler': return {'publish_paused': False}
        if name == 'state_queue': return {'eligible': {'slug': SLUG}}
        if name == 'publish': return {'commit': COMMIT}
        if name == 'postpublish':
            result = dict(kwargs['request']['growth_run'])
            business._post_publish(adaptive, result, slug, kwargs['request']['commit'])
            return result
        raise AssertionError(name)
    with (patch.object(runtime, 'execute_role', side_effect=role) as dispatch,
          patch.object(runtime, 'require_publishing_enabled'),
          patch('operating_profile.normal_profile', return_value=False),
          patch('adaptive_publish.evaluate_published_artifact', return_value=feedback(red)) as qa,
          patch('feedback_task_bridge._run_action') as action,
          patch.object(business, 'run_purpose_relation_discovery', create=True,
                       side_effect=AssertionError('Purpose is not a Growth operation')) as purpose):
        result = runtime._publication_tick({'published': False})
    assert result['status'] == 'published'
    assert result['commit'] == COMMIT
    assert result['post_publish_feedback'] == adaptive.feedback()[0] == feedback(red)
    assert len(adaptive.feedback()) == 1
    assert result['feedback_task_bridge']['required'] is red
    assert not result['feedback_task_bridge']['created']
    if red:
        assert result['feedback_task_bridge']['duplicate']
        assert len(list(history.glob('*.json'))) == 1
    qa.assert_called_once()
    action.assert_not_called()
    purpose.assert_not_called()
    assert [x.args[0] for x in dispatch.call_args_list] == ['ceo_reconcile','scheduler','state_queue','publish','postpublish']


def test_actual_feedback_bridge_failure_keeps_failure_and_commit(tmp_path):
    adaptive = controller(tmp_path)
    result = {'published': True, 'commit': COMMIT, 'status': 'published'}
    with (patch('operating_profile.normal_profile', return_value=False),
          patch('adaptive_publish.evaluate_published_artifact', return_value=feedback(True)),
          patch.object(business, 'sync_feedback_to_task_event', side_effect=TimeoutError('bridge down'))):
        with pytest.raises(business.GrowthRuntimeError, match='feedback Task/Event bridge failed'):
            business._post_publish(adaptive, result, SLUG, COMMIT)
    assert result['commit'] == COMMIT and result['published']
    assert result['status'] == 'published_feedback_failed'
    assert adaptive.feedback()[0] == feedback(True)
    assert adaptive.current_state()['quality_control_fault'] == 'feedback_task_bridge_failed'


def test_evaluation_failure_remains_fail_closed(tmp_path):
    adaptive = controller(tmp_path)
    result = {'published': True, 'commit': COMMIT, 'status': 'published'}
    with (patch('operating_profile.normal_profile', return_value=False),
          patch('adaptive_publish.evaluate_published_artifact', side_effect=ValueError('bad evidence')),
          patch.object(business, 'sync_feedback_to_task_event') as bridge):
        with pytest.raises(business.GrowthRuntimeError, match='post-publish evaluation failed'):
            business._post_publish(adaptive, result, SLUG, COMMIT)
    assert result['status'] == 'published_feedback_failed'
    assert result['commit'] == COMMIT
    assert adaptive.feedback()[0]['overall'] == 'red'
    bridge.assert_not_called()
