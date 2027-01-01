import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import sys
import pytest

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "pipeline"), str(Path(__file__).resolve().parent)]
import vm_amazon_session as vm
import product_sources as ps
import discovery_adapters as da
from fresh_review_count import FreshReviewPool
from test_fresh_review_count_20261205 import row, official
from test_candidate_first_20261201 import TOPIC, dedupe
from test_amazon_vm_session_20261230 import A, B, SEARCH, RESTRICTED

def result(data, code=1):
    return SimpleNamespace(returncode=code, stdout=json.dumps(data), stderr="exit status 42")

def manual(url=A):
    return vm.failure_receipt(url, vm.ManualVerificationRequired(vm.MANUAL_MESSAGE))

def medical(url=A, observed=RESTRICTED):
    return vm.failure_receipt(url, vm.MedicalProfessionalRestriction(vm.RESTRICTED_MESSAGE, observed))

@pytest.mark.parametrize("code", [1, 42])
def test_manual_host_receipt_strict(code):
    assert vm.validated_failure_receipt(result(manual(), code), A) == manual()
    assert vm.validated_failure_receipt(result(manual(B), code), A) is None
    assert vm.validated_failure_receipt(result({**manual(), "extra": 1}, code), A) is None

@pytest.mark.parametrize("code", [1, 43])
def test_restriction_receipt_exact_requested_item(code):
    assert vm.validated_failure_receipt(result(medical(), code), A) == medical()
    assert vm.validated_failure_receipt(result(medical(B), code), B) is None
    assert vm.validated_failure_receipt(result(medical(SEARCH), code), SEARCH) is None

@pytest.mark.parametrize("bad", [
    "https://www.amazon.co.jp/black-curtain/medical-black-curtain",
    "https://www.amazon.co.jp/black-curtain/medical-black-curtain?returnUrl=%2Fdp%2FB087654321",
    "https://www.amazon.co.jp/black-curtain/medical-black-curtain?returnUrl=%2Fdp%2FB012345678&returnUrl=%2Fdp%2FB087654321",
    "https://www.amazon.co.jp.evil.example/black-curtain/medical-black-curtain?returnUrl=%2Fdp%2FB012345678",
])
def test_ambiguous_restriction_never_excludes(bad):
    assert not vm.exact_restricted_item(A, bad)
    assert vm.validated_failure_receipt(result(medical(observed=bad)), A) is None

def test_stderr_bare_exit_not_receipt():
    for code in (1, 42, 43):
        r = SimpleNamespace(returncode=code, stdout="", stderr="exit status 43")
        assert vm.validated_failure_receipt(r, A) is None
        with patch("subprocess.run", return_value=r):
            assert ps._fetch_item_via_browser(A) is None
    assert vm.validated_failure_receipt(result(manual(), 0), A) is None
    assert vm.validated_failure_receipt(result(medical(), 42), A) is None

def test_manual_scope_shared_and_restricted_item_exact():
    with patch("subprocess.run", return_value=result(manual())):
        with pytest.raises(ps.SourceTemporarilyUnavailable) as e:
            ps._fetch_item_via_browser(A)
        assert e.value.asin is None
    with patch("subprocess.run", return_value=result(medical())):
        with pytest.raises(ps.ProductAccessRestricted) as e:
            ps._fetch_item_via_browser(A)
        assert e.value.asin == "B012345678"
    with patch("subprocess.run", return_value=result(manual(SEARCH))):
        with pytest.raises(da.AmazonSearchUnavailable, match="manual verification"):
            da._amazon_search_browser(SEARCH, 3)

def test_exact_limit_excludes_only_once_and_retains_validated_candidates():
    rated = [row(i, 100+i) for i in range(1, 6)]
    denied = {**row(9, None, None), "asin": "B012345678", "discovery_score": 10}
    substitute = row(10, None, None)
    snapshots = []
    def save(pool, raw, done, excluded, trace):
        snapshots.append((list(pool), dict(raw), set(excluded), dict(trace)))
    def verify(p):
        if p["asin"] == denied["asin"]:
            raise ps.ProductAccessRestricted(A, RESTRICTED)
        return official(p)
    search = Mock(return_value=[denied, substitute])
    p=FreshReviewPool(TOPIC, search=search, verify=Mock(side_effect=lambda p, **_:p),
                      verify_unrated=Mock(side_effect=verify), dedupe=dedupe,
                      prior=rated, checkpoint=save)
    assert len(p.fill()) == 6
    assert denied["asin"] in p.excluded and denied["asin"] not in p.raw
    assert {x["asin"] for x in rated} <= {x["asin"] for x in p.pool}
    assert any(denied["asin"] in snap[2] for snap in snapshots)
    assert p.trace["restricted_items"][denied["asin"]]["observed_url"] == RESTRICTED

def test_manual_or_ambiguous_error_does_not_mark_candidate_examined():
    candidate = {**row(9, None, None), "asin": "B012345678"}
    p=FreshReviewPool(TOPIC, search=Mock(return_value=[candidate]), verify=Mock(),
                      verify_unrated=Mock(side_effect=ps.SourceTemporarilyUnavailable(vm.MANUAL_MESSAGE)),
                      dedupe=dedupe)
    with pytest.raises(ps.SourceTemporarilyUnavailable):
        p.fill()
    assert candidate["asin"] not in p.excluded and candidate["asin"] not in p.examined

def test_fresh_rated_source_does_not_swallow_manual_verification():
    import growth_role_business as b
    candidate = {**row(9, 200), "asin": "B012345678", "sources": []}
    with patch.object(b,"fetch_amazon_item_source",side_effect=ps.SourceTemporarilyUnavailable(vm.MANUAL_MESSAGE)):
        with pytest.raises(ps.SourceTemporarilyUnavailable):
            b._verified_product(candidate, cache_only=False, strict_source=True)
        assert b._verified_product(candidate, cache_only=False)["provisional"] is True
    with patch.object(b,"fetch_amazon_item_source",side_effect=ps.ProductAccessRestricted(A,RESTRICTED)):
        with pytest.raises(ps.ProductAccessRestricted):
            b._verified_product(candidate, cache_only=False, strict_source=True)
