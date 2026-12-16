from __future__ import annotations

import json
import shutil
import subprocess
import unittest
from datetime import date, timedelta
from pathlib import Path

from openpyxl import Workbook

from core.excel import WorkbookItem, WorkbookStore
from core.models import Subject
from modules.overview import OverviewModule, _brief_windows


class OverviewBriefTests(unittest.TestCase):
    def setUp(self):
        self.store = WorkbookStore(Path("."))
        self.addCleanup(self.store.close)
        self.days = [date(2025, 12, 29) + timedelta(days=i) for i in range(10)]
        self.books = {}
        for key in ("大定", "锁单"):
            book = Workbook()
            book.remove(book.active)
            self.books[key] = book
            self.store.items.append(WorkbookItem(Path(key + "选配比例分析.xlsx"), book))

    def add(self, name, orders, locks):
        for key, metric, counts in (("大定", "净大定", orders), ("锁单", "交车锁单", locks)):
            if counts is None:
                continue
            book = self.books[key]
            sheet = book.create_sheet(name + "by天")
            sheet.append(["指标", "统计类型", "分类", *self.days, "总计"])
            sheet.append([metric, "数量", "数量", *counts, 99999])
            week = book.create_sheet(name + "by周")
            week.append(["指标", "统计类型", "分类", "26WK01", "26WK02"])
            week.append([metric, "数量", "数量", 700, 360])

    def reports(self, name="鸿蒙智行", kind="group"):
        board = OverviewModule().build(self.store, Subject("subject", name, kind))
        board = self.store.resolve_dashboard_sources(board)
        return board.views["week"]["pages"]["26WK02"]["briefs"]

    def compose(self, reports, mode="wtd"):
        if not shutil.which("node"):
            self.skipTest("Node.js unavailable")
        script = """
const fs = require('node:fs'), vm = require('node:vm');
const context = {window:{}};
vm.runInNewContext(fs.readFileSync('templates/overview_brief.js','utf8'), context);
const report = JSON.parse(fs.readFileSync(0,'utf8'));
const {text} = context.window.OverviewBrief.compose('主体', process.argv[1], report, 'data-id');
process.stdout.write(text);
"""
        return subprocess.run(["node", "-e", script, mode], cwd=Path(__file__).resolve().parents[1],
                              input=json.dumps(reports[mode]), text=True, encoding="utf-8",
                              capture_output=True, check=True).stdout

    def test_week_to_date_uses_three_days_and_original_share_base(self):
        self.add("鸿蒙智行", [100] * 7 + [120] * 3, [20] * 7 + [25] * 3)
        self.add("问界", [1] * 10, [25] * 7 + [28] * 3)
        self.add("智界", [1] * 10, [75] * 7 + [72] * 3)
        reports = self.reports()
        wtd = reports["wtd"]
        self.assertEqual((wtd["base_start"], wtd["base_end"]), ("2025-12-29", "2025-12-31"))
        self.assertEqual((wtd["start"], wtd["end"]), ("2026-01-05", "2026-01-07"))
        self.assertEqual(reports["week"]["totals"][0]["current"], 700)
        self.assertIsNone(reports["week"]["totals"][0]["previous"])
        self.assertEqual(reports["day"]["base_start"], "2025-12-31")
        self.assertEqual(wtd["totals"][0]["previous"], 300)
        self.assertEqual(wtd["totals"][1]["current"], 75)
        self.assertTrue(wtd["totals"][1]["sources"][0]["sheet"].endswith("by天"))
        self.assertEqual(wtd["shares"][0]["current_base"], 300)
        text = self.compose(reports)
        self.assertIn("留存大定 360 单，较基期增加 60 单，增长 20%", text)
        self.assertIn("交车锁单 75 单，较基期增加 15 单，增长 25%", text)
        self.assertIn("由 25% 变为 28%，上升 3 个百分点", text)
        self.assertIn("批次 data-id", text)
        self.assertNotIn("700", text)
        self.assertNotIn(".xlsx", text)

    def test_zero_base_blank_cell_and_unavailable_structure(self):
        self.add("鸿蒙智行", [0] * 7 + [2] * 3, [20, None] + [20] * 8)
        self.add("问界", [20] * 10, [0] * 7 + [23] * 3)
        reports = self.reports()
        self.assertEqual(reports["wtd"]["shares"], [])
        text = self.compose(reports)
        self.assertIn("留存大定从零增至 6 单", text)
        self.assertIn("交车锁单 60 单，基期数据不完整", text)
        self.assertNotIn("%", text)

    def test_pace_and_related_metrics_use_exact_daily_windows(self):
        self.add("鸿蒙智行", [10] * 7 + [20, 8, 14], [4] * 10)
        self.books["大定"]["鸿蒙智行by天"].append(["大定", "数量", "数量", *([25] * 10)])
        self.books["锁单"]["鸿蒙智行by天"].append(["已交付", "数量", "数量", *([3] * 10)])
        reports = self.reports()
        order, lock = reports["wtd"]["totals"]
        self.assertEqual(order["pace"], {"days": 3, "mean": 14, "peak": 20,
                                        "peak_date": "2026-01-05", "higher_days": 2})
        self.assertNotIn("peak", lock["pace"])
        self.assertEqual(order["related"]["current"], 75)
        self.assertEqual(lock["related"]["previous"], 9)
        self.assertEqual(lock["related"]["sources"][0]["file"], "锁单选配比例分析.xlsx")
        self.assertEqual(reports["day"]["totals"][0]["pace"],
                         {"start": "2025-12-31", "end": "2026-01-06", "prior_mean": 78 / 7})
        text = self.compose(reports)
        self.assertIn("日均 14 单", text)
        self.assertIn("大定 75 单", text)
        self.assertIn("已交付 9 单", text)
        self.assertIn("此前 7 天日均 11.14 单", self.compose(reports, "day"))

    def test_missing_daily_values_do_not_create_averages_or_supplementary_zeroes(self):
        self.add("鸿蒙智行", [3] * 8 + [None, 5], [2] * 10)
        reports = self.reports()
        for mode in ("day", "wtd"):
            row = reports[mode]["totals"][0]
            self.assertIsNone(row["pace"])
            self.assertNotIn("related", row)

    def test_brand_models_by_units_each_direction_and_aggregate_exclusion(self):
        self.add("问界", [100] * 7 + [120] * 3, [50] * 7 + [60] * 3)
        for name, base, current in (("M5", 0, 5), ("M6", 200, 210), ("M7", 1, 2),
                                    ("M8", 40, 30), ("M9", 30, 20), ("M10", 15, 14),
                                    ("M5&M6", 3, 500), ("F2N", 10, 300)):
            self.add(f"问界 {name} 2026款", [base] * 7 + [current] * 3, [2] * 10)
        self.add("智界 S7 2026款", [1] * 7 + [500] * 3, [10] * 10)
        results = self.reports("问界", "brand")["wtd"]
        changes = results["totals"][0]["changes"]
        self.assertEqual(results["totals"][0]["models"], {"count": 6, "up": 3, "down": 3})
        self.assertEqual([entry["delta"] for entry in changes], [30, 15, -30, -30])
        self.assertEqual([entry["name"].split()[1] for entry in changes], ["M6", "M5", "M8", "M9"])
        self.assertEqual(results["totals"][1]["changes"], [])
        self.assertEqual(results["shares"], [])

    def test_metrics_use_independent_model_sheets_without_future_years(self):
        self.add("问界", [30] * 7 + [40] * 3, [20] * 7 + [10] * 3)
        self.add("问界 M5 2025款", [10] * 7 + [14] * 3, None)
        self.add("问界 M6 2025款", None, [9] * 7 + [2] * 3)
        self.add("问界 M5 2027款", [None] * 10, [None] * 10)
        orders, locks = self.reports("问界", "brand")["wtd"]["totals"]
        self.assertEqual([(m["name"], m["delta"]) for m in orders["changes"]], [("问界 M5 2025款", 12)])
        self.assertEqual([(m["name"], m["delta"]) for m in locks["changes"]], [("问界 M6 2025款", -21)])

    def test_single_generation_omits_children_and_keeps_unknown_missing(self):
        name = "问界 M5 2026款"
        self.add(name, [20] * 7 + [30, None, 40], [10] * 7 + [0] * 3)
        report = self.reports(name, "generation")
        self.assertIsNone(report["wtd"]["totals"][0]["current"])
        self.assertFalse(report["wtd"]["shares"])
        text = self.compose(report)
        self.assertIn("留存大定本期数据不完整", text)
        self.assertIn("交车锁单 0 单，较基期减少 30 单，下降 100%", text)
        self.assertNotIn("方面", text)

    def test_window_is_cut_at_selected_end_export_cutoff_and_yesterday(self):
        today = date(2026, 1, 8)
        windows = _brief_windows("26WK02", "week", date(2026, 1, 10), today)
        self.assertEqual(windows["wtd"], (date(2026, 1, 7), 3))
        self.assertEqual(windows["week"], (date(2026, 1, 4), 7))
        historical = _brief_windows("26WK01", "week", date(2026, 1, 7), today)
        self.assertEqual(historical["day"], (date(2026, 1, 4), 1))
        self.assertNotIn("wtd", historical)
        self.assertEqual(_brief_windows("26-01", "month", date(2026, 1, 6), today)["wtd"],
                         (date(2026, 1, 6), 2))
        self.assertEqual(_brief_windows("26WK03", "week", date(2026, 1, 15), today), {})
