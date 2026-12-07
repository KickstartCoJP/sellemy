from __future__ import annotations

import json
import sys
import tempfile
import unittest
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'pipeline'))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from adaptive_publish import AdaptivePublishController, evaluate_published_artifact, load_config, publish_slots_for_target  # noqa: E402
from fixtures import valid_evidence, valid_payload  # noqa: E402
from renderer import render_article  # noqa: E402


def feedback(event_id: str, grade: str, issues: list[str] | None = None) -> dict:
    return {
        'schema_version': 1,
        'event_id': event_id,
        'slug': event_id,
        'commit': f'commit-{event_id}',
        'evaluated_at': '2026-09-17T00:00:00+00:00',
        'overall': grade,
        'evaluation_basis': 'ceo_review_arrival',
        'source': 'runtime',
        'issues': issues or [],
    }


class AdaptiveControllerTests(unittest.TestCase):
    def controller(self, root: Path, state: Path) -> AdaptivePublishController:
        config = json.loads((ROOT / 'config' / 'adaptive_publish.json').read_text(encoding='utf-8'))
        config['initial_target_per_day'] = 2
        config.pop('target_seed_per_day', None)
        config.pop('target_seed_feedback_count', None)
        config_path = state / 'adaptive_publish.test.json'
        config_path.write_text(json.dumps(config, ensure_ascii=False), encoding='utf-8')
        return AdaptivePublishController(root, state_dir=state, config_path=config_path)

    def test_legacy_machine_green_does_not_raise_target(self):
        with tempfile.TemporaryDirectory() as directory:
            controller = self.controller(ROOT, Path(directory))
            rows = [feedback(f'legacy-{i}', 'green') for i in range(20)]
            for row in rows:
                row.pop('evaluation_basis')
            state = controller.derive_state(rows)
            self.assertEqual(state['target_per_day'], 2)
            self.assertEqual(state['green_streak'], 0)

    def test_ceo_review_arrival_is_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            controller = self.controller(ROOT, Path(directory))
            first, _ = controller.record_ceo_review_arrival('slug-a', 'hash-a')
            second, state = controller.record_ceo_review_arrival('slug-a', 'hash-a')
            self.assertEqual(first['event_id'], second['event_id'])
            self.assertEqual(state['feedback_count'], 1)
            self.assertEqual(first['evaluation_basis'], 'ceo_review_arrival')

    def test_green_streak_increases_frequency_stepwise(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            controller = self.controller(ROOT, root)
            controller.record_feedback(feedback('green-0', 'green'))
            self.assertEqual(controller.current_state()['target_per_day'], 2)
            controller.record_feedback(feedback('green-1', 'green'))
            self.assertEqual(controller.current_state()['target_per_day'], 2)
            controller.record_feedback(feedback('green-2', 'green'))
            self.assertEqual(controller.current_state()['target_per_day'], 3)
            controller.record_feedback(feedback('green-3', 'green'))
            self.assertEqual(controller.current_state()['target_per_day'], 4)
            self.assertFalse(controller.current_state()['ceo_alert_required'])

    def test_yellow_or_red_decreases_frequency(self):
        with tempfile.TemporaryDirectory() as directory:
            controller = self.controller(ROOT, Path(directory))
            for index in range(3):
                controller.record_feedback(feedback(f'green-{index}', 'green'))
            controller.record_feedback(feedback('yellow', 'yellow', ['minor']))
            self.assertEqual(controller.current_state()['target_per_day'], 2)
            controller.record_feedback(feedback('red', 'red', ['major']))
            self.assertEqual(controller.current_state()['target_per_day'], 1)

    def test_persistent_red_at_minimum_requires_ceo_alert_and_pause(self):
        with tempfile.TemporaryDirectory() as directory:
            controller = self.controller(ROOT, Path(directory))
            controller.record_feedback(feedback('red-1', 'red', ['major']))
            controller.record_feedback(feedback('red-2', 'red', ['major']))
            _row, state = controller.record_feedback(feedback('red-3', 'red', ['major']))
            self.assertEqual(state['target_per_day'], 1)
            self.assertTrue(state['ceo_alert_required'])
            self.assertTrue(state['publish_paused'])
            self.assertTrue(state['ceo_alert_detail']['task_event_required'])

    def test_state_projection_recovers_from_interrupted_or_stale_projection(self):
        with tempfile.TemporaryDirectory() as directory:
            controller = self.controller(ROOT, Path(directory))
            controller.record_feedback(feedback('green-1', 'green'))
            controller.state_path.write_text('{"target_per_day": 99}\n', encoding='utf-8')
            recovered = controller.current_state()
            self.assertEqual(recovered['target_per_day'], 2)
            self.assertEqual(json.loads(controller.state_path.read_text(encoding='utf-8')), recovered)

    def test_feedback_recording_is_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            controller = self.controller(ROOT, Path(directory))
            row = feedback('same', 'green')
            first, first_state = controller.record_feedback(row)
            retried = deepcopy(row)
            retried['evaluated_at'] = '2026-09-17T00:01:00+00:00'
            second, second_state = controller.record_feedback(retried)
            self.assertEqual(first, second)
            self.assertEqual(first_state, second_state)
            self.assertEqual(len(controller.feedback()), 1)


    def test_algorithmic_slots_cover_every_target_from_one_to_96(self):
        config = load_config(ROOT / 'config' / 'adaptive_publish.json')
        for target in range(1, 97):
            slots = publish_slots_for_target(config, target)
            self.assertEqual(len(slots), target)
            self.assertEqual(len(set(slots)), target)
        self.assertEqual(publish_slots_for_target(config, 2), ['00:00', '12:00'])
        self.assertEqual(publish_slots_for_target(config, 3), ['00:00', '08:00', '16:00'])
        self.assertEqual(len(publish_slots_for_target(config, 48)), 48)
        self.assertEqual(publish_slots_for_target(config, 96), [f'{h:02d}:{m:02d}' for h in range(24) for m in (0, 15, 30, 45)])

    def test_twelve_per_day_is_two_hour_spacing_and_24_is_hourly(self):
        config = load_config(ROOT / 'config' / 'adaptive_publish.json')
        twelve = publish_slots_for_target(config, 12)
        self.assertEqual(twelve, [f'{hour:02d}:00' for hour in range(0, 24, 2)])
        twenty_four = publish_slots_for_target(config, 24)
        self.assertEqual(twenty_four, [f'{hour:02d}:00' for hour in range(24)])

    def test_controller_can_reach_configured_24_per_day_cap(self):
        with tempfile.TemporaryDirectory() as directory:
            controller = self.controller(ROOT, Path(directory))
            for index in range(24):
                controller.record_feedback(feedback(f'green-cap-{index}', 'green'))
            state = controller.current_state()
            self.assertEqual(state['target_per_day'], 24)
            self.assertEqual(state['maximum_target_per_day'], 96)


    def test_target_seed_preserves_current_target_when_cap_is_raised(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            config = json.loads((ROOT / 'config' / 'adaptive_publish.json').read_text(encoding='utf-8'))
            config['target_seed_per_day'] = 24
            config['target_seed_feedback_count'] = 3
            config_path = state / 'seeded.json'
            config_path.write_text(json.dumps(config), encoding='utf-8')
            controller = AdaptivePublishController(ROOT, state_dir=state, config_path=config_path)
            controller.feedback_path.parent.mkdir(parents=True, exist_ok=True)
            controller.feedback_path.write_text(
                ''.join(json.dumps(feedback(f'pre-seed-{index}', 'green')) + '\n' for index in range(3)),
                encoding='utf-8',
            )
            self.assertEqual(controller.current_state()['target_per_day'], 24)
            for index in range(3):
                controller.record_feedback(feedback(f'post-seed-{index}', 'green'))
            self.assertEqual(controller.current_state()['target_per_day'], 25)
            self.assertEqual(controller.current_state()['maximum_target_per_day'], 96)

    def test_configured_target_reset_preserves_history_and_resumes_at_96(self):
        config = load_config(ROOT / 'config' / 'adaptive_publish.json')
        self.assertEqual(config['target_seed_per_day'], 96)
        self.assertEqual(config['target_seed_feedback_count'], 1098)
        with tempfile.TemporaryDirectory() as directory:
            controller = AdaptivePublishController(ROOT, state_dir=Path(directory))
            rows = [feedback(f'old-{i}', 'red') for i in range(config['target_seed_feedback_count'])]
            self.assertEqual(controller.derive_state(rows)['target_per_day'], 96)
            self.assertEqual(controller.derive_state(rows + [feedback('new-ng', 'red')])['target_per_day'], 95)
            self.assertEqual(len(publish_slots_for_target(config, 96)), 96)

    def test_96_cap_preserves_adaptive_feedback_and_existing_recovery_plan(self):
        from datetime import date
        with tempfile.TemporaryDirectory() as directory:
            controller = self.controller(ROOT, Path(directory))
            rows = [feedback(f'green-96-{i}', 'green') for i in range(100)]
            state = controller.derive_state(rows)
            self.assertEqual(state['target_per_day'], 96)
            self.assertEqual(controller.derive_state(rows + [feedback('red-96', 'red')])['target_per_day'], 95)
            today = date(2026, 12, 6)
            plan = {'date': today.isoformat(), 'target_per_day': 48, 'slots': ['00:00', '00:30']}
            controller.recovery_schedule_path.write_text(json.dumps(plan))
            self.assertEqual(controller._active_slots(today, state), plan['slots'])

    def test_three_per_day_uses_midnight_eight_and_sixteen(self):
        with tempfile.TemporaryDirectory() as directory:
            controller = self.controller(ROOT, Path(directory))
            for index in range(3):
                row = feedback(f'prior-green-{index}', 'green')
                row['evaluated_at'] = f'2026-09-16T0{index}:00:00+00:00'
                controller.record_feedback(row)
            zone = ZoneInfo('Asia/Tokyo')
            first = controller.admit_scheduled(datetime(2026, 9, 18, 0, 0, tzinfo=zone))
            off_slot = controller.admit_scheduled(datetime(2026, 9, 18, 4, 0, tzinfo=zone))
            second = controller.admit_scheduled(datetime(2026, 9, 18, 8, 0, tzinfo=zone))
            self.assertTrue(first['allowed'])
            self.assertEqual(off_slot['reason'], 'slot_not_enabled_for_target')
            self.assertTrue(second['allowed'])

    def test_preclaimed_admission_can_be_validated_without_double_admit(self):
        with tempfile.TemporaryDirectory() as directory:
            controller = self.controller(ROOT, Path(directory))
            for index in range(3):
                row = feedback(f'prior-green-{index}', 'green')
                row['evaluated_at'] = f'2026-09-16T0{index}:00:00+00:00'
                controller.record_feedback(row)
            zone = ZoneInfo('Asia/Tokyo')
            first = controller.admit_scheduled(datetime(2026, 9, 18, 0, 0, tzinfo=zone))
            validated = controller.validate_scheduled_admission(first['receipt']['admission_id'])
            duplicate = controller.admit_scheduled(datetime(2026, 9, 18, 0, 0, tzinfo=zone))
            self.assertTrue(validated['allowed'])
            self.assertEqual(validated['reason'], 'preclaimed_scheduled_slot')
            self.assertEqual(validated['slot'], '00:00')
            self.assertFalse(duplicate['allowed'])
            self.assertEqual(duplicate['reason'], 'slot_already_admitted')

    def test_failure_retries_halfway_without_moving_downstream_slots(self):
        with tempfile.TemporaryDirectory() as directory:
            controller = self.controller(ROOT, Path(directory))
            for index in range(3):
                row = feedback(f'prior-green-{index}', 'green')
                row['evaluated_at'] = f'2026-09-16T0{index}:00:00+00:00'
                controller.record_feedback(row)
            zone = ZoneInfo('Asia/Tokyo')
            controller.admit_scheduled(datetime(2026, 9, 18, 0, 0, tzinfo=zone))
            r1 = controller.reschedule_after_failure(failed_slot='00:00', now=datetime(2026, 9, 18, 0, 2, tzinfo=zone))
            self.assertEqual(r1['mode'], 'local_recovery')
            self.assertEqual(r1['next_slot'], '04:00')
            self.assertEqual(r1['slots'], ['00:00', '04:00', '08:00', '16:00'])
            self.assertTrue(controller.admit_scheduled(datetime(2026, 9, 18, 4, 0, tzinfo=zone))['allowed'])

    def test_recovery_sequence_is_four_six_seven_then_full_recompose(self):
        with tempfile.TemporaryDirectory() as directory:
            controller = self.controller(ROOT, Path(directory))
            for index in range(3):
                row = feedback(f'prior-green-{index}', 'green')
                row['evaluated_at'] = f'2026-09-16T0{index}:00:00+00:00'
                controller.record_feedback(row)
            zone = ZoneInfo('Asia/Tokyo')
            controller.admit_scheduled(datetime(2026, 9, 18, 0, 0, tzinfo=zone))
            r1 = controller.reschedule_after_failure(failed_slot='00:00', now=datetime(2026, 9, 18, 0, 2, tzinfo=zone))
            controller.admit_scheduled(datetime(2026, 9, 18, 4, 0, tzinfo=zone))
            r2 = controller.reschedule_after_failure(failed_slot='04:00', now=datetime(2026, 9, 18, 4, 2, tzinfo=zone))
            controller.admit_scheduled(datetime(2026, 9, 18, 6, 0, tzinfo=zone))
            r3 = controller.reschedule_after_failure(failed_slot='06:00', now=datetime(2026, 9, 18, 6, 2, tzinfo=zone))
            controller.admit_scheduled(datetime(2026, 9, 18, 7, 0, tzinfo=zone))
            r4 = controller.reschedule_after_failure(failed_slot='07:00', now=datetime(2026, 9, 18, 7, 2, tzinfo=zone))
            self.assertEqual(r1['next_slot'], '04:00')
            self.assertEqual(r2['next_slot'], '06:00')
            self.assertEqual(r3['next_slot'], '07:00')
            self.assertEqual(r4['mode'], 'full_recompose')
            self.assertEqual(r4['next_slot'], '08:00')
            self.assertEqual(r4['slots'][-3:], ['08:00', '13:20', '18:40'])

    def test_successful_recovery_keeps_original_downstream_schedule(self):
        with tempfile.TemporaryDirectory() as directory:
            controller = self.controller(ROOT, Path(directory))
            for index in range(3):
                row = feedback(f'prior-green-{index}', 'green')
                row['evaluated_at'] = f'2026-09-16T0{index}:00:00+00:00'
                controller.record_feedback(row)
            zone = ZoneInfo('Asia/Tokyo')
            controller.admit_scheduled(datetime(2026, 9, 18, 0, 0, tzinfo=zone))
            controller.reschedule_after_failure(failed_slot='00:00', now=datetime(2026, 9, 18, 0, 2, tzinfo=zone))
            controller.record_feedback({
                **feedback('recovery-success', 'green'),
                'evaluated_at': '2026-09-17T19:05:00+00:00',
            })
            self.assertEqual(controller.current_state()['target_per_day'], 4)
            self.assertTrue(controller.admit_scheduled(datetime(2026, 9, 18, 8, 0, tzinfo=zone))['allowed'])
            self.assertTrue(controller.admit_scheduled(datetime(2026, 9, 18, 16, 0, tzinfo=zone))['allowed'])

    def test_evaluator_failure_is_durable_red_without_stopping_all_publication(self):
        with tempfile.TemporaryDirectory() as directory:
            controller = self.controller(ROOT, Path(directory))
            row, state = controller.record_evaluation_failure(
                slug='broken-eval', commit='abc', growth_run={'published': True, 'commit': 'abc'},
                error=RuntimeError('evaluator unavailable'),
            )
            self.assertEqual(row['overall'], 'red')
            self.assertIn('post_publish_evaluation_failed', row['issues'])
            self.assertEqual(state['target_per_day'], 2)
            self.assertEqual(state['quality_control_fault'], 'post_publish_evaluation_failed')
            self.assertFalse(state['publish_paused'])
            self.assertFalse(state['ceo_alert_required'])

    def test_bridge_failure_is_durable_red_without_stopping_all_publication(self):
        with tempfile.TemporaryDirectory() as directory:
            controller = self.controller(ROOT, Path(directory))
            row, state = controller.record_bridge_failure(
                slug='broken-bridge', commit='abc', growth_run={'published': True, 'commit': 'abc'},
                error=RuntimeError('task event unavailable'),
            )
            self.assertIn('feedback_task_bridge_failed', row['issues'])
            self.assertEqual(state['quality_control_fault'], 'feedback_task_bridge_failed')
            self.assertFalse(state['publish_paused'])


    def test_repeated_technical_failures_do_not_trigger_ceo_quality_stop(self):
        with tempfile.TemporaryDirectory() as directory:
            controller = self.controller(ROOT, Path(directory))
            for index in range(4):
                controller.record_bridge_failure(
                    slug=f'bridge-{index}', commit=f'commit-{index}',
                    growth_run={'published': True, 'commit': f'commit-{index}'},
                    error=TimeoutError('Task bridge timeout'),
                )
            state = controller.current_state()
            self.assertEqual(state['target_per_day'], 2)
            self.assertFalse(state['ceo_alert_required'])
            self.assertFalse(state['publish_paused'])
            self.assertEqual(state['quality_control_fault'], 'feedback_task_bridge_failed')
            zone = ZoneInfo('Asia/Tokyo')
            admission = controller.admit_scheduled(datetime(2026, 9, 18, 0, 0, tzinfo=zone))
            self.assertTrue(admission['allowed'])

    def test_quality_control_fault_clears_after_verified_green_feedback(self):
        with tempfile.TemporaryDirectory() as directory:
            controller = self.controller(ROOT, Path(directory))
            controller.record_evaluation_failure(
                slug='broken-eval', commit='abc', growth_run={'published': True, 'commit': 'abc'},
                error=RuntimeError('evaluator unavailable'),
            )
            _row, state = controller.record_feedback(feedback('recovery-green', 'green'))
            self.assertIsNone(state['quality_control_fault'])
            self.assertFalse(state['publish_paused'])


class PostPublishEvaluatorTests(unittest.TestCase):
    def _artifact_root(self, base: Path, *, duplicate: bool) -> tuple[Path, str]:
        payload, evidence = valid_payload(), valid_evidence()
        slug = payload['slug']
        (base / 'data' / 'payloads').mkdir(parents=True)
        (base / 'data' / 'evidence').mkdir(parents=True)
        (base / 'data' / 'eyecatch-receipts').mkdir(parents=True)
        (base / 'article' / payload['category']).mkdir(parents=True)
        (base / 'json').mkdir(parents=True)
        (base / 'data' / 'payloads' / f'{slug}.json').write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
        (base / 'data' / 'evidence' / f'{slug}.json').write_text(json.dumps(evidence, ensure_ascii=False), encoding='utf-8')
        (base / 'data' / 'eyecatch-receipts' / f'{slug}.json').write_text(json.dumps({
            'generation_method': 'codex_cli_imagegen', 'role_id': 'bu-codex-sellemy-designer', 'image_sha256': 'abc123',
        }), encoding='utf-8')
        (base / 'article' / payload['category'] / f'{slug}.html').write_text(
            render_article(payload, evidence), encoding='utf-8'
        )
        articles = [{'slug': slug, 'title': payload['h1'], 'summary': payload['summary']}]
        if duplicate:
            articles.append({
                'slug': 'near-duplicate-existing',
                'title': payload['h1'],
                'summary': ' '.join(str(payload.get(key, '')) for key in ('lead', 'summary', 'how_to_choose', 'conclusion')),
            })
        else:
            articles.append({'slug': 'distinct-existing', 'title': '真夏の屋外用携帯扇風機', 'summary': '風量と電池寿命を比較します。'})
        (base / 'json' / 'articles.json').write_text(json.dumps(articles, ensure_ascii=False), encoding='utf-8')
        return base, slug

    def test_duplicate_near_article_degrades_novelty(self):
        with tempfile.TemporaryDirectory() as directory:
            root, slug = self._artifact_root(Path(directory), duplicate=True)
            result = evaluate_published_artifact(
                root=root, slug=slug, commit='abc',
                growth_run={'published': True, 'commit': 'abc'},
                config=load_config(ROOT / 'config' / 'adaptive_publish.json'),
                prior_feedback=[],
            )
            self.assertIn(result['topic_novelty']['grade'], {'yellow', 'red'})
            self.assertEqual(result['topic_novelty']['nearest_slug'], 'near-duplicate-existing')
            self.assertIn('topic_novelty_near_duplicate', result['issues'])

    def test_legacy_mechanically_clean_artifact_without_acceptance_is_not_a_postpublish_veto(self):
        result = evaluate_published_artifact(
            root=ROOT, slug='autumn-hand-creams-6-picks', commit='abc',
            growth_run={'published': True, 'commit': 'abc'},
            config=load_config(ROOT / 'config' / 'adaptive_publish.json'),
            prior_feedback=[],
        )
        self.assertEqual(result['overall'], 'green')
        self.assertEqual(result['content_quality']['grade'], 'green')
        self.assertEqual(result['topic_novelty']['grade'], 'green')
        self.assertFalse(result['canonical_feedback_required'])
        self.assertNotIn('post_publish_machine_qa_failed', result['issues'])
        self.assertEqual(len(result['event_id']), 64)

    def test_postpublish_actual_publication_evidence_mismatch_is_red(self):
        result = evaluate_published_artifact(
            root=ROOT, slug='autumn-hand-creams-6-picks', commit='abc',
            growth_run={'published': True, 'commit': 'different'},
            config=load_config(ROOT / 'config' / 'adaptive_publish.json'),
            prior_feedback=[],
        )
        self.assertEqual(result['overall'], 'red')
        self.assertIn('publication_evidence_mismatch', result['issues'])

    def test_same_publication_has_stable_id_when_report_timestamps_change(self):
        first = evaluate_published_artifact(
            root=ROOT, slug='autumn-hand-creams-6-picks', commit='abc',
            growth_run={'published': True, 'commit': 'abc', 'finished_at': 'first'},
            config=load_config(ROOT / 'config' / 'adaptive_publish.json'),
            prior_feedback=[],
        )
        second = evaluate_published_artifact(
            root=ROOT, slug='autumn-hand-creams-6-picks', commit='abc',
            growth_run={'published': True, 'commit': 'abc', 'finished_at': 'second'},
            config=load_config(ROOT / 'config' / 'adaptive_publish.json'),
            prior_feedback=[],
        )
        self.assertEqual(first['event_id'], second['event_id'])
        self.assertEqual(first['artifacts'], second['artifacts'])


if __name__ == '__main__':
    unittest.main()
