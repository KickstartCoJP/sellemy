import sys
from pathlib import Path
from unittest.mock import patch
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'pipeline'))
import growth_role_business as g
import growth_recovery as r
from fixtures import valid_evidence

def test_identical_rejected_evidence_does_not_charge_second_independent_review(monkeypatch,tmp_path):
    monkeypatch.setattr(r,'STATE_ROOT',tmp_path)
    monkeypatch.setattr(r,'JOBS_ROOT',tmp_path/'jobs')
    monkeypatch.setattr(r,'EVENTS_PATH',tmp_path/'events.jsonl')
    e=valid_evidence(); slug=e['slug']
    for i,p in enumerate(e['products']):
        p['discovery_axis_id']=e['comparison_axes'][0 if i<3 else 1]['id']
    topic={'slug':slug,'category':e['category'],'comparison_axes':e['comparison_axes']}
    r.create_job(topic=topic,evidence=e,selection={},planning_provider={},viability_probes=[],source='legacy_repair')
    signature='|'.join(sorted(p['asin'] for p in e['products']))
    r.write_artifact(slug,'product-search-progress.json',{
        'candidates':e['products'],'reviewed_sets':[signature],
        'researched_asins':[p['asin'] for p in e['products']],
        'reuse_previous_products':True,'complete':False})
    with patch('product_candidate_registry.is_ng',return_value=False),\
         patch.object(g,'discover_products',side_effect=AssertionError('existing pool must be reused')),\
         patch.object(g,'load_feedback',return_value={}),\
         patch.object(g,'select_six',return_value=(e['products'],{})),\
         patch.object(g,'independent_review') as expensive_review:
        with pytest.raises(g.GrowthRuntimeError,match='planning_restart_required'):
            g._reselect_products(slug,cache_only=False)
        expensive_review.assert_not_called()
    assert signature in r.read_artifact(slug,'product-search-progress.json')['reviewed_sets']
    assert r.read_artifact(slug,'product-blocker.json')['needs_product_reselection'] is True
