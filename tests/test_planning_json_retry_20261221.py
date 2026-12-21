import json, subprocess
from pathlib import Path
from unittest.mock import patch
import pytest
import codex_provider as cp
import growth_role_business as business
import growth_recovery as recovery
from candidate_first import GroupingBlocked
from planning_runtime import PlanningError

def test_planner_cli_schema_enforced_and_final_object_revalidated(tmp_path):
    (tmp_path/'config').mkdir()
    (tmp_path/'config/sellemy-codex-canon-bootstrap.md').write_text('canonical fixture')
    schema={'type':'object','properties':{'candidates':{'type':'array','minItems':1,'items':{'type':'object','properties':{'mode':{'type':'string'}}}}}}
    def run(args,**kwargs):
        assert '--ephemeral' in args and '--output-schema' in args
        assert args[args.index('--sandbox')+1]=='read-only'
        assert json.loads(Path(args[args.index('--output-schema')+1]).read_text())==cp._strict_schema(schema)
        events=[{'type':'thread.started','thread_id':'fixture'},
                {'type':'item.completed','item':{'type':'agent_message','text':run.final}}]
        return subprocess.CompletedProcess(args,0,'\n'.join(map(json.dumps,events)),'')
    with patch('api_role_binding.require_codex_route'),patch.object(cp,'_member_binding',return_value={'binding_revision':1}),patch('owner_brief_learning.load_brief_rules',return_value=''),patch.object(cp,'_required_effort',return_value='medium'),patch.object(cp,'_run',side_effect=run),patch.object(cp,'_append_usage'):
        def generate():return cp.generate_isolated(('codex',),'gpt-6-sol',schema,'fixture',timeout=10,root=tmp_path,surface_key=cp.PLANNING_SURFACE,stage='planning')
        run.final='{"candidates":[{"mode":"standard"}]}'
        assert generate()[0]['candidates'][0]['mode']=='standard'
        run.final='not JSON'
        with pytest.raises(cp.CodexProviderError):generate()
        run.final='{"candidates":[]}'
        with pytest.raises(cp.CodexProviderError):generate()

@pytest.mark.parametrize('error,held',[(GroupingBlocked('no valid arrangement',shortage=True),True),(PlanningError('non-JSON output'),False)])
def test_exact_product_repair_no_plan_holds_but_technical_failure_retries(error,held):
    slug='fixture'
    state={'source':'runtime','status':'ACTIVE','current_stage':'WRITER_PENDING','provider_retry':{'role':'planning'}}
    old={'products':[{'asin':'B000000001'}]}
    prior=[{'asin':'B000000001'}]
    records={'evidence.json':old,'product-qa-remediation.json':{'exact_review_return':True,'needs_remediation_asins':['B000000001']}}
    with patch.object(business,'read_artifact',side_effect=lambda slug,name,default=None:records.get(name,default)),patch.object(business,'load_job',return_value=state),patch('product_candidate_registry.is_ng',return_value=False),patch.object(business,'_select_candidate_first_topic',side_effect=error),patch.object(recovery,'hold_fresh_grouping') as hold,patch.object(business,'replace_product_evidence') as replace:
        with pytest.raises(type(error)):
            business._reselect_candidate_first(slug,{'slug':slug}, {'candidates':prior,'complete':True},cache_only=False)
        assert hold.called==held
        replace.assert_not_called()
        assert old['products']==prior

def test_grouping_hold_clears_expired_provider_retry_without_resetting_history():
    state={'source':'runtime','status':'ACTIVE','current_stage':'WRITER_PENDING','provider_retry':{'role':'planning'},'runtime_retries':{'planning':3},'next_retry_at':'old'}
    with patch.object(recovery,'load_job',return_value=state),patch.object(recovery,'write_artifact') as write,patch.object(recovery,'_save_state',side_effect=lambda row,**kwargs:row):
        result=recovery.hold_fresh_grouping('fixture',{'reason':'no arrangement'},'sha')
        assert result['current_stage']=='PRODUCT_HOLD'
        assert 'provider_retry' not in result and result['next_retry_at'] is None
        assert result['runtime_retries']=={'planning':3}
        assert write.call_args.args[1]=='product-hold.json'
