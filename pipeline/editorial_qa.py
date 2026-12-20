"""Evidence-free editorial gate input and fail-closed receipt validation."""
from __future__ import annotations
import hashlib,json,re
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
CONTRACT=(ROOT/'config/editorial-qa.md').read_text()

# Product-description length is editorial guidance, not a QA pass/fail rule.
# Keep its numeric recommendation out of the receipt contract fingerprint.
# The substitution is intentionally narrow: any other policy change must
# invalidate old receipts and demand current independent QA.
SOFT_LENGTH_HINT = (r'(Aim for 2–3 readable sentences \(roughly )'
                    r'\d+–\d+'
                    r'( Japanese characters\) when enough verified detail exists, '
                    r'but one sentence or another length is acceptable\. '
                    r'The guide is NOT an acceptance gate\.)')
def _contract_for_version(contract: str) -> str:
    normalized, count = re.subn(SOFT_LENGTH_HINT, r'\g<1><nonbinding-range>\2', contract)
    if count != 1:
        return contract  # Unrecognized editing changes the signature (fail closed).
    return normalized

VERSION=hashlib.sha256(_contract_for_version(CONTRACT).encode()).hexdigest()
# Historic receipts were signed over the full unnormalized file. These two
# hashes differ ONLY in the nonbinding 60–120 / 90–150 recommendation.
# This compatibility is valid exclusively for the exact current normative QA
# policy; a substantive change must invalidate all historic certificates.
CANON_NONBINDING_BASE='fee3ff738c8b86b7c2973581cc06a2a4df8748ad8a1c54511361ac45aabcfb0d'
COMPATIBLE_HINT_ONLY_VERSIONS={
    'daa37fd2ad3d110626e5d17f524391b09d633970c72a44694fc0fb2fa5e847f7',
    '4a6a4fb38e9f095b9b66736486413561b6f8f2f80ea1224db0c55fa132991d3f',
}
def _compatible_contract(version: object) -> bool:
    return (version == VERSION or
            (VERSION == CANON_NONBINDING_BASE and version in COMPATIBLE_HINT_ONLY_VERSIONS))
# Scope the existing E03 standard-group exception to independently accepted
# selection evidence. The ordinary contract and its receipt hashes stay exact.
POPULAR_CRITERION = 'Preserve the existing six product identities and the one fixed popular/standard group of six selected products; do not split it into three pairs or invent comparison axes'
_NORMAL_CRITERION = 'Preserve the existing six product identities and three two-product grouping layout'
if CONTRACT.count(_NORMAL_CRITERION) != 1:
    raise ValueError('editorial grouping criterion changed; review the scoped contract')
POPULAR_CONTRACT = CONTRACT.replace(_NORMAL_CRITERION, POPULAR_CRITERION)
POPULAR_VERSION = hashlib.sha256(_contract_for_version(POPULAR_CONTRACT).encode()).hexdigest()
FIELDS=('h1','lead','summary','conclusion')
def article_text(payload):
    if not isinstance(payload,dict): raise ValueError('article must be an object')
    if any(not isinstance(payload.get(k),str) or not payload[k].strip() for k in FIELDS):raise ValueError('article prose incomplete')
    groups=payload.get('comparison_groups')
    products=payload.get('products')
    if not isinstance(groups,list) or len(groups) not in (1,3) or not isinstance(products,list) or len(products)!=6:raise ValueError('article groups/products incomplete')
    return {'h1':payload['h1'],'lead':payload['lead'],'summary':payload['summary'],
            'comparison_groups':[{'title':g['title'],'angle':g['angle']} for g in groups],
            'products':[{'ref':p['ref'],'h3':p['h3'],'description':p['description']} for p in products],
            'how_to_choose':payload['how_to_choose'],'conclusion':payload['conclusion']}
def make_input(payload,brief=None,*,evidence=None):
    article = article_text(payload)
    groups = payload['comparison_groups']
    axes = (evidence or {}).get('comparison_axes', [])
    if len(groups) == 1 or [a.get('id') for a in axes] == ['popular']:
        # Do not infer the exception from Writer output. Reuse the existing
        # verified selection and exact group/ref alignment contract.
        from payload_schema import validate_evidence, validate_payload, match_refs
        selection = (evidence or {}).get('selection') or {}
        if ([a.get('id') for a in axes] != ['popular']
                or selection.get('method') != 'candidate_first_v1'
                or selection.get('grouping_mode') != 'standard'
                or len(selection.get('axes') or []) != 1):
            raise ValueError('one popular group requires fixed standard selection evidence')
        validate_evidence(evidence)
        validate_payload(payload)
        match_refs(payload,evidence)
        assignment = {'mode':'standard','groups':[
            {'id':g['id'],'product_refs':g['product_refs']} for g in groups]}
        return {'contract_version':POPULAR_VERSION,'article':article,
                'editorial_brief':brief or {},'fixed_grouping':assignment}
    return {'contract_version':VERSION,'article':article,'editorial_brief':brief or {}}
def fingerprint(value):return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True).encode()).hexdigest()
def validate_verdict(value,subject):
    if not isinstance(value,dict) or value.get('verdict') not in ('PASS','FAIL'):return ['invalid verdict']
    if value.get('article_sha256')!=fingerprint(subject):return ['stale article hash']
    if subject.get('contract_version') == POPULAR_VERSION:
        if value.get('contract_version') != POPULAR_VERSION:return ['stale editorial contract']
    elif not _compatible_contract(value.get('contract_version')):return ['stale editorial contract']
    if not isinstance(value.get('reason'),str) or not value['reason'].strip():return ['missing reason']
    if value['verdict']=='FAIL' and not value.get('quotes'):return ['FAIL requires exact quotes']
    if any(q not in json.dumps(subject['article'],ensure_ascii=False) for q in value.get('quotes',[])):return ['quote not grounded in article']
    return []

def review_prompt(subject):
    """One article per request; never permit cross-article quotation bleed."""
    if not isinstance(subject,dict) or not isinstance(subject.get('article'),dict):
        raise ValueError('invalid editorial subject')
    contract = POPULAR_CONTRACT if subject.get('contract_version') == POPULAR_VERSION else CONTRACT
    grouping = ('\nFIXED PLANNING GROUP (not article copy):\n' +
                json.dumps(subject['fixed_grouping'],ensure_ascii=False) + '\n'
                if subject.get('contract_version') == POPULAR_VERSION else '')
    return (contract + grouping + '\nEvaluate ONLY this one article. Return JSON with verdict, reason, quotes. '
            'Every quote must be a literal substring from this same article; do not paraphrase quotes. '
            'PASS may return an empty quotes array. FAIL must include exact failing excerpts. '
            'Read all six product descriptions, every group angle, lead, summary, any optional general explanation and conclusion. Compare each part against the reader goal and editorial brief; quote actual lines for unsupported generic recommendations, repeated claims or changed article intent. No ranking or universal best product is required.\nARTICLE:\n' +
            json.dumps(subject['article'],ensure_ascii=False))

def make_receipt(verdict,subject):
    """Reject, never sanitize or silently drop, invented citations."""
    if not isinstance(verdict,dict):raise ValueError('invalid reviewer response')
    value={**verdict,'article_sha256':fingerprint(subject),'contract_version':subject['contract_version']}
    problems=validate_verdict(value,subject)
    if problems:raise ValueError('editorial review invalid: '+', '.join(problems))
    return value
