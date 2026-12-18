import copy

from bs4 import BeautifulSoup

from product_image_audit import (VARIANT_FIELDS, missing_exact_offer_refs,
                                 variant_checks_valid)
from product_sources import amazon_primary_offer


def offering(asin, action):
    return BeautifulSoup(
        f'<div id="buybox"><form><input name="ASIN" value="{asin}">{action}</form></div>',
        'html.parser',
    )


def test_offer_requires_primary_action_for_the_exact_asin():
    action = '<input id="add-to-cart-button">'
    assert amazon_primary_offer(offering('ITEM', action), 'ITEM')['status'] == 'PRIMARY_OFFER'
    assert amazon_primary_offer(offering('OTHER', action), 'ITEM')['status'] == 'UNKNOWN'
    assert amazon_primary_offer(offering('ITEM', '<input id="add-to-cart-button" disabled>'), 'ITEM')['status'] == 'UNKNOWN'
    assert amazon_primary_offer(offering('ITEM', '<span id="buybox-see-all-buying-choices"></span>'), 'ITEM')['status'] == 'OTHER_OFFERS_UNVERIFIED'


def test_exact_offer_cannot_be_claimed_from_another_product_source():
    product = {
        'ref': 'p1', 'asin': 'ITEM',
        'sources': [{'verified': True, 'url': 'https://www.amazon.co.jp/dp/ITEM',
                     'source_type': 'marketplace_item', 'excerpt': 'Current listing',
                     'offer_check': {'asin': 'OTHER', 'status': 'PRIMARY_OFFER', 'basis': 'add-to-cart-button'}}],
    }
    assert missing_exact_offer_refs([product]) == ['p1']
    product['sources'][0]['offer_check']['asin'] = 'ITEM'
    assert missing_exact_offer_refs([product]) == []


def test_variant_conflict_can_cite_two_passages_from_one_verified_source():
    product = {
        'amazon_title': 'Example item',
        'sources': [{'verified': True, 'url': 'https://example.test/item',
                     'title': 'Example item in stripes',
                     'excerpt': 'This item is shipped in a plaid design.'}],
    }
    checks = [
        {'field': field, 'status': 'NOT_APPLICABLE', 'reason': 'Not relevant', 'anchors': []}
        for field in VARIANT_FIELDS
    ]
    checks[0].update(status='MATCH', anchors=[{'source_index': 1, 'quote': 'Example item'}])
    checks[3].update(status='CONFLICT', anchors=[
        {'source_index': 1, 'quote': 'stripes'}, {'source_index': 1, 'quote': 'plaid design'},
    ])
    assert variant_checks_valid(checks, product)
    assert not variant_checks_valid(checks[:-1], product)
    fabricated = copy.deepcopy(checks)
    fabricated[3]['anchors'][0]['quote'] = 'paisley'
    assert not variant_checks_valid(fabricated, product)


def test_other_attributed_brand_header_stops_before_one_visual_review():
    from product_image_audit import brand_header_conflicts

    item = {'ref':'p2', 'brand':'SampleMaker', 'amazon_title':'SampleMaker desk fan',
            'sources':[{'verified':True, 'source_type':'marketplace_item',
                        'url':'https://example.test/item', 'brand':'SampleMaker', 'title':'SampleMaker desk fan',
                        'excerpt':'SampleMaker desk fan\nFEATURE【normal heading】\nOTHERMAKER【attributed feature】'}]}
    assert [v['other_header'] for v in brand_header_conflicts([item])] == ['OTHERMAKER']
    item['sources'][0]['excerpt']='SampleMaker desk fan\nFEATURE【normal heading】\nWorks with OTHERMAKER accessories.'
    assert not brand_header_conflicts([item])


def test_strict_gate_requires_six_offer_receipts_before_existing_qa(monkeypatch):
    from unittest.mock import Mock

    import growth_recovery
    import growth_role_business as flow
    import product_image_audit

    monkeypatch.setenv('SELLEMY_REQUIRE_EXACT_PRODUCT_QA','1')
    products = []
    for ref in range(1, 7):
        asin = f'ITEM{ref:06d}'
        products.append({
            'ref':f'p{ref}', 'asin':asin,
            'sources':[{'verified':True, 'source_type':'marketplace_item',
                        'url':f'https://example.test/{asin}', 'excerpt':'Fixture listing',
                        'offer_check':{'asin':asin, 'status':'PRIMARY_OFFER', 'basis':'buy-now-button'}}],
        })
    products[-1]['sources'][0]['offer_check']['status']='OTHER_OFFERS_UNVERIFIED'
    affect = Mock()
    run_qa = Mock()
    monkeypatch.setattr(flow,'read_artifact',lambda *unused:{'products':products})
    monkeypatch.setattr(flow,'product_image_audit_required',lambda *unused:True)
    monkeypatch.setattr(flow,'saved_product_image_audit',lambda *unused:None)
    monkeypatch.setattr(flow,'product_issues',lambda *unused:[])
    monkeypatch.setattr(growth_recovery,'request_product_verification',affect)
    monkeypatch.setattr(product_image_audit,'audit_remote_product_images',run_qa)
    import pytest
    with pytest.raises(flow.GrowthRuntimeError, match='Exact SKU offer'):
        flow.ensure_product_images.__wrapped__('fixture')
    assert affect.call_args.args[2] == ['p6']
    run_qa.assert_not_called()
