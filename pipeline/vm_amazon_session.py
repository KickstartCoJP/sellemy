"""One dedicated visible VM Chrome session, shared only by Sellemy product reads.

Normal browsing is retained across reads. A provider challenge remains on
screen for explicit manual intervention; automated callers never submit it,
refresh it, rotate identities, or reuse another BU's signed-in browser.
"""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import time
from urllib.parse import urlsplit, parse_qs
from urllib.request import build_opener, ProxyHandler

ROOT = Path.home() / ".ai-management-os" / "sellemy-product-browser"
CHROME = "/usr/bin/google-chrome"
MANUAL_EXIT = 42
RESTRICTED_EXIT = 43
MANUAL_MESSAGE = "Amazon VM Chrome manual verification required"
RESTRICTED_MESSAGE = "Amazon item access restricted to medical professionals"


class ManualVerificationRequired(RuntimeError):
    pass


class MedicalProfessionalRestriction(RuntimeError):
    def __init__(self, message, observed_url=None):
        super().__init__(message)
        self.observed_url = observed_url


def exact_restricted_item(request_url, observed_url):
    """Only a verified redirect explicitly bound to the requested ASIN."""
    if not allowed_url(request_url) or not isinstance(observed_url, str):
        return False
    requested = urlsplit(request_url)
    if not re.fullmatch(r"/(?:dp|gp/product)/[A-Z0-9]{10}/?", requested.path):
        return False
    if not is_medical_url(observed_url):
        return False
    try:
        values = parse_qs(urlsplit(observed_url).query, strict_parsing=True)
    except ValueError:
        return False
    return values.get("returnUrl") == [requested.path.rstrip("/")]


def failure_receipt(request_url, error):
    kind = "manual_verification" if isinstance(error, ManualVerificationRequired) else "medical_restriction"
    data = {"schema": "amazon-vm-failure/v1", "requested_url": request_url, "kind": kind}
    if kind == "medical_restriction":
        data["observed_url"] = error.observed_url
    return data


def validated_failure_receipt(result, request_url):
    """Colima may collapse a guest exit to 1. Never trust stderr or exit alone."""
    if not allowed_url(request_url) or result.returncode not in (1, MANUAL_EXIT, RESTRICTED_EXIT):
        return None
    try:
        data = json.loads(result.stdout)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("schema") != "amazon-vm-failure/v1" or data.get("requested_url") != request_url:
        return None
    keys = {"schema", "requested_url", "kind"}
    if (data.get("kind") == "manual_verification" and set(data) == keys
            and result.returncode in (1, MANUAL_EXIT)):
        return data
    if (data.get("kind") == "medical_restriction" and set(data) == keys | {"observed_url"}
            and result.returncode in (1, RESTRICTED_EXIT)
            and exact_restricted_item(request_url, data.get("observed_url"))):
        return data
    return None


def allowed_url(url):
    u = urlsplit(url)
    return (u.scheme == "https" and u.netloc == "www.amazon.co.jp" and
            (u.path == "/s" or re.fullmatch(r"/(?:dp|gp/product)/[A-Z0-9]{10}/?", u.path)))


def _prepare(root):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    root.chmod(0o700)
    profile = root / "chrome-profile"
    profile.mkdir(mode=0o700, exist_ok=True)
    return profile


@contextmanager
def session_lock(root, timeout=15):
    """One owner of the dedicated tab at any time, including search vs item."""
    _prepare(root)
    with (root / "session.lock").open("a") as handle:
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise RuntimeError("Amazon VM Chrome session busy")
                time.sleep(.2)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _cdp_endpoint(profile):
    """Bind only the DevTools endpoint of this exact private Chrome profile."""
    try:
        port, path = (profile / "DevToolsActivePort").read_text().splitlines()[:2]
        if not re.fullmatch(r"[0-9]{1,5}", port) or not (0 < int(port) < 65536):
            return None
        if not re.fullmatch(r"/devtools/browser/[0-9a-f-]+", path):
            return None
        endpoint = "http://127.0.0.1:" + port
        with build_opener(ProxyHandler({})).open(endpoint + "/json/version", timeout=1) as reply:
            details = json.load(reply)
        ws = urlsplit(details.get("webSocketDebuggerUrl", ""))
        if (ws.scheme != "ws" or ws.hostname not in {"127.0.0.1", "localhost"}
                or ws.port != int(port) or ws.path != path):
            return None
        return endpoint
    except (OSError, ValueError, IndexError, TypeError, KeyError):
        return None


def _start_chrome(root, profile):
    # Keep this isolated display and ordinary browser alive after the caller
    # exits. Xvfb and CDP are guest-local only. Do not touch BI/auth profiles.
    launch = [
        "xvfb-run", "-a", "-f", str(root / "Xauthority"),
        "sh", "-c", 'printf "%s\\n" "$DISPLAY" > "$1"; shift; exec "$@"',
        "sellemy-product-browser", str(root / "display"),
        CHROME, "--no-first-run", "--no-default-browser-check",
        "--user-data-dir=" + str(profile),
        "--remote-debugging-address=127.0.0.1", "--remote-debugging-port=0",
        "--new-window", "about:blank",
    ]
    return subprocess.Popen(launch, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            start_new_session=True)


