from affiliate_config import amazon_url
from claim_qa import make_input, review_prompt
from qa import product_card_links_match
from renderer import render_article
from tests.fixtures import valid_evidence, valid_payload


def test_same_number_of_amazon_links_does_not_hide_swapped_product_links():
    evidence, payload = valid_evidence(), valid_payload()
    html = render_article(payload, evidence)
    assert product_card_links_match(html, payload, evidence)
    first, second = (amazon_url(row['asin']) for row in evidence['products'][:2])
    swapped = html.replace(first, 'placeholder.example').replace(second, first).replace('placeholder.example', second)
    assert not product_card_links_match(swapped, payload, evidence)


def test_product_link_check_needs_no_stock_or_button_information():
    evidence, payload = valid_evidence(), valid_payload()
    html = render_article(payload, evidence)
    assert 'add-to-cart-button' not in html
    assert product_card_links_match(html, payload, evidence)


def test_claim_qa_checks_explicit_variant_conflicts_not_availability():
    subject = make_input(valid_payload(), valid_evidence())
    prompt = review_prompt(subject)
    assert 'Read title and details together' in prompt
    assert 'Do not inspect stock, purchase buttons, or alternative SKUs' in prompt
