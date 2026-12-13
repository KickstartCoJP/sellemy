from copy import deepcopy
from pathlib import Path
import sys, unittest
from unittest.mock import Mock, patch

sys.path[:0]=[str(Path(__file__).resolve().parents[1]/'pipeline'),str(Path(__file__).resolve().parent)]
from candidate_first import collect, materialize
from discovery_adapters import parse_amazon_search_results
from payload_schema import validate_evidence,validate_payload,match_refs,PayloadValidationError
from editorial_plan import build_editorial_plan
from editorial_qa import article_text
from fixtures import valid_payload
from renderer import render_article

TOPIC={'slug':'comparison-article','category':'dailygoods','product_theme':'フライパン','discovery_queries':['調理用パン','フライパン 調理']}

def product(i,attrs='',price=None, verified=True):
    return {'asin':f'B{i:09}', 'amazon_title':f'テスト用型番{i} 洋服ブラシ',
            'image_url':f'https://images.example.test/{i}.jpg','review_count':1000-i,'rating':4.2,
            'observed_price':price,'candidate_price_source':'amazon_jp_listing',
            'candidate_price_observed_at':'2026-12-01T01:00:00+00:00',
            'sources':[{'verified':verified,'url':f'https://maker.example.test/{i}','excerpt':attrs}]}

def evidence(topic,selected,selection):
    from growth_role_business import build_evidence
    return build_evidence(topic, selected, selection)

def dedupe(rows):
    return (list({r['asin']: r for r in rows}.values()), [])

def grouped(rows, mode='features', ids=('soft_brush','firm_brush'), labels=('柔らかいブラシ','硬いブラシ'), indexes=((2,3),(4,5))):
    groups=[]
    for axis,label,indices in zip(ids,labels,indexes):
        entries=[]
        for i in indices:
            row=rows[i]
            source=row['sources'][0]
            entries.append({'asin':row['asin'],'source_url':source['url'] if mode=='features' else '',
                            'quote':source['excerpt'] if mode=='features' else ''})
        groups.append({'id':axis,'label':label,'products':entries})
    return {'mode':mode,'groups':groups}

def planned_materialize(rows, plan):
    with patch('planning_runtime.plan_candidate_groups',return_value=(plan,{'source':'test'})) as planner:
        result=materialize(TOPIC,rows)
    planner.assert_called_once()
    assert planner.call_args.args[1]==rows
    return result

STANDARD={'mode':'standard','groups':[]}


