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

    def reports(self, name="鸿蒙智行", kind="group", grain="week", period="26WK02"):
        board = OverviewModule().build(self.store, Subject("subject", name, kind))
        board = self.store.resolve_dashboard_sources(board)
        return board.views[grain]["pages"][period]["briefs"]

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
        self.assertEqual(list(reports), ["wtd", "week"])
        daily = self.reports(grain="day", period="2026-01-07")
        self.assertEqual(list(daily), ["day"])
        self.assertEqual(daily["day"]["base_start"], "2025-12-31")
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
        daily = self.reports(grain="day", period="2026-01-07")
        self.assertEqual(daily["day"]["totals"][0]["pace"],
                         {"start": "2025-12-31", "end": "2026-01-06", "prior_mean": 78 / 7})
        text = self.compose(reports)
        self.assertIn("日均 14 单", text)
        self.assertIn("大定 75 单", text)
        self.assertIn("已交付 9 单", text)
        self.assertIn("此前 7 天日均 11.14 单", self.compose(daily, "day"))

    def test_missing_daily_values_do_not_create_averages_or_supplementary_zeroes(self):
        self.add("鸿蒙智行", [3] * 8 + [None, 5], [2] * 10)
        daily = self.reports(grain="day", period="2026-01-07")
        for report in (daily["day"], self.reports()["wtd"]):
            row = report["totals"][0]
            self.assertIsNone(row["pace"])
            self.assertNotIn("related", row)

    def test_brand_models_rank_by_rate_excluding_zero_base_and_aggregates(self):
        self.add("问界", [100] * 7 + [120] * 3, [50] * 7 + [60] * 3)
        for name, base, current in (("M5", 0, 5), ("M6", 200, 210), ("M7", 1, 2),
                                    ("M8", 40, 30), ("M9", 30, 20), ("M10", 15, 14),
                                    ("M5&M6", 3, 500), ("F2N", 10, 300)):
            self.add(f"问界 {name} 2026款", [base] * 7 + [current] * 3, [2] * 10)
        self.add("智界 S7 2026款", [1] * 7 + [500] * 3, [10] * 10)
        results = self.reports("问界", "brand")["wtd"]
        changes = results["totals"][0]["changes"]
        self.assertEqual(results["totals"][0]["models"], {"count": 6, "up": 3, "down": 3})
        self.assertEqual([entry["rate"] for entry in changes], [1, .05, -1 / 3, -.25])
        self.assertEqual([entry["name"].split()[1] for entry in changes], ["M7", "M6", "M9", "M8"])
        text = self.compose({"wtd": results})
        self.assertIn("问界 M7 2026款 增长 100%，问界 M6 2026款 增长 5%", text)
        self.assertIn("问界 M9 2026款 下降 33.33%，问界 M8 2026款 下降 25%", text)
        self.assertNotIn("问界 M5", text)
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
        daily = _brief_windows("2026-01-08", "day", today, today)
        self.assertEqual(daily["day"][:2], (date(2026, 1, 7), date(2026, 1, 7)))
        windows = _brief_windows("26WK02", "week", date(2026, 1, 10), today)
        self.assertEqual(windows["wtd"], (date(2026, 1, 5), date(2026, 1, 7),
                                          date(2025, 12, 29), date(2025, 12, 31)))
        self.assertEqual(windows["week"][:2], (date(2025, 12, 29), date(2026, 1, 4)))
        historical = _brief_windows("26WK01", "week", date(2026, 1, 7), today)
        self.assertEqual(list(historical), ["week"])
        self.assertEqual(_brief_windows("26-01", "month", date(2026, 1, 6), today),
                         {"mtd": (date(2026, 1, 1), date(2026, 1, 6), date(2025, 12, 1), date(2025, 12, 6))})
        self.assertEqual(_brief_windows("26WK03", "week", date(2026, 1, 15), today), {})

    def test_calendar_month_boundaries_and_shorter_previous_month(self):
        for year, feb_end in ((2024, 29), (2025, 28)):
            cutoff = date(year, 3, 31)
            self.assertEqual(_brief_windows(f"{year}-03", "month", cutoff, cutoff),
                             {"mtd": (date(year, 3, 1), date(year, 3, 30),
                                      date(year, 2, 1), date(year, 2, feb_end))})
            self.assertEqual(_brief_windows(f"{year}-02", "month", cutoff, cutoff),
                             {"month": (date(year, 2, 1), date(year, 2, feb_end),
                                        date(year, 1, 1), date(year, 1, 31))})
            self.assertEqual(_brief_windows(f"{year}-03", "month", cutoff, date(year, 3, 1)), {})

    def add_months(self, name, periods, orders, locks):
        for key, metric, counts in (("大定", "净大定", orders), ("锁单", "交车锁单", locks)):
            if counts is not None:
                sheet = self.books[key].create_sheet(name + "by月")
                sheet.append(["指标", "统计类型", "分类", *periods])
                sheet.append([metric, "数量", "数量", *counts])

    def test_short_daily_export_uses_month_sheet_and_exact_previous_month(self):
        self.days = [date(2026, 2, 5) + timedelta(days=i) for i in range(14)]
        periods = ["25-12", "26-01", "26-02"]
        for name in ("鸿蒙智行", "问界", "问界 M6 2026款"):
            self.add(name, [3] * 14, [2] * 14)
            self.add_months(name, periods, [120, 180, 75], [100, 0, 48])
        self.books["大定"]["鸿蒙智行by月"].append(["大定", "数量", "数量", 130, 200, 80])
        for name, kind in (("鸿蒙智行", "group"), ("问界", "brand"), ("问界 M6 2026款", "generation")):
            jan = self.reports(name, kind, "month", "26-01")["month"]
            first, second = jan["totals"]
            self.assertEqual((first["current"], first["previous"]), (180, 120))
            self.assertEqual((second["current"], second["previous"]), (0, 100))
            self.assertEqual(jan["month_period"], "26-01")
            self.assertTrue(first["sources"][0]["sheet"].endswith("by月"))
            self.assertIsNone(first["pace"])
            if kind == "group":
                self.assertEqual(first["related"]["current"], 200)
                self.assertEqual(first["changes"][0]["delta"], 60)
        self.assertIn("月表", self.compose({"month": jan}, "month"))
        feb = self.reports(grain="month", period="26-02")["mtd"]
        self.assertEqual(feb["totals"][0]["current"], 75)
        self.assertIsNone(feb["totals"][0]["previous"])
        self.assertIsNone(feb["base_start"])
        self.assertFalse(feb["shares"])
        copied = self.compose({"mtd": feb}, "mtd")
        self.assertIn("月表累计", copied)
        for invalid in ("同期", "基期", "日均", "峰值", "null"):
            self.assertNotIn(invalid, copied)

    def test_other_sheets_longer_history_cannot_turn_missing_month_into_zero(self):
        self.days = [date(2026, 1, 1) + timedelta(days=i) for i in range(31)]
        self.add("鸿蒙智行", [3] * 31, [2] * 31)
        self.add_months("鸿蒙智行", ["25-11", "25-12", "26-01"], [None, 41, 93], [None, 22, 62])
        self.days = [date(2025, 11, 1), date(2026, 1, 31)]
        self.add("问界", [2, 3], [1, 2])
        self.assertFalse(self.reports(grain="month", period="25-11"))
        dec = self.reports(grain="month", period="25-12")["month"]
        self.assertEqual(dec["totals"][0]["current"], 41)
        self.assertIsNone(dec["totals"][0]["previous"])
        jan = self.reports(grain="month", period="26-01")["month"]
        self.assertEqual(jan["totals"][1]["previous"], 22)
        self.assertEqual(jan["totals"][1]["current"], 62)

    def test_month_only_and_discontinuous_baseline_do_not_invent_comparison(self):
        self.add_months("鸿蒙智行", ["25-10", "25-12", "26-01"], [9, 12, 0], [20, None, 18])
        dec = self.reports(grain="month", period="25-12")["month"]
        self.assertEqual(dec["totals"][0]["current"], 12)
        self.assertIsNone(dec["totals"][0]["previous"])
        self.assertIsNone(dec["totals"][1]["current"])

    def test_month_sheet_not_required_for_complete_daily_summary(self):
        self.days = [date(2025, 12, 1) + timedelta(days=i) for i in range(62)]
        self.add("鸿蒙智行", [4] * 62, [2] * 62)
        self.add_months("鸿蒙智行", ["26-01"], [999], None)
        report = self.reports(grain="month", period="26-01")["month"]
        self.assertNotIn("month_period", report)
        self.assertEqual(report["totals"][0]["current"], 124)

    def test_month_reports_use_previous_month_for_totals_pace_and_model_changes(self):
        self.days = [date(2025, 12, 1) + timedelta(days=i) for i in range(65)]
        self.add("鸿蒙智行", [10] * 31 + [20] * 31 + [30] * 3, [40] * 65)
        self.add("问界 M6 2026款", [1] * 31 + [2] * 31 + [5] * 3, [5] * 65)
        for book, metric in ((self.books["大定"], "净大定"), (self.books["锁单"], "交车锁单")):
            sheet = book.create_sheet("鸿蒙智行by月")
            sheet.append(["指标", "统计类型", "分类", "26-01", "26-02"])
            sheet.append([metric, "数量", "数量", 9999, 9999])
        complete = self.reports(grain="month", period="26-01")
        self.assertEqual(list(complete), ["month"])
        january = complete["month"]["totals"][0]
        self.assertEqual((january["current"], january["previous"]), (620, 310))
        self.assertEqual(january["changes"][0]["delta"], 31)
        partial = self.reports(grain="month", period="26-02")
        self.assertEqual(list(partial), ["mtd"])
        february = partial["mtd"]["totals"][0]
        self.assertEqual((february["current"], february["previous"]), (90, 60))
        self.assertEqual(february["changes"][0]["delta"], 9)
        self.assertEqual(february["pace"]["previous_mean"], 20)
        for reports, mode in ((complete, "month"), (partial, "mtd")):
            text = self.compose(reports, mode)
            self.assertIn("经营月报", text)
            self.assertIn("上月", text)
            self.assertNotIn("周", text)
            self.assertNotIn("9999", text)
