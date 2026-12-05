import sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'pipeline'))
import semantic_review
from comparison_acceptance import receipt_issues, review_issues
from quality_fixtures import accepted_fixture, review


def test_product_qa_uses_existing_refs_not_generated_identity_names():
    _, evidence, _ = accepted_fixture()
    verdict = review(evidence, article=False)
    verdict['products'] = [{k:v for k,v in row.items() if k not in ('identity_key','identity_quote')} for row in verdict['products']]
    with patch.object(semantic_review,'generate',return_value=(verdict,{})) as gen:
        result=semantic_review.independent_review(evidence)
    assert result['review']['status']=='ACCEPTED'
    assert receipt_issues(result,evidence)==[]
    gen.assert_called_once()
    properties=gen.call_args.args[1]['properties']['products']['items']['properties']
    assert 'identity_key' not in properties and 'identity_quote' not in properties
    assert 'Use the supplied product ref' in gen.call_args.args[2]


def test_wrong_ref_and_unrelated_product_still_fail_without_generated_label():
    _, evidence, _=accepted_fixture()
    verdict=review(evidence,article=False)
    verdict['products'][0]['ref']='p99'
    assert 'review refs do not partition evidence' in review_issues(verdict,evidence)
    verdict=review(evidence,article=False)
    verdict['products'][0]['topic_fit']=False
    assert 'p1: product does not fit the topic' in review_issues(verdict,evidence)


def test_same_real_product_still_rejected_without_generated_label():
    _, evidence, _=accepted_fixture()
    evidence['products'][1]['amazon_title']=evidence['products'][0]['amazon_title']
    verdict=review(evidence,article=False)
    assert review_issues(verdict,evidence)