class CandidateFirstTest(unittest.TestCase):
    def test_pool_is_broad_then_capped_instead_of_ten_per_axis(self):
        search=Mock(side_effect=[[product(i) for i in range(18)],
                                 [product(i) for i in range(10,38)]])
        pool,trace=collect(TOPIC,search=search,verify=lambda p,**_:p,dedupe=dedupe,cache_only=False)
        self.assertEqual(len(pool),30)
        self.assertEqual([q['added'] for q in trace['attempts']],[18,12])
        self.assertEqual([q['query'] for q in trace['attempts']],['フライパン','調理用パン'])
        self.assertEqual(search.call_count,2)
    def test_compare_real_features_before_price(self):
        rows=[product(i,('柔らかい毛' if i in (3,4) else '硬い毛' if i in (5,6) else ''),100*i) for i in range(1,10)]
        plan=grouped(rows)
        topic,selected,selection=planned_materialize(rows,plan)
        self.assertEqual(selection['grouping_mode'],'features')
        self.assertEqual(selection['planner_grouping_version'],1)
        self.assertEqual([g['id'] for g in topic['comparison_axes']],['popular','soft_brush','firm_brush'])
        self.assertEqual([len(g['products']) for g in selection['axes']],[2,2,2])
        for group in selection['axes'][1:]:
            for p in group['products']:
                self.assertEqual(p['anchor']['quote'],rows[int(p['asin'][1:])-1]['sources'][0]['excerpt'])
        self.assertEqual(len(selected),6)
        validate_evidence(evidence(topic,selected,selection))

    def test_price_path_only_from_live_observations(self):
        rows=[product(i,'小型。',100*i) for i in range(1,11)]
        plan=grouped(rows,mode='price',ids=('price_lower','price_higher'),labels=('価格を抑える','予算に余裕がある'),indexes=((2,3),(8,9)))
        topic,selected,selection=planned_materialize(rows,plan)
        self.assertEqual(selection['grouping_mode'],'price')
        self.assertEqual([g['id'] for g in topic['comparison_axes']],['popular','price_lower','price_higher'])
        validate_evidence(evidence(topic,selected,selection))
        self.assertEqual([r['observed_price'] for r in selected[2:]],[300,400,900,1000])
        for r in rows: r['candidate_price_source']='cache'
        with self.assertRaises(ValueError):
            planned_materialize(rows,plan)
        self.assertEqual(planned_materialize(rows,STANDARD)[2]['grouping_mode'],'standard')

    def test_unverified_quote_does_not_become_group(self):
        rows=[product(i,'Cordless' if i<=5 else 'Corded',None,False) for i in range(1,11)]
        with self.assertRaises(ValueError):
            planned_materialize(rows,grouped(rows))
        topic,selected,selection=planned_materialize(rows,STANDARD)
        self.assertEqual(selection['grouping_mode'],'standard')
        self.assertEqual([a['id'] for a in topic['comparison_axes']],['popular'])
        self.assertEqual(len(selected),6)

    def test_planner_is_called_with_complete_pool_and_existing_route(self):
        from planning_runtime import plan_candidate_groups
        rows=[product(i,'soft hair' if i in (3,4) else 'firm hair') for i in range(1,11)]
        plan={**grouped(rows), 'eligible_asins':[r['asin'] for r in rows], 'reason':''}
        with patch('planning_runtime.route',return_value=({'candidates':[plan]},{'route_selected':'codex'})) as route:
            topic,six,selection=materialize(TOPIC,rows)
        route.assert_called_once()
        stage,schema,prompt,local=route.call_args.args
        self.assertEqual(stage,'planner')
        for row in rows:
            self.assertIn(row['asin'],prompt)
            self.assertIn(row['sources'][0]['url'],prompt)
        self.assertEqual(topic['_grouping_provider_metadata']['route_selected'],'codex')
        self.assertEqual(selection['grouping_mode'],'features')

    def test_observed_titles_support_groups_without_detail_page_excerpt(self):
        rows=[product(i,price=100*i) for i in range(1,9)]
        for row in rows:
            row['sources']=[]
        for idx in (2,3):
            rows[idx]['amazon_title']+=' ダイヤル操作'
        for idx in (4,5):
            rows[idx]['amazon_title']+=' テンキー操作'
        plan={'mode':'features','groups':[]}
        for axis,label,indexes in [('dial','ダイヤル操作',(2,3)),('numeric_keys','テンキー操作',(4,5))]:
            plan['groups'].append({'id':axis,'label':label,'products':[
                {'asin':rows[i]['asin'],'source_url':'https://www.amazon.co.jp/dp/'+rows[i]['asin'],'quote':label}
                for i in indexes]})
        topic,six,selection=planned_materialize(rows,plan)
        self.assertEqual(selection['grouping_mode'],'features')
        validate_evidence(evidence(topic,six,selection))
        plan['groups'][0]['products'][0]['source_url']='https://www.amazon.co.jp/dp/'+rows[3]['asin']
        with self.assertRaises(ValueError):
            planned_materialize(rows,plan)

    def test_duplicate_or_unknown_planner_assignment_rejected(self):
        rows=[product(i,'毛の硬さ') for i in range(1,9)]
        for bad_asin in (rows[0]['asin'],rows[2]['asin'],'B000009999'):
            plan=grouped(rows)
            plan['groups'][1]['products'][0]['asin']=bad_asin
            with self.assertRaises(ValueError):
                planned_materialize(rows,plan)

    def test_historical_feature_receipt_still_validates(self):
        rows=[product(i,'Removable handle' if i in (3,4) else 'Fixed handle' if i in (5,6) else '') for i in range(1,9)]
        plan=grouped(rows,ids=('handle_detachable','fixed_handle'),labels=('取っ手を外せるタイプ','取っ手が固定されたタイプ'))
        topic,six,selection=planned_materialize(rows,plan)
        selection.pop('planner_grouping_version')
        validate_evidence(evidence(topic,six,selection))

    def test_flat_receives_six_distinct_refs_in_one_article_group(self):
        topic,six,selection=planned_materialize([product(i) for i in range(1,9)],STANDARD)
        p=valid_payload()
        p['slug']=topic['slug']; p['category']=topic['category']
        p['comparison_groups']=[{'id':'popular','title':'定番の道具','angle':'毎日の手入れに使う道具です。',
                                  'product_refs':[x['ref'] for x in p['products']]}]
        ev=evidence(topic,six,selection)
        validate_evidence(ev);validate_payload(p);match_refs(p,ev)
        self.assertEqual(len(article_text(p)['comparison_groups']),1)
        self.assertEqual(len(build_editorial_plan(topic,ev)['selected_axis_groups']),1)
        self.assertIn('定番の道具',render_article(p,ev))
        wrong=deepcopy(ev);wrong['selection']['grouping_mode']='features'
        with self.assertRaises(PayloadValidationError):validate_evidence(wrong)
        three=valid_payload();three['slug']=p['slug'];three['category']=p['category']
        with self.assertRaises(PayloadValidationError):match_refs(three,ev)
    def test_feature_anchor_tamper_rejected(self):
        rows=[product(i,'Removable handle' if i in (3,4) else 'Fixed handle' if i in (5,6) else '') for i in range(1,9)]
        topic,six,selection=planned_materialize(rows,grouped(rows))
        ev=evidence(topic,six,selection)
        ev['selection']['axes'][1]['products'][0]['anchor']['quote']='made up'
        with self.assertRaises(PayloadValidationError):validate_evidence(ev)

    def test_existing_article_replan_pins_identity_without_preselecting_axes(self):
        from planning_runtime import replan_published_topic, PlanningError
        fixed={'slug':'comparison-article','category':'dailygoods','product_theme':'フライパン'}
        planned={**TOPIC,**fixed,'query':'フライパン','intent_key':'日常の調理',
                  'reader_persona':None,'signals':{}}
        with patch('planning_runtime.route',return_value=({'candidates':[planned]}, {'source':'test'})) as mock:
            row,meta=replan_published_topic(**{'slug':fixed['slug'],'category':fixed['category'],
                                               'product_theme_name':fixed['product_theme'],'candidate_first':True})
            self.assertTrue(row['candidate_first'])
            self.assertEqual([x['id'] for x in row['comparison_axes']],['popular'])
            self.assertNotIn('comparison_axes',mock.call_args.args[1]['properties']['candidates']['items']['properties'])
        planned['slug']='unexpected'
        with patch('planning_runtime.route',return_value=({'candidates':[planned]}, {})):
            with self.assertRaises(PlanningError):
                replan_published_topic(slug=fixed['slug'],category=fixed['category'],
                                      product_theme_name=fixed['product_theme'],candidate_first=True)

    def test_selected_six_go_to_independent_review_without_skip(self):
        from growth_role_business import _select_candidate_first_topic
        rows=[product(i) for i in range(1,10)]
        with patch('candidate_first.collect',return_value=(rows,{'complete':True})), \
             patch('planning_runtime.plan_candidate_groups',return_value=(STANDARD,{'source':'test'})) as planner, \
             patch('safety_recall.unsafe_products',return_value=([], {})) as safety, \
             patch('growth_role_business.independent_review',return_value={'receipt':'checked'}) as review, \
             patch('growth_role_business.receipt_issues',return_value=[]):
            topic,six,probes=_select_candidate_first_topic(TOPIC,{},cache_only=True)
        self.assertEqual(len(six),6)
        planner.assert_called_once()
        self.assertEqual(planner.call_args.args[1],rows)
        self.assertEqual(len(safety.call_args.args[0]),6)
        self.assertEqual([p['asin'] for p in review.call_args.args[0]['products']],[p['asin'] for p in six])
        self.assertEqual(topic['_product_acceptance'],{'receipt':'checked'})
        self.assertEqual(probes[0]['grouping_mode'],'standard')

    def test_parse_only_unambiguous_yen_offer(self):
        html='''<div data-component-type="s-search-result" data-asin="B123456789"><h2>Product</h2><img class="s-image" src="https://example.test/p.jpg"/><span class="a-price a-text-price"><span class="a-offscreen">¥2,700</span></span><span class="a-price"><span class="a-offscreen">¥1,500</span></span></div>'''
        self.assertEqual(parse_amazon_search_results(html)[0]['catalog_price_jpy'],1500)
        ambiguous=html.replace('</div>','<span class="a-price"><span class="a-offscreen">¥900</span></span></div>')
        self.assertNotIn('catalog_price_jpy',parse_amazon_search_results(ambiguous)[0])

if __name__=='__main__':unittest.main()
