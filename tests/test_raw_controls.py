"""Exercise the same raw-table controls against the real API and an offline file."""
import csv
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

from core.config import load_config
from core.renderer import render_dynamic_dashboard
from core.web_shell import b64gzip, write_static_shell


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.getenv("ORDER_DASHBOARD_BROWSER_TESTS") == "1", "Opt-in browser regression")
class RawControlsTests(unittest.TestCase):
    def test_filtered_sort_and_export_in_fullscreen(self):
        from fastapi.testclient import TestClient
        from playwright.sync_api import sync_playwright
        from core.server import create_app

        header = ["指标", "车型", "渠道", "金额"]
        matches = [["净大定", "甲车", "门店", f"{i * 5 + .5:,.1f}"] for i in range(1, 212)]
        # All three larger values are on page two, each excluded by a different condition.
        rows = [header, *matches, ["净大定", "甲车", "线上", "1,200.7"],
                ["净大定", "乙车", "门店", "1,300.8"], ["留存大定", "甲车", "门店", "1,400.9"]]
        catalog = {
            "meta": {"generated_at": "2026-01-01T00:00:00"}, "config": load_config(ROOT / "config.json"),
            "subjects": [{"id": "test", "name": "样例", "type": "group", "modules": ["raw"]}],
            "raw_files": [{"name": "净大定&原表.xlsx", "sheets": [
                {"name": "净大定by天", "total_rows": len(rows), "total_cols": len(header)}]}],
        }
        blocks = {"0|0": b64gzip(json.dumps({"rows": rows}))}
        with TemporaryDirectory(prefix="raw-controls-") as folder, sync_playwright() as pw:
            root = Path(folder)
            static = root / "static.html"
            write_static_shell(catalog, blocks, {}, ROOT / "templates", static)
            render_dynamic_dashboard({**catalog, "raw_blocks": blocks}, ROOT / "templates", root / "entry.html")
            app = create_app(root / "runtime", root / "state", web_dir=root / "runtime")
            browser = pw.chromium.launch(headless=True, channel="msedge" if sys.platform == "win32" else None)
            with TestClient(app, base_url="http://localhost") as client:
                def serve(route):
                    # Test the portal fallback without requiring an open port or an actual portal.
                    if route.request.url == "http://localhost/portal":
                        return route.fulfill(content_type="text/html", body="""
                            <style>body{margin:0}iframe{border:none;width:100%;height:100vh;display:block}</style>
                            <div id="frame-container">
                                <iframe data-app="orderiq" allow="fullscreen 'none'" src="/?module=raw"></iframe>
                            </div>""")
                    response = client.get(route.request.url)
                    route.fulfill(status=response.status_code, content_type=response.headers.get("content-type"),
                                  body=response.content)

                for dynamic, width in [(True, 1440), (False, 390)]:
                    with self.subTest(dynamic=dynamic, width=width):
                        page = browser.new_page(viewport={"width": width, "height": 860}, reduced_motion="reduce")
                        errors = []
                        page.on("pageerror", lambda error: errors.append(str(error)))
                        try:
                            if dynamic:
                                page.route("http://localhost/**", serve)
                                page.goto("http://localhost/portal")
                                frame = page.frame_locator("iframe")
                            else:
                                page.goto(static.as_uri() + "?module=raw")
                                frame = page
                            self._exercise(page, frame, dynamic, [header, *reversed(matches)])
                            self.assertEqual(errors, [])
                        finally:
                            page.close()
            browser.close()

    def _exercise(self, page, frame, dynamic, expected_csv):
        from playwright.sync_api import expect

        def open_column(index):
            frame.locator(f'#rawTable th button[data-raw-column="{index}"]').click()

        amounts = frame.locator('#rawTable td[data-raw-col="3"]')
        expect(amounts.first).to_have_text("5.5")
        expect(frame.locator("#rawSheet option:checked")).to_have_text("净大定by天")
        expect(frame.locator('#rawTable td[data-raw-col="0"]').first).to_have_text("净大定")
        frame.locator("#rawSearch").fill("留存大定")
        expect(amounts).to_have_count(1)
        expect(amounts.first).to_have_text("1,400.9")
        frame.locator("#clearRawSearch").click()
        expect(amounts.first).to_have_text("5.5")
        frame.locator("#rawFullscreen").click()
        expect(frame.locator("html.raw-fullscreen")).to_have_count(1)
        expect(frame.locator("#rawFile option:checked")).to_have_text("净大定&原表.xlsx")
        expect(frame.locator(".topbar")).to_be_hidden()
        expect(frame.locator(".module-bar")).to_be_hidden()
        open_column(3)
        frame.locator('#rawColumnMenu [data-sort="desc"]').click()
        expect(amounts.first).to_have_text("1,400.9")
        for index, value, first in [(0, "净大定", "1,300.8"), (1, "甲车", "1,200.7")]:
            open_column(index)
            frame.locator("#rawValueSearch").fill(value)
            expect(frame.locator("#rawValues label")).to_have_count(1)
            frame.locator("#rawValues label", has_text=value).locator("input[type=checkbox]").check()
            frame.locator("#rawApplyFilter").click()
            expect(amounts.first).to_have_text(first)
            expect(frame.locator("#rawRuleList")).to_contain_text(value)
        open_column(2)
        frame.locator('#rawColumnMenu [data-mode="contains"]').click()
        frame.locator("#rawValueSearch").fill("店")
        frame.locator("#rawApplyFilter").click()
        expect(amounts.first).to_have_text("1,055.5")
        frame.locator("#rawSearch").fill("净大定")
        expect(amounts.first).to_have_text("1,055.5")
        if dynamic:
            frame.locator("#rawNext").click()
            expect(amounts).to_have_count(11)
            expect(amounts.first).to_have_text("55.5")
        with page.expect_download() as download:
            frame.locator("#exportRaw").click()
        with download.value.path().open(encoding="utf-8-sig", newline="") as stream:
            self.assertEqual(list(csv.reader(stream)), expected_csv)
        frame.locator("#rawClearAll").click()
        expect(amounts.first).to_have_text("5.5")
        frame.locator("#rawFullscreen").click()
        expect(frame.locator("html.raw-fullscreen")).to_have_count(0)
        expect(frame.locator(".topbar")).to_be_visible()
