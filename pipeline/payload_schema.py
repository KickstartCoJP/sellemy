from __future__ import annotations

import re
import unicodedata
from urllib.parse import urlsplit, urlunsplit

from category_metadata import CATEGORIES
from candidate_first import group_sizes, validate_group_evidence

REQUIRED_ARTICLE_FIELDS = ('slug', 'category', 'h1', 'lead', 'summary', 'how_to_choose', 'comparison_groups', 'products', 'conclusion')
REQUIRED_GROUP_FIELDS = ('id', 'title', 'angle', 'product_refs')
REQUIRED_PRODUCT_FIELDS = ('ref', 'h3', 'description')
REQUIRED_EVIDENCE_FIELDS = ('slug', 'category', 'canonical_url', 'eyecatch_image', 'amazon_tag', 'comparison_axes', 'products')
REQUIRED_EVIDENCE_PRODUCT_FIELDS = ('ref', 'product_id', 'asin', 'image_url', 'amazon_title')
PRODUCT_COUNT = 6
ASIN_RE = re.compile(r'^[A-Z0-9]{10}$')


def _normalize_product_title(value: str) -> str:
    value = unicodedata.normalize('NFKC', str(value or '')).lower()
    return re.sub(r'[^0-9a-zぁ-んァ-ヶ一-龥]+', '', value)


def _canonical_product_image(value: str) -> str:
    raw = str(value or '').strip()
    if not raw:
        return ''
    parts = urlsplit(raw)
    path = re.sub(r'\._[^/]+_(?=\.[A-Za-z0-9]+$)', '', parts.path)
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, '', ''))


class PayloadValidationError(Exception):
    """Fail-closed validation error; renderers must never synthesize missing prose."""


def _require_nonempty_str(value, where):
    if not isinstance(value, str) or not value.strip():
        raise PayloadValidationError(f'{where} must be a non-empty string')


def _validate_category(value: str, where: str) -> None:
    if value not in CATEGORIES:
        raise PayloadValidationError(f'{where} must be one of {sorted(CATEGORIES)}')


def validate_payload(payload: dict) -> None:
    if payload.get('status', 'READY') != 'READY' or payload.get('needs_product_reselection', False) is not False:
        raise PayloadValidationError('blocked payload is not an article')
    for field in REQUIRED_ARTICLE_FIELDS:
        if field not in payload:
            raise PayloadValidationError(f'payload missing required field: {field}')
    for field in ('slug', 'category', 'h1', 'lead', 'summary', 'conclusion'):
        _require_nonempty_str(payload[field], f'payload.{field}')
    _validate_category(payload['category'], 'payload.category')

    products = payload['products']
    if not isinstance(products, list) or len(products) != PRODUCT_COUNT:
        raise PayloadValidationError(f'payload.products must contain exactly {PRODUCT_COUNT} entries')
    seen_refs = set()
    for i, product in enumerate(products):
        for field in REQUIRED_PRODUCT_FIELDS:
            if field not in product:
                raise PayloadValidationError(f'payload.products[{i}] missing required field: {field}')
            _require_nonempty_str(product[field], f'payload.products[{i}].{field}')
        if product['ref'] in seen_refs:
            raise PayloadValidationError(f'payload.products has duplicate ref: {product["ref"]}')
        seen_refs.add(product['ref'])

    groups = payload['comparison_groups']
    if not isinstance(groups,list) or any(not isinstance(g,dict) for g in groups):
        raise PayloadValidationError('payload.comparison_groups must contain valid groups')
    try: sizes=group_sizes([g.get('id') for g in groups])
    except ValueError as exc: raise PayloadValidationError(str(exc)) from exc
    group_ids, grouped_refs = set(), []
    for i, group in enumerate(groups):
        for field in REQUIRED_GROUP_FIELDS:
            if field not in group:
                raise PayloadValidationError(f'payload.comparison_groups[{i}] missing field: {field}')
        for field in ('id', 'title', 'angle'):
            _require_nonempty_str(group[field], f'payload.comparison_groups[{i}].{field}')
        if group['id'] in group_ids:
            raise PayloadValidationError(f'duplicate comparison group id: {group["id"]}')
        group_ids.add(group['id'])
        refs = group['product_refs']
        if not isinstance(refs, list) or len(refs) != sizes[i]:
            raise PayloadValidationError(f'payload.comparison_groups[{i}].product_refs must contain exactly {sizes[i]} refs')
        grouped_refs.extend(refs)
    if len(grouped_refs) != len(set(grouped_refs)):
        raise PayloadValidationError('a product ref appears in more than one comparison group')
    if set(grouped_refs) != seen_refs:
        raise PayloadValidationError('comparison groups must partition all six product refs exactly once')


