"""Official Amazon Associates report collection using the portal-authenticated VM session."""
from __future__ import annotations

import json
import io
import csv
import hashlib
import ssl
import tempfile
import time
import urllib.request
import zipfile
from datetime import date
from pathlib import Path

import certifi
from playwright.sync_api import sync_playwright

VM_CDP = "http://127.0.0.1:19225"
URL = "https://affiliate.amazon.co.jp/home/reports"


class AmazonVMAuthRequired(RuntimeError):
    pass


class AmazonVMCollectorError(RuntimeError):
    pass


def collect(start: str, end: str, raw_dir: Path) -> list[Path]:
    with sync_playwright() as api:
        browser = api.chromium.connect_over_cdp(VM_CDP, timeout=15000)
        page = None
        try:
            if not browser.contexts:
                raise AmazonVMCollectorError("Amazon VM browser context unavailable")
            context = browser.contexts[0]
            page = context.new_page()
            page.goto(URL, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(1400)
            if "/ap/signin" in page.url or page.locator("input[type=password]").count():
                raise AmazonVMAuthRequired("Amazonアソシエイトの本人ログインが必要です。ポータルのVMからログインしてください。")
            if not (page.url.startswith("https://affiliate.amazon.co.jp/home/reports")
                    or page.url.startswith("https://affiliate.amazon.co.jp/p/reporting/earnings")):
                raise AmazonVMCollectorError("Amazonアソシエイトのレポート画面へ到達できませんでした")
            launcher = page.locator("#ac-report-download-launcher-osp")
            launcher.wait_for(state="visible",timeout=15000)
            launcher.click()
            page.wait_for_timeout(1000)
            # Explicitly select the authorized tracking ID; never infer it from all-tag CSV.
            tag = "sellemy-22" if start >= "2026-09-18" else "suzuron-22"
            if start < "2026-09-18" <= end:
                raise AmazonVMCollectorError("Split request at tracking ID cutover")
            page.locator('#ac-dropdown-container-report-download-trackingIds a.a-popover-trigger').click()
            opts = page.locator('#ac-dropdown-options-report-download-trackingIds')
            opts.locator('label').filter(has_text='すべて').click()
            target = opts.locator('label').filter(has_text=tag)
            target.click()
            selected = target.locator('input').input_value()
            opts.get_by_role('button',name='変更する').click()
            if page.locator('#ac-dropdown-report-download-trackingIds').input_value()!=selected or page.locator('#ac-dropdown-displayreport-download-trackingIds').text_content().strip()!=tag:
                raise AmazonVMCollectorError("Tracking filter readback failed")
            from_value = date.fromisoformat(start).strftime('%m/%d/%Y')
            to_value = date.fromisoformat(end).strftime('%m/%d/%Y')
            page.locator('#ac-report-daterange-popover-report-download-timeInterval a.a-popover-trigger').hover()
            page.wait_for_timeout(700)
            page.locator('input[name=ac-report-daterange-radio-report-download-timeInterval][value=custom]').evaluate('e=>e.click()')
            for field,value in [('from',from_value),('to',to_value)]:
                page.locator('#ac-report-daterange-cal-input-'+field+'-report-download-timeInterval').evaluate('(e,v)=>{e.value=v;e.dispatchEvent(new Event("change",{bubbles:true}))}',value)
            page.locator('#ac-report-daterange-ok-button-report-download-timeInterval-announce').evaluate('e=>e.click()')
            if tuple(page.locator('#ac-report-daterange-val-'+f+'-report-download-timeInterval').input_value() for f in ('from','to'))!=(from_value,to_value):
                raise AmazonVMCollectorError("Date filter readback failed")
            for selector in ('input[name=creativeasinWithPrivacy]','input[name=reportDownloadExportFormat][value=csv]'):
                control=page.locator(selector)
                control.evaluate('e=>e.click()')
                if not control.is_checked(): raise AmazonVMCollectorError('Report selection failed')
            snapshot_script="""() => Array.from(document.querySelectorAll('tr')).map(row => {
                const link=row.querySelector("a[title='ダウンロード']");
                return {text:row.textContent.trim().replace(/\\s+/g,' '),href:link?link.href:null};
              }).filter(row=>row.text.includes("Linked-Product") && row.text.includes("CSV"))"""
            prior=page.evaluate(snapshot_script)
            prior_text={row["text"] for row in prior}
            page.locator("#ac-reports-download-generate-osp-announce").click()
            export_href=None
            zero_result=None
            for _ in range(36):
                page.wait_for_timeout(5000)
                page.locator("#ac-report-download-refresh-link-osp").click()
                page.wait_for_timeout(2000)
                rows=page.evaluate(snapshot_script)
                added=[r for r in rows if r["text"] not in prior_text]
                export_href=next((r["href"] for r in added if r["href"]),None)
                zero_result=next((r["text"] for r in added if "データがありませんでした" in r["text"]),None)
                # Do not mistake the unrelated summary-table "no data" footer
                # for a newly generated report with explicitly zero earnings.
                if export_href is not None or zero_result is not None:
                    break
            if zero_result is not None:
                destination=raw_dir/f"amazon-official-zero-{start}-{end}.json"
                destination.parent.mkdir(parents=True,exist_ok=True)
                destination.write_text(json.dumps({
                    "provider":"amazon","period_start":start,"period_end":end,
                    "status":"explicit_zero","tracking_id":tag,"evidence":zero_result,
                    "observed_url":page.url},ensure_ascii=False,sort_keys=True),encoding="utf-8")
                return [destination]
            if export_href is None:
                raise AmazonVMCollectorError("Amazon official report generation timed out")
            response=page.request.get(export_href,timeout=60000)
            if not response.ok: raise AmazonVMCollectorError("Report download failed")
            with zipfile.ZipFile(io.BytesIO(response.body())) as package:
                names=[x for x in package.namelist() if x.lower().endswith('.csv')]
                if len(names)!=1: raise AmazonVMCollectorError("Unexpected ZIP contents")
                data=package.read(names[0])
            rows=list(csv.DictReader(io.StringIO(data.decode('utf-8-sig'))))
            if not rows or not {'日付','紹介料合計'}.issubset(rows[0]): raise AmazonVMCollectorError("Unexpected CSV schema")
            dest=raw_dir/f'amazon-official-{start}-{end}.csv'
            dest.parent.mkdir(parents=True,exist_ok=True)
            tmp=dest.with_suffix('.csv.new');tmp.write_bytes(data)
            proof=dest.with_suffix('.proof.json')
            proof.write_text(json.dumps(dict(tracking_id=tag,period_start=start,period_end=end,sha256=hashlib.sha256(data).hexdigest())),encoding='utf-8')
            tmp.replace(dest)
            return [dest]
        finally:
            if page is not None:
                page.close()
            # Disconnect without closing the shared browser.