def ensure_browser(root):
    profile = _prepare(root)
    endpoint = _cdp_endpoint(profile)
    if endpoint:
        return endpoint
    process = _start_chrome(root, profile)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        endpoint = _cdp_endpoint(profile)
        if endpoint:
            return endpoint
        if process.poll() is not None:
            break
        time.sleep(.25)
    raise RuntimeError("Amazon VM Chrome dedicated session unavailable")


def is_challenge(page):
    path = urlsplit(page.url).path.lower()
    return ("validatecaptcha" in path or "/ap/cvf" in path or
            bool(re.search(r"robot check|captcha|ロボット確認", page.title(), re.I)) or
            page.locator('form[action*="validateCaptcha" i], '
                         'input[name="captchacharacters" i], '
                         'form[action*="bm-verify" i], input[name="bm-verify" i]').count() > 0)


def is_medical_url(url):
    u = urlsplit(url)
    return (u.scheme == "https" and u.netloc == "www.amazon.co.jp" and
            u.path == "/black-curtain/medical-black-curtain")


def is_medical_restriction(page):
    return is_medical_url(page.url)


def _ordinary_landing(page):
    u = urlsplit(page.url)
    return (u.scheme == "https" and u.netloc == "www.amazon.co.jp" and
            (u.path in ("", "/") or bool(allowed_url(page.url))) and not is_challenge(page)
            and page.locator("#nav-logo-sprites, #productTitle, [data-component-type=s-search-result]").count() > 0)


def _mark_pending(root, url):
    if allowed_url(url):
        # Only the requested public URL, never CAPTCHA tokens or cookies.
        (root / "manual-required.json").write_text(json.dumps({"requested_url": url}))


def navigate(page, root, url, *, manual_open=False):
    """Never navigate past an outstanding challenge automatically."""
    if not allowed_url(url):
        raise ValueError("Not a permitted Amazon item/search URL")
    pending = root / "manual-required.json"
    if is_challenge(page):
        if not pending.exists():
            _mark_pending(root, url)
        raise ManualVerificationRequired(MANUAL_MESSAGE)
    if pending.exists():
        if _ordinary_landing(page):
            # Operator has left the challenge by normal UI operation.
            pending.unlink()
        elif not manual_open:
            # Browser was closed/crashed or moved away. Do not keep probing.
            raise ManualVerificationRequired(MANUAL_MESSAGE)
    response = page.goto(url, wait_until="domcontentloaded", timeout=25000)
    if is_challenge(page):
        _mark_pending(root, url)
        raise ManualVerificationRequired(MANUAL_MESSAGE)
    if is_medical_restriction(page):
        raise MedicalProfessionalRestriction(RESTRICTED_MESSAGE, page.url)
    if pending.exists() and _ordinary_landing(page):
        pending.unlink()
    return response


@contextmanager
def dedicated_page(root=ROOT):
    from playwright.sync_api import sync_playwright
    with session_lock(root):
        address = ensure_browser(root)
        with sync_playwright() as playwright:
            browser = playwright.chromium.connect_over_cdp(address, timeout=6000)
            if len(browser.contexts) != 1:
                raise RuntimeError("Amazon VM Chrome unexpected browser context")
            context = browser.contexts[0]
            page = context.pages[0] if context.pages else context.new_page()
            yield page
            # Stopping Playwright disconnects from CDP, not the Chrome
            # process. Do NOT browser.close(), clear the context or cookies.


def read_page(url, *, root=ROOT, manual_open=False):
    if not allowed_url(url):
        raise ValueError("Not a permitted Amazon item/search URL")
    with dedicated_page(root) as page:
        response = navigate(page, root, url, manual_open=manual_open)
        return {"status_code": response.status if response else None,
                "url": page.url, "html": page.content(),
                "has_product_title": page.locator("#productTitle").count() > 0}


def manual_status(root=ROOT, screenshot=None):
    """Local operator inspection; never click, fill or submit anything."""
    with dedicated_page(root) as page:
        state = ("manual_verification_required" if is_challenge(page) else
                 "medical_professional_restriction" if is_medical_restriction(page) else
                 "page_open")
        display = (root / "display").read_text().strip()
        if not re.fullmatch(r":[0-9]+", display):
            raise RuntimeError("Amazon VM Chrome invalid display")
        if screenshot:
            subprocess.run(["scrot", "-o", screenshot], check=True,
                           env={**os.environ, "DISPLAY": display,
                                "XAUTHORITY": str(root / "Xauthority")})
        return {"state": state, "display": display,
                "manual_pending": (root / "manual-required.json").exists()}


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manual-open", help="Explicitly open a public item/search page for an operator")
    parser.add_argument("--snapshot", help="Capture the visible dedicated browser window")
    args = parser.parse_args()
    if args.manual_open:
        try:
            read_page(args.manual_open, manual_open=True)
        except (ManualVerificationRequired, MedicalProfessionalRestriction):
            pass
    print(json.dumps(manual_status(screenshot=args.snapshot)))
