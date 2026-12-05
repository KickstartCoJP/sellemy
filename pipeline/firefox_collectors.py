from __future__ import annotations

import argparse
import calendar
import json
import shutil
import ssl
import tempfile
import time
import urllib.request
import zipfile
from datetime import date, timedelta
from urllib.parse import urljoin
from pathlib import Path
from typing import Iterable

import certifi
from selenium import webdriver
from selenium.common.exceptions import NoSuchElementException
from selenium.webdriver.common.by import By
from selenium.webdriver.firefox.options import Options

FIREFOX = str(Path.home() / "Applications/SellemyFirefox158.app/Contents/MacOS/firefox")
PROFILE_ROOT = Path.home() / "Library/Application Support/Sellemy/browser-profiles"
RAW_DIR = Path.home() / "Library/Application Support/Sellemy/analytics/affiliate-raw"


class CollectorError(RuntimeError):
    pass


class AuthenticationRequired(CollectorError):
    pass


def months(start: str, end: str) -> Iterable[str]:
    cursor = date.fromisoformat(start).replace(day=1)
    final = date.fromisoformat(end).replace(day=1)
    while cursor <= final:
        yield cursor.strftime("%Y-%m")
        cursor = (cursor.replace(day=28) + timedelta(days=4)).replace(day=1)


def driver(profile_name: str, download_dir: Path) -> webdriver.Firefox:
    profile = PROFILE_ROOT / profile_name
    if not profile.is_dir():
        raise CollectorError(f"Firefox profile missing: {profile_name}")
    download_dir.mkdir(parents=True, exist_ok=True)
    runtime_profile = download_dir / "firefox-profile"
    shutil.copytree(
        profile,
        runtime_profile,
        ignore=shutil.ignore_patterns(".parentlock", "lock", ".startup-incomplete"),
    )
    opts = Options()
    opts.binary_location = FIREFOX
    opts.add_argument("-headless")
    opts.add_argument("-no-remote")
    opts.add_argument("-profile")
    opts.add_argument(str(runtime_profile))
    opts.set_preference("browser.download.folderList", 2)
    opts.set_preference("browser.download.dir", str(download_dir))
    opts.set_preference("browser.download.useDownloadDir", True)
    opts.set_preference("browser.helperApps.neverAsk.saveToDisk",
                        "text/csv,application/csv,application/octet-stream")
    return webdriver.Firefox(options=opts)
def wait_download(directory: Path, before: set[Path], timeout: int = 90) -> Path:
    deadline = time.time() + timeout
    while time.time() < deadline:
        candidates = {p for p in directory.iterdir() if p.is_file()}
        partial = [p for p in candidates if p.suffix in {".part", ".tmp"}]
        completed = sorted(candidates - before, key=lambda p: p.stat().st_mtime)
        if completed and not partial:
            return completed[-1]
        time.sleep(1)
    raise CollectorError("official report download timed out")


def install(downloaded: Path, destination: Path) -> Path:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(destination.suffix + ".new")
    shutil.copy2(downloaded, temporary)
    if temporary.stat().st_size == 0:
        temporary.unlink(missing_ok=True)
        raise CollectorError("provider returned an empty file")
    temporary.replace(destination)
    return destination


def collect_rakuten(start: str, end: str, raw_dir: Path = RAW_DIR) -> list[Path]:
    temp = Path(tempfile.mkdtemp(prefix="sellemy-rakuten-"))
    out: list[Path] = []
    browser = driver("rakuten-affiliate", temp)
    try:
        browser.get("https://affiliate.rakuten.co.jp/")
        if "login.account.rakuten.com" in browser.current_url:
            raise AuthenticationRequired("Rakuten Firefox session requires interactive reauthentication")
        cookie = "; ".join(f"{x['name']}={x['value']}" for x in browser.get_cookies())
        for month in months(start, end):
            url = f"https://affiliate.rakuten.co.jp/api/report/download/monthly?format=csv&date={month}"
            request = urllib.request.Request(url, headers={"Cookie": cookie, "User-Agent": "Mozilla/5.0"})
            destination = raw_dir / f"rakuten-monthly-{month}.csv"
            temporary = temp / f"{month}.csv"
            context = ssl.create_default_context(cafile=certifi.where())
            with urllib.request.urlopen(request, timeout=60, context=context) as response:
                temporary.write_bytes(response.read())
            out.append(install(temporary, destination))
    finally:
        browser.quit()
        shutil.rmtree(temp, ignore_errors=True)
    return out


def _first(browser: webdriver.Firefox, selectors: list[str]):
    for selector in selectors:
        try:
            element = browser.find_element(By.CSS_SELECTOR, selector)
            if element.is_displayed():
                return element
        except NoSuchElementException:
            pass
    return None
def collect_amazon(start: str, end: str, raw_dir: Path = RAW_DIR) -> list[Path]:
    from datetime import timedelta
    if __package__:
        from .amazon_vm_collector import collect as collect_vm, AmazonVMAuthRequired, AmazonVMCollectorError
    else:
        from amazon_vm_collector import collect as collect_vm, AmazonVMAuthRequired, AmazonVMCollectorError
    end = min(end, (date.today()-timedelta(days=1)).isoformat())
    if start > end:
        raise CollectorError("No completed Amazon reporting day")
    try:
        return collect_vm(start, end, raw_dir)
    except AmazonVMAuthRequired as exc:
        raise AuthenticationRequired(str(exc)) from exc
    except AmazonVMCollectorError as exc:
        raise CollectorError(str(exc)) from exc


def collect(providers: list[str], start: str, end: str) -> dict[str, object]:
    result: dict[str, object] = {"range": [start, end], "providers": {}}
    for provider in providers:
        fn = collect_amazon if provider == "amazon" else collect_rakuten
        try:
            files = fn(start, end)
            result["providers"][provider] = {"status": "succeeded", "files": [str(x) for x in files]}
        except AuthenticationRequired as exc:
            result["providers"][provider] = {"status": "authentication_required", "error": str(exc)}
        except Exception as exc:
            result["providers"][provider] = {"status": "failed", "error": f"{type(exc).__name__}: {exc}"}
    return result
def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--provider", action="append", choices=("amazon", "rakuten"))
    parser.add_argument("--start-date", required=True)
    parser.add_argument("--end-date", default=date.today().isoformat())
    args = parser.parse_args()
    providers = args.provider or ["amazon", "rakuten"]
    result = collect(providers, args.start_date, args.end_date)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if any(row["status"] != "succeeded" for row in result["providers"].values()):
        raise SystemExit(2)


if __name__ == "__main__":
    main()
