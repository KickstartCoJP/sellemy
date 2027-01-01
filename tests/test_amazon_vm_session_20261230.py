"""Regression for a retained ordinary Chrome session and manual-only challenge handling."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import json
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

import pytest
import vm_amazon_session as vm
import vm_amazon_item as item
import vm_amazon_search as search
import product_sources as ps
import discovery_adapters as da

A = "https://www.amazon.co.jp/dp/B012345678"
B = "https://www.amazon.co.jp/dp/B087654321"
SEARCH = "https://www.amazon.co.jp/s?k=fixture"
RESTRICTED = "https://www.amazon.co.jp/black-curtain/medical-black-curtain?returnUrl=%2Fdp%2FB012345678"


class Page:
    def __init__(self):
        self.url = "about:blank"
        self.challenge = False
        self.redirect = None
        self.calls = []
        self.challenge_on_goto = False

    def title(self):
        return "Robot Check" if self.challenge else "Amazon.co.jp"

    def locator(self, selector):
        if "#nav-logo-sprites" in selector:
            return SimpleNamespace(count=lambda: int(not self.challenge and self.url.startswith("https://www.amazon.co.jp/")))
        return SimpleNamespace(count=lambda: int(self.challenge))

    def goto(self, url, **kwargs):
        self.calls.append(url)
        self.url = self.redirect or url
        self.challenge = self.challenge_on_goto
        return SimpleNamespace(status=200)


def test_challenge_is_left_visible_and_next_job_never_navigates(tmp_path):
    p = Page()
    p.challenge_on_goto = True
    with pytest.raises(vm.ManualVerificationRequired):
        vm.navigate(p, tmp_path, A)
    assert json.loads((tmp_path / "manual-required.json").read_text()) == {"requested_url": A}
    with pytest.raises(vm.ManualVerificationRequired):
        vm.navigate(p, tmp_path, B)
    with pytest.raises(vm.ManualVerificationRequired):
        vm.navigate(p, tmp_path, SEARCH, manual_open=True)
    assert p.calls == [A]
    # Only an actual operator-side navigation away from the challenge resumes.
    p.challenge = False
    p.challenge_on_goto = False
    p.url = "https://www.amazon.co.jp/"
    assert vm.navigate(p, tmp_path, B).status == 200
    assert p.calls == [A, B]
    assert not (tmp_path / "manual-required.json").exists()


def test_pending_challenge_survives_browser_crash_and_requires_explicit_manual_open(tmp_path):
    vm._mark_pending(tmp_path, A)
    p = Page()
    with pytest.raises(vm.ManualVerificationRequired):
        vm.navigate(p, tmp_path, B)
    assert not p.calls
    p.challenge_on_goto = True
    with pytest.raises(vm.ManualVerificationRequired):
        vm.navigate(p, tmp_path, A, manual_open=True)
    assert p.calls == [A]


def test_professional_restriction_never_clicked_or_reported_as_success(tmp_path):
    p = Page()
    p.redirect = RESTRICTED
    with pytest.raises(vm.MedicalProfessionalRestriction):
        vm.navigate(p, tmp_path, A)
    assert p.calls == [A]
    assert not (tmp_path / "manual-required.json").exists()
    p.redirect = None
    assert vm.navigate(p, tmp_path, B).status == 200
    assert p.calls == [A, B]


def test_non_amazon_or_arbitrary_page_rejected(tmp_path):
    p = Page()
    for url in ("https://amazon.co.jp.evil.test/dp/B012345678",
                "https://www.amazon.co.jp/ap/signin", "http://www.amazon.co.jp/s?k=fixture",
                "https://affiliate.amazon.co.jp/home", "file:///tmp/test"):
        with pytest.raises(ValueError):
            vm.navigate(p, tmp_path, url)
    assert p.calls == []


def test_browser_endpoint_must_match_own_devtools_marker(tmp_path):
    profile = vm._prepare(tmp_path)
    (profile / "DevToolsActivePort").write_text("43210\n/devtools/browser/1234-abc\n")
    response = Mock()
    response.__enter__ = Mock(return_value=response)
    response.__exit__ = Mock(return_value=None)
    with patch.object(vm, "build_opener") as opener, patch.object(vm.json, "load") as load:
        opener.return_value.open.return_value = response
        load.return_value = {"webSocketDebuggerUrl": "ws://127.0.0.1:43210/devtools/browser/other"}
        assert vm._cdp_endpoint(profile) is None
        load.return_value = {"webSocketDebuggerUrl": "ws://192.168.1.1:43210/devtools/browser/1234-abc"}
        assert vm._cdp_endpoint(profile) is None
        load.return_value = {"webSocketDebuggerUrl": "ws://127.0.0.1:43210/devtools/browser/1234-abc"}
        assert vm._cdp_endpoint(profile) == "http://127.0.0.1:43210"


def test_reuses_exact_live_browser_and_never_starts_second(tmp_path):
    with patch.object(vm, "_cdp_endpoint", return_value="http://127.0.0.1:43210"), \
         patch.object(vm, "_start_chrome") as launch:
        assert vm.ensure_browser(tmp_path) == "http://127.0.0.1:43210"
        assert vm.ensure_browser(tmp_path) == "http://127.0.0.1:43210"
    launch.assert_not_called()


def test_browser_start_is_guest_local_and_owned_profile(tmp_path):
    profile = vm._prepare(tmp_path)
    with patch.object(vm.subprocess, "Popen") as launch:
        vm._start_chrome(tmp_path, profile)
    argv = launch.call_args.args[0]
    assert "--remote-debugging-address=127.0.0.1" in argv
    assert "--remote-debugging-port=0" in argv
    assert "--user-data-dir=" + str(profile) in argv
    assert launch.call_args.kwargs["start_new_session"] is True
    assert "bi-auth" not in " ".join(argv)
    assert "disable-blink-features" not in " ".join(argv)


def test_item_and_search_share_read_page_and_manual_wait(monkeypatch):
    for module, args in ((item, ["vm_amazon_item", A]), (search, ["vm_amazon_search", SEARCH, "3"])):
        monkeypatch.setattr(sys, "argv", args)
        with patch.object(module, "read_page", side_effect=vm.ManualVerificationRequired(vm.MANUAL_MESSAGE)):
            assert module.main() == vm.MANUAL_EXIT


def test_item_manual_verification_wait_is_shared_provider_outage():
    with patch.object(ps.requests, "get", return_value=Mock(status_code=200,url=A,text="validateCaptcha")), \
         patch("subprocess.run", return_value=Mock(returncode=1, stdout=json.dumps(vm.failure_receipt(A, vm.ManualVerificationRequired(vm.MANUAL_MESSAGE))), stderr="exit status 42")):
        with pytest.raises(ps.SourceTemporarilyUnavailable) as raised:
            ps.fetch_amazon_item_source("B012345678", "Fixture", review_status=True)
    assert raised.value.asin is None
    assert "manual verification required" in str(raised.value)


def test_professional_restriction_is_not_a_count_or_provider_wide_failure():
    with patch.object(ps.requests, "get", return_value=Mock(status_code=200,url=A,text="validateCaptcha")), \
         patch("subprocess.run", return_value=Mock(returncode=1, stdout=json.dumps(vm.failure_receipt(A, vm.MedicalProfessionalRestriction(vm.RESTRICTED_MESSAGE, RESTRICTED))), stderr="exit status 43")):
        with pytest.raises(ps.SourceTemporarilyUnavailable) as raised:
            ps.fetch_amazon_item_source("B012345678", "Fixture", review_status=True)
    assert raised.value.asin == "B012345678"
    assert "medical professionals" in str(raised.value)


def test_search_manual_required_is_not_zero_results():
    with patch("subprocess.run", return_value=Mock(returncode=1, stdout=json.dumps(vm.failure_receipt(SEARCH, vm.ManualVerificationRequired(vm.MANUAL_MESSAGE))), stderr="exit status 42")):
        with pytest.raises(da.AmazonSearchUnavailable, match="manual verification required"):
            da._amazon_search_browser(SEARCH, 3)


def test_production_vm_caller_does_not_create_ephemeral_display():
    with patch("subprocess.run", return_value=Mock(returncode=2, stdout="", stderr="")) as run:
        assert ps._fetch_item_via_browser(A) is None
    argv = run.call_args.args[0]
    assert argv[:3] == ["/opt/homebrew/bin/colima", "ssh", "--"]
    assert "xvfb-run" not in argv

def test_direct_medical_restriction_is_item_specific_without_browser_navigation():
    with patch.object(ps.requests, "get", return_value=Mock(status_code=200,url=RESTRICTED,text="medical professional")), \
         patch.object(ps, "_fetch_item_via_browser") as browser:
        with pytest.raises(ps.SourceTemporarilyUnavailable) as raised:
            ps.fetch_amazon_item_source("B012345678", "Fixture", review_status=True)
    assert raised.value.asin == "B012345678"
    assert "medical professionals" in str(raised.value)
    browser.assert_not_called()

def test_direct_captcha_redirect_uses_existing_manual_browser_boundary():
    redirect = "https://www.amazon.co.jp/errors/validateCaptcha"
    with patch.object(ps.requests, "get", return_value=Mock(status_code=200,url=redirect,text="challenge")), \
         patch.object(ps, "_fetch_item_via_browser", side_effect=ps.SourceTemporarilyUnavailable(vm.MANUAL_MESSAGE)) as browser:
        with pytest.raises(ps.SourceTemporarilyUnavailable) as raised:
            ps.fetch_amazon_item_source("B012345678", "Fixture", review_status=True)
    assert raised.value.asin is None
    browser.assert_called_once_with(A)

@pytest.mark.parametrize("html,expected", [
    ('<span id="acrCustomerReviewText" aria-label="7,370 Your Review">(7,370)</span>', 7370),
    ('<span id="acrCustomerReviewText" aria-label="9 Your Review">(7,370)</span>', None),
    ('<span id="acrCustomerReviewText">(7,370)</span>', None),
    ('<span id="sellerRating" aria-label="7,370 Your Review">(7,370)</span>', None),
    ('<span id="acrCustomerReviewText" aria-label="0 Your Review">(0)</span>', None),
])
def test_exact_live_item_compact_rating_count_never_infers_seller_or_zero(html, expected):
    title = "Fixture example exact product ABC123"
    body = f'<div id="productTitle">{title}</div><div id="feature-bullets">B012345678 exact item</div>' + html
    with patch.object(ps.requests, "get", return_value=Mock(status_code=200,url=A,text=body)):
        source = ps.fetch_amazon_item_source("B012345678", title, review_status=True)
    assert source["verified"] is True
    assert source.get("observed_review_count") == expected
