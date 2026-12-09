import json
from concurrent.futures import ThreadPoolExecutor

import pytest

import analytics_feedback
import growth_recovery as gr
import planner_market_discovery as market
import planning_runtime as pr
import role_stage_exec as rs


def observed(i, theme, category='dailygoods'):
    department = market.ROOTS[category]
    return {'id': f'amazon-bsr:{i}', 'theme': theme, 'category': category,
            'url': f'https://www.amazon.co.jp/gp/bestsellers/{department}/{i}',
            'observed_at': '2026-12-09T06:30:00+00:00'}


def topic(slug, observation):
    theme = observation['theme']
    return {'slug':slug, 'product_theme':theme, 'query':theme+'を選ぶ',
            'category':observation['category'], 'intent_key':slug,
            'reader_persona':None, 'discovery_queries':[theme],
            'signals':{k:.7 for k in ('search_demand','purchase_intent','product_viability',
                                     'seasonality','profitability','evidence_availability')},
            'market_seed_id':observation['id']}


@pytest.fixture
def fixture(monkeypatch, tmp_path):
    src = tmp_path/'published.json'
    src.write_text('[]')
    monkeypatch.setattr(gr, 'STATE_ROOT', tmp_path)
    monkeypatch.setattr(gr, 'JOBS_ROOT', tmp_path/'jobs')
    monkeypatch.setattr(pr, 'ARTICLES', src)
    monkeypatch.setattr(pr, '_active_topic_intents', lambda: [])
    feedback={'topic_metrics':[],'product_metrics':[]}
    monkeypatch.setattr(analytics_feedback, 'load_feedback', lambda:feedback)
    monkeypatch.setattr(pr, 'load_feedback', lambda:feedback)
    return src


def test_real_planner_entry_observes_then_picks_only_winner(monkeypatch, fixture):
    a, b = observed(123456, '鍋敷き'), observed(123457, 'せっけん置き')
    fixture.write_text(json.dumps([{'slug':'known','category':'dailygoods','product_theme':'渡さない既刊'}]))
    lookups = []
    def supply(**kwargs):
        lookups.append(kwargs)
        return [a, b]
    monkeypatch.setattr(market, 'discover_market_themes', supply)
    def provider(role,schema,prompt,local):
        assert role=='planner' and lookups
        assert a['id'] in prompt and a['theme'] in prompt and b['id'] in prompt
        assert a['url'] not in prompt  # Our receipt keeps URLs; choices need only id/label/group.
        assert 'existing_article_themes' not in prompt and '渡さない既刊' not in prompt
        assert schema['properties']['candidates']['items']['properties']['market_seed_id']['enum']==[a['id'],b['id']]
        return {'candidates':[topic('trivets-for-pots',a)]},{}
    monkeypatch.setattr(pr,'route',provider)
    result=rs._plan(provided=None,exclude=[])
    [selected]=result['candidates']
    assert selected['market_discovery']['picked']
    assert selected['market_discovery']['id']==a['id']
    assert selected['market_discovery']['url']==a['url']
    market.require_pick(selected)
    assert market.picked_index()[0]=={a['id']}
    assert b['id'] not in market.picked_index()[0]
    assert not gr.all_jobs()


def test_expired_pick_blocks_changed_slug_and_source_label(fixture):
    a=observed(123456,'手動ピーラー')
    t={**topic('handheld-vegetable-peelers',a),'market_discovery':a}
    first=market.reserve_pick(t)
    log=gr.STATE_ROOT/'fresh-topic-attempts.jsonl'
    row=json.loads(log.read_text())
    row['at']='2026-11-25T12:00:00+00:00'
    log.write_text(json.dumps(row)+'\n')
    market.require_pick(first)
    with pytest.raises(gr.NoFreshTheme):
        market.reserve_pick({**t,'slug':'later-manual-peelers'})
    b=observed(123457,'野菜用ピーラー')
    with pytest.raises(gr.NoFreshTheme):
        market.reserve_pick({**topic('later-another-peeler',b),'market_discovery':b})
    with pytest.raises(market.MarketThemeDiscoveryUnavailable):
        market.require_pick({**first,'slug':'tampered-other-slug'})


def test_parallel_planner_cannot_claim_same_market_theme(fixture):
    a=observed(123456,'石けん置き')
    def run(i):
        try:
            return market.reserve_pick({**topic(f'soap-rack-{i}',a),'market_discovery':a})
        except gr.NoFreshTheme:
            return None
    with ThreadPoolExecutor(max_workers=4) as pool:
        out=list(pool.map(run, range(6)))
    assert sum(x is not None for x in out)==1
    assert len((gr.STATE_ROOT/'fresh-topic-attempts.jsonl').read_text().splitlines())==1


def test_source_failure_does_not_invent_fallback_topic(monkeypatch, fixture):
    def fail(*a,**kw):
        raise market.MarketThemeDiscoveryUnavailable('source unavailable')
    monkeypatch.setattr(market,'_market_page',fail)
    monkeypatch.setattr(pr,'route',lambda *a:pytest.fail('no ungrounded Planner call'))
    with pytest.raises(market.MarketThemeDiscoveryUnavailable):
        rs._plan(provided=None,exclude=[])
    assert not (gr.STATE_ROOT/'fresh-topic-attempts.jsonl').exists()


@pytest.mark.parametrize('wrong', ['wrong-id','wrong-category','wrong-theme'])
def test_provider_must_choose_observed_theme(monkeypatch, fixture, wrong):
    a=observed(123456,'鍋敷き')
    row=topic('trivets-for-pots',a)
    row.update({'wrong-id':{'market_seed_id':'anything'},'wrong-category':{'category':'gadget'},
                'wrong-theme':{'product_theme':'モバイルモニター'}}[wrong])
    monkeypatch.setattr(market,'discover_market_themes',lambda **_: [a])
    monkeypatch.setattr(pr,'route',lambda *a: ({'candidates':[row]},{}))
    with pytest.raises(pr.PlanningError,match='observed market'):
        rs._plan(provided=None,exclude=[])
    assert not (gr.STATE_ROOT/'fresh-topic-attempts.jsonl').exists()


def test_scope_and_real_amazon_markup(fixture):
    url='https://www.amazon.co.jp/gp/bestsellers/kitchen/13938481'
    html="""<html><title>Amazon.co.jp 売れ筋ランキング: キッチン用品</title><ul>
    <li class="_p13n-zg-nav-tree-all_style_zg-browse-item__1rdKf"><a href="/gp/bestsellers/kitchen/123456?ref=nav">鍋敷き</a></li>
    <li class="_p13n-zg-nav-tree-all_style_zg-browse-item__1rdKf"><a href="https://example.org/gp/bestsellers/kitchen/1234567">偽カテゴリ</a></li>
    <li class="_p13n-zg-nav-tree-all_style_zg-browse-item__1rdKf"><a href="/gp/bestsellers/beauty/1234568">別レーン</a></li>
    </ul></html>"""
    assert market.parse_categories(html,url)==[{'id':'amazon-bsr:123456','theme':'鍋敷き','url':'https://www.amazon.co.jp/gp/bestsellers/kitchen/123456'}]
    with pytest.raises(market.MarketThemeDiscoveryUnavailable):
        market.parse_categories('<title>Robot Check</title>',url)
