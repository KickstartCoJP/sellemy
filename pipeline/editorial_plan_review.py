"""Independent per-criterion editorial acceptance, bound to plan and payload."""
import json
from comparison_acceptance import digest

def specific_requirements(plan):
    """Only CEO or topic-specific directions warrant a separate plan review.

    Generic E01-E08 quality rules belong to Editorial/Claim QA instead.
    """
    return [item for item in plan['requirements']
            if item.get('source') in {'CEO', 'topic'} or str(item.get('id', '')).startswith('C')]


class EditorialPlanError(ValueError):
    def __init__(self, message, *, receipt=None, quality_failure=False):
        super().__init__(message)
        self.receipt = receipt if isinstance(receipt, dict) else {}
        self.quality_failure=quality_failure

def _contract_errors(plan,payload,receipt):
    if not isinstance(receipt,dict):
        return ['receipt is not an object']
    if receipt.get('schema')!='sellemy-editorial-plan-review/v1':
        return ['schema mismatch']
    if receipt.get('plan_hash')!=digest(plan) or receipt.get('payload_hash')!=digest(payload):
        return ['stale plan or article']
    items=receipt.get('items')
    required=[x['id'] for x in specific_requirements(plan)]
    if not isinstance(items,list) or not all(isinstance(row,dict) for row in items):
        return ['missing or malformed criteria']
    if [row.get('id') for row in items]!=required:
        return ['criterion IDs do not match plan']
    article=json.dumps(payload,ensure_ascii=False)
    errors=[]
    for row in items:
        verdict=row.get('verdict')
        if verdict not in {'PASS','FAIL'}:
            errors.append(str(row.get('id'))+': invalid or indeterminate verdict')
        if not isinstance(row.get('reason'),str) or not row['reason'].strip():
            errors.append(str(row.get('id'))+': missing rationale')
        quote=row.get('article_quote')
        # An omitted requirement has no matching quote. Explicit FAIL with an
        # empty quote is allowed by the existing reviewer prompt.
        if not isinstance(quote,str) or (not (verdict=='FAIL' and not quote.strip())
                and (len(quote.strip())<3 or quote not in article)):
            errors.append(str(row.get('id'))+': missing or fabricated article quote')
    return errors


def validate_receipt(plan,payload,receipt):
    errors=_contract_errors(plan,payload,receipt)
    if errors:
        return errors
    return [str(row['id'])+': not passed: '+row['reason'][:450]
            for row in receipt['items'] if row['verdict']=='FAIL']


def independent_plan_review(plan, payload, judge=None, *, evidence=None):
    if judge is None:
        from independent_quality_gate import _judge
        judge = _judge
    specific = specific_requirements(plan)
    if not specific:
        # No extra AI call for generic editorial and evidence requirements:
        # those are already evaluated by the separate Editorial and Claim QA.
        return {'schema':'sellemy-editorial-plan-review/v1',
                'plan_hash':digest(plan),'payload_hash':digest(payload),'items':[]}
    instruction = (
        'Review ONLY the CEO or topic-specific directions in INPUT.requirements. '
        'Do not rejudge generic prose style, overall article quality, product facts, or conclusions. '
        'Return one JSON object with schema sellemy-editorial-plan-review/v1, '
        'plan_hash and payload_hash copied from INPUT, and items in the exact order '
        'of requirements. Each item needs id, verdict PASS/FAIL/UNKNOWN, '
        'article_quote copied verbatim from the article and a precise reason. '
        'Never mark PASS when the requirement is only partly fulfilled. '
        'Quote a literal article excerpt for each criterion, including failures; '
        'if no matching excerpt exists, return empty quote and FAIL. '
        'Do not claim evidence is absent when it is supplied. '
        'Do not create or rewrite article content.\nINPUT:\n'
    )
    data = {'requirements':specific,'article':payload,'evidence': {k: v for k,v in (evidence or {}).items() if k != 'product_acceptance'},'plan_hash':digest(plan),
            'payload_hash':digest(payload)}
    receipt = judge(instruction + json.dumps(data,ensure_ascii=False))
    errors = validate_receipt(plan,payload,receipt)
    if errors:
        explicit=not _contract_errors(plan,payload,receipt) and any(
            row['verdict']=='FAIL' for row in receipt['items'])
        raise EditorialPlanError('; '.join(errors),receipt=receipt,quality_failure=explicit)
    return receipt
