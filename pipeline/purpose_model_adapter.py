from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from unit_ai_router import UnitAIRouter

ROOT = Path(__file__).resolve().parents[1]
ROUTER = UnitAIRouter(root=ROOT, config_path=ROOT / 'config' / 'purpose_ai_routing.json')


CANDIDATE_RANKING_SCHEMA = {
    'type': 'object',
    'properties': {
        'articles': {
            'type': 'array',
            'items': {
                'type': 'object',
                'properties': {
                    'slug': {'type': 'string'},
                    'candidates': {
                        'type': 'array',
                        'items': {
                            'type': 'object',
                            'properties': {
                                'feature_id': {'type': 'string'},
                                'score': {'type': 'number'},
                                'proposed_relation_type': {'type': 'string'},
                                'rationale': {'type': 'string'},
                            },
                        },
                    },
                },
            },
        },
    },
}


def candidate_ranking(articles: list[dict[str, Any]], feature_catalog: list[dict[str, Any]]) -> tuple[dict, dict]:
    prompt = (
        'Sellemy Purpose Hubの候補ランキングを行ってください。各記事について、商品カテゴリの語彙一致ではなく、'
        'ユーザーの目的・悩み・利用シーン・検索意図が各Purpose Hubにどれだけ直接寄与するかで評価してください。'
        '候補は最大3件。関連が弱いPurposeを件数合わせで出さず、該当なしなら空配列にしてください。'
        'scoreは0〜1で、0.50未満の候補は出力しないでください。各候補にはcore/supportingの仮relation_typeも付けてください。'
        '既存Purpose一覧のfeature_id以外を生成しないでください。\n'
        'FEATURE_CATALOG:\n' + json.dumps(feature_catalog, ensure_ascii=False, sort_keys=True) +
        '\nARTICLES:\n' + json.dumps(articles, ensure_ascii=False, sort_keys=True)
    )
    usage_key = ','.join(str(a.get('slug') or '') for a in articles[:3])
    return ROUTER.execute('candidate_ranking', schema=CANDIDATE_RANKING_SCHEMA, prompt=prompt, usage_key=usage_key)

SEMANTIC_SCHEMA = {
    'type': 'object',
    'properties': {
        'decisions': {
            'type': 'array',
            'items': {
                'type': 'object',
                'properties': {
                    'feature_id': {'type': 'string'},
                    'relation_type': {'type': 'string'},
                    'confidence': {'type': 'number'},
                    'rationale': {'type': 'string'},
                },
            },
        },
        'search_intent_note': {'type': 'string'},
        'overlap_risk': {'type': 'string'},
    },
}

QA_SCHEMA = {
    'type': 'object',
    'properties': {
        'pass': {'type': 'boolean'},
        'feedback': {'type': 'string'},
        'search_intent_pass': {'type': 'boolean'},
        'relation_quality_pass': {'type': 'boolean'},
        'overlap_cannibalization_pass': {'type': 'boolean'},
        'seo_gate_pass': {'type': 'boolean'},
    },
}


def semantic_review(item: dict[str, Any]) -> tuple[dict, dict]:
    prompt = (
        'Purpose Relation Discoveryのsemantic_review候補を判定してください。候補以外へ探索を広げず、'
        '各candidateをcore/supporting/not_relatedのいずれかに判定してください。\nINPUT:\n' +
        json.dumps(item, ensure_ascii=False, sort_keys=True)
    )
    return ROUTER.execute('semantic_review', schema=SEMANTIC_SCHEMA, prompt=prompt, usage_key=str(item.get('slug') or ''), quality_failures=int(item.get('quality_failures', 0)))


def independent_qa(payload: dict[str, Any]) -> tuple[dict, dict]:
    prompt = (
        'Purpose Relation/SEOの独立QAを実施してください。生成判断を追認せず、Evidenceと現行Gateから判定してください。\nINPUT:\n' +
        json.dumps(payload, ensure_ascii=False, sort_keys=True)
    )
    return ROUTER.execute('independent_qa', schema=QA_SCHEMA, prompt=prompt, usage_key=str(payload.get('feature_id') or ''), quality_failures=int(payload.get('quality_failures', 0)))

