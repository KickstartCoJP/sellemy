"""Verify effective production instructions, not merely the changed source text."""
from pathlib import Path
from unittest.mock import patch
import json
import pytest
import codex_provider as cp
import planning_runtime as pr
from test_candidate_first_20261201 import TOPIC,product
from candidate_first import materialize

ROOT=Path(__file__).resolve().parents[1]
OLD='6商品を必ず3グループ×2商品へ一意に分割する。比較軸はtopic固有の軸を使う。'

def test_persisted_brief_migrates_without_losing_learned_rules(tmp_path):
    path=tmp_path/'brief.md'
    path.write_text('## Fixed rules\n- '+OLD+'\n## Learned\n- 同一商品の確認を維持する。\n')
    path.chmod(0o600)
    cp._ensure_brief(path,cp.PLANNING_SURFACE)
    migrated=path.read_text()
    assert OLD not in migrated
    assert '同一商品の確認を維持する。' in migrated
    assert path.stat().st_mode & 0o777 == 0o600
    cp._ensure_brief(path,cp.PLANNING_SURFACE)
    assert path.read_text()==migrated
    for stage in ('planning','writer'):
        assert OLD not in cp._stage_brief_text(path,stage)
    new=tmp_path/'new'/'brief.md';new.parent.mkdir()
    cp._ensure_brief(new,cp.PLANNING_SURFACE)
    assert OLD not in new.read_text()

@pytest.mark.parametrize('mode',['standard','features'])
def test_exact_grouping_prompt_and_valid_modes(mode,tmp_path):
    from test_candidate_first_20261201 import grouped
    rows=[product(i,'source facts '+str(i),100*i) for i in range(1,9)]
    plan={'mode':'standard','groups':[]} if mode=='standard' else grouped(rows)
    brief=tmp_path/'brief.md';brief.write_text('## Fixed rules\n- '+OLD+'\n')
    cp._ensure_brief(brief,cp.PLANNING_SURFACE)
    combined=cp._canon_bridge(ROOT,cp.PLANNING_SURFACE).read_text()+cp._stage_brief_text(brief,'planning')
    assert OLD not in combined
    assert 'three groups x two products' not in combined
    assert 'three editorial groups of two' not in (ROOT/'config/risk-based-qa-policy.md').read_text()
    def route(role,schema,prompt,local):
        assert 'standard は candidates を空にする意味ではない' in prompt
        assert schema['properties']['candidates']['minItems']==1
        result={'candidates':[plan]}
        cp._validate_required_shape(result,schema)
        return result,{}
    with patch.object(pr,'route',side_effect=route):
        topic,products,selection=materialize(TOPIC,rows)
    assert len(products)==6
    assert selection['grouping_mode']==mode
    assert len(topic['comparison_axes'])==(1 if mode=='standard' else 3)