def validate_evidence(evidence: dict) -> None:
    for field in REQUIRED_EVIDENCE_FIELDS:
        if field not in evidence:
            raise PayloadValidationError(f'evidence missing required field: {field}')
    for field in ('slug', 'category', 'canonical_url', 'eyecatch_image', 'amazon_tag'):
        _require_nonempty_str(evidence[field], f'evidence.{field}')
    _validate_category(evidence['category'], 'evidence.category')
    axes = evidence['comparison_axes']
    if not isinstance(axes, list) or not axes:
        raise PayloadValidationError('evidence.comparison_axes must be a non-empty list')
    axis_ids = set()
    for i, axis in enumerate(axes):
        if not isinstance(axis, dict):
            raise PayloadValidationError(f'evidence.comparison_axes[{i}] must be an object')
        for field in ('id', 'label'):
            _require_nonempty_str(axis.get(field), f'evidence.comparison_axes[{i}].{field}')
        if axis['id'] in axis_ids:
            raise PayloadValidationError(f'duplicate comparison axis id: {axis["id"]}')
        axis_ids.add(axis['id'])

    products = evidence['products']
    if not isinstance(products, list) or len(products) != PRODUCT_COUNT:
        raise PayloadValidationError(f'evidence.products must contain exactly {PRODUCT_COUNT} entries')
    seen_asins, seen_refs = set(), set()
    seen_titles, seen_images = {}, {}
    for i, product in enumerate(products):
        for field in REQUIRED_EVIDENCE_PRODUCT_FIELDS:
            if field not in product:
                raise PayloadValidationError(f'evidence.products[{i}] missing required field: {field}')
            _require_nonempty_str(product[field], f'evidence.products[{i}].{field}')
        asin = product['asin'].upper()
        if not ASIN_RE.fullmatch(asin):
            raise PayloadValidationError(f'evidence.products[{i}].asin is invalid')
        if product['product_id'] != f'AMZ-{asin}':
            raise PayloadValidationError(f'evidence.products[{i}].product_id must use ASIN canonical identity')
        if asin in seen_asins:
            raise PayloadValidationError(f'evidence.products has duplicate asin: {asin}')
        seen_asins.add(asin)
        title_key = _normalize_product_title(product.get('amazon_title') or '')
        image_key = _canonical_product_image(product.get('image_url') or '')
        if title_key and title_key in seen_titles:
            raise PayloadValidationError(
                f'evidence.products has content-duplicate title: {asin} duplicates {seen_titles[title_key]}'
            )
        if image_key and image_key in seen_images:
            raise PayloadValidationError(
                f'evidence.products has content-duplicate image: {asin} duplicates {seen_images[image_key]}'
            )
        if title_key:
            seen_titles[title_key] = asin
        if image_key:
            seen_images[image_key] = asin
        if product['ref'] in seen_refs:
            raise PayloadValidationError(f'evidence.products has duplicate ref: {product["ref"]}')
        seen_refs.add(product['ref'])
    selection_groups = (evidence.get('selection') or {}).get('axes') or []
    if selection_groups:
        try: sizes=group_sizes([a['id'] for a in axes])
        except ValueError as exc: raise PayloadValidationError(str(exc)) from exc
        if len(selection_groups)!=len(axes) or (len(sizes)==1 and (evidence['selection'].get('method')!='candidate_first_v1' or evidence['selection'].get('grouping_mode')!='standard')):
            raise PayloadValidationError('selected groups do not match the verified grouping mode')
        expected = []
        for axis, group, size in zip(axes,selection_groups,sizes):
            if group.get('axis_id') != axis['id'] or len(group.get('products') or []) != size:
                raise PayloadValidationError('selection axis identity or size mismatch')
            expected.extend((entry['asin'], axis['id']) for entry in group['products'])
        actual = [(p['asin'], p.get('discovery_axis_id')) for p in products]
        if expected != actual:
            raise PayloadValidationError('selection ASIN or axis mismatch with evidence product refs')
        if evidence['selection'].get('method')=='candidate_first_v1':
            try: validate_group_evidence(axes,evidence['selection'],products)
            except (ValueError,KeyError,TypeError) as exc: raise PayloadValidationError(str(exc)) from exc


def match_refs(payload: dict, evidence: dict) -> None:
    payload_refs = {p['ref'] for p in payload['products']}
    evidence_refs = {p['ref'] for p in evidence['products']}
    if payload_refs != evidence_refs:
        raise PayloadValidationError(f'payload product refs {sorted(payload_refs)} do not match evidence refs {sorted(evidence_refs)}')
    if payload['slug'] != evidence['slug']:
        raise PayloadValidationError(f'payload.slug ({payload["slug"]}) does not match evidence.slug ({evidence["slug"]})')
    if payload['category'] != evidence['category']:
        raise PayloadValidationError('payload.category does not match evidence.category')
    selected_groups = (evidence.get('selection') or {}).get('axes') or []
    if selected_groups:
        if len(selected_groups)!=len(payload['comparison_groups']):
            raise PayloadValidationError('article groups must match selected axes')
        by_asin = {p['asin']: p['ref'] for p in evidence['products']}
        for article_group, selected_group in zip(payload['comparison_groups'], selected_groups):
            expected = [by_asin[p['asin']] for p in selected_group['products']]
            if article_group['id'] != selected_group['axis_id'] or article_group['product_refs'] != expected:
                raise PayloadValidationError('article group axis or product order differs from Planning selection')