RELATION_BATCH_SCHEMA={
    'type':'object','properties':{
        'decisions':{'type':'array','items':{'type':'object','properties':{
            'slug':{'type':'string'},'relation_type':{'type':'string'},
            'confidence':{'type':'number'},'rationale':{'type':'string'},
            'search_intent':{'type':'string'},
        }}},
    }
}
EDITORIAL_SCHEMA={
    'type':'object','properties':{
        'title':{'type':'string'},'slug':{'type':'string'},
        'purpose_statement':{'type':'string'},'scope_include':{'type':'string'},
        'scope_exclude':{'type':'string'},'intro':{'type':'string'},
        'seo_title':{'type':'string'},'meta_description':{'type':'string'},
        'ui_sections':{'type':'array','items':{'type':'object','properties':{
            'heading':{'type':'string'},'article_ids':{'type':'array','items':{'type':'string'}},
        }}},
    }
}

def review_feature_relation_batch(feature_id:str, title:str, articles:list[dict], feature_catalog:list[dict])->tuple[dict,dict]:
    prompt=('Sellemy Purpose 特集の既存公開記事との関連を、一括で慎重に独立判断してください。'
        '商品語彙一致ではなく、特集の目的と記事の具体的な用途・検索意図で選んでください。'
        '全記事のslugを1回だけ返し、relation_typeは core/supporting/not_related の3つのみ。'
        '記事の内容を捏造しない。採用数を満たすため弱い関連を通さない。'
        '根拠は個別の記事に即して記述し、search_intentには既存記事の想定検索目的を書いてください。'
        '\nFEATURE_ID: '+feature_id+'\nFEATURE_TITLE: '+title+
        '\nOTHER_FEATURES:\n'+json.dumps(feature_catalog,ensure_ascii=False)+
        '\nARTICLES:\n'+json.dumps(articles,ensure_ascii=False))
    return ROUTER.execute('feature_relation_batch',schema=RELATION_BATCH_SCHEMA,prompt=prompt,usage_key=feature_id)

def generate_feature_editorial(feature_id:str, title:str, articles:list[dict], existing_features:list[dict])->tuple[dict,dict]:
    prompt=('Sellemy目的別特集の完成稿構成を作る。特集IDと既定のテーマ名を優先し、既存特集と異なる検索意図にする。'
        '入力の公開記事のみ掲載し、指定外のslugを生成しない。'
        'ui_sections は読者の用途・行動別に2〜4セクション、それぞれheadingとarticle_idsを持つ。'
        '全採用記事slugを一度だけ、漏れなくセクションに割り当てる。'
        '過剰なSEOキーワードや一般論を避け、ユーザーの具体的便益を説明する自然な日本語。'
        'slugは既存特集と異なる短い英語kebab-case。確実な根拠のない主張は禁止。'
        '\nFEATURE_ID: '+feature_id+'\nEXISTING_TITLE: '+title+
        '\nOTHER_FEATURES:'+json.dumps(existing_features,ensure_ascii=False)+
        '\nACCEPTED_ARTICLES:'+json.dumps(articles,ensure_ascii=False))
    return ROUTER.execute('feature_editorial',schema=EDITORIAL_SCHEMA,prompt=prompt,usage_key=feature_id)


RELATION_REFINEMENT_SCHEMA={
    'type':'object','properties':{
        'keep_slugs':{'type':'array','items':{'type':'string'}},
        'exclude_reasons':{'type':'array','items':{'type':'object','properties':{
            'slug':{'type':'string'},'reason':{'type':'string'},
        }}},
        'overlap_comparisons':{'type':'array','items':{'type':'object','properties':{
            'slug_a':{'type':'string'},'slug_b':{'type':'string'},
            'intent_difference':{'type':'string'},'cannibalization_risk':{'type':'string'},
        }}},
    }
}

def refine_feature_relations(feature_id:str, title:str, articles:list[dict], qa_feedback:str)->tuple[dict,dict]:
    prompt=('Sellemy特集の独立QAによる不合格指摘に基づき、採用記事を厳しく絞り込んでください。'
        '記事タイトルと要約が矛盾するもの、商品種が合わないもの、重複検索意図のものは除外してください。'
        'keep_slugsは採用継続記事のみ、入力の記事slugから選びます。数合わせは禁止。'
        'exclude_reasonsは除外するslugと根拠をすべて列挙。'
        'overlap_comparisonsには近接する候補記事同士の比較、検索意図の具体的違いと競合リスクを記載。'
        '検索意図の違いを説明できない類似記事を両方採用してはいけません。'
        '\nFEATURE_ID:'+feature_id+'\nTITLE:'+title+'\nQA_FEEDBACK:'+qa_feedback+
        '\nCANDIDATES:'+json.dumps(articles,ensure_ascii=False))
    return ROUTER.execute('feature_relation_refinement',schema=RELATION_REFINEMENT_SCHEMA,
                          prompt=prompt,usage_key=feature_id,quality_failures=1)
