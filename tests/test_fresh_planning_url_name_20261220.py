import pytest
from unittest.mock import patch
import planning_runtime as p

AXES=[{'id':'opening','label':'開口','keywords':['封筒式']},{'id':'texture','label':'生地','keywords':['綿'] }]
BASE={'category':'dailygoods','query':'枕カバー','product_theme':'枕カバー','intent_key':'washable pillowcases','reader_persona':{'reader':'買い替える成人','knowledge_level':'初めて選ぶ人','purchase_goal':'枕に合わせる','editorial_depth':'生地と口を比べる'},'signals':{}}

def call(slug, *, candidate_first=True, fixed=None):
    row={**BASE,'slug':slug,**({'discovery_queries':['枕カバー']} if candidate_first else {'comparison_axes':AXES})}
    with patch.object(p,'_context',return_value={}),patch.object(p,'route',return_value=({'candidates':[row]},{})):
        return p.discover_candidates(candidate_first=candidate_first,fixed=fixed)[0]

@pytest.mark.parametrize('mode',[True,False])
@pytest.mark.parametrize('slug',['pillowcases','smartwatches','drape-curtains'])
def test_fresh_slug_only(mode,slug):
    out=call(slug,candidate_first=mode)
    p.validate_candidate(out)
    assert out['slug']==(slug+'-comparison' if '-' not in slug else slug)
    assert out['intent_key']==BASE['intent_key'] and out['product_theme']==BASE['product_theme']

def test_replan_keeps_existing_identity():
    fixed={'slug':'old-url','category':'dailygoods','product_theme':'枕カバー'}
    assert call('old-url',fixed=fixed)['slug']=='old-url'

@pytest.mark.parametrize('slug',['../bad','with spaces','old_url','UPPER','double--dash'])
def test_never_normalize_invalid_syntax(slug):
    row={**BASE,'slug':slug,'discovery_queries':['枕カバー']}
    with patch.object(p,'_context',return_value={}),patch.object(p,'route',return_value=({'candidates':[row]},{})):
        out=p.discover_candidates(candidate_first=True)
    assert not out and out.invalid_slug_positions==(0,)
    with pytest.raises(p.PlanningError):
        p.validate_candidate({**row,'comparison_axes':[p.POPULAR_AXIS],'candidate_first':True})
