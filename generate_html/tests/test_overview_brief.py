from __future__ import annotations

import json
import shutil
import subprocess
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from openpyxl import Workbook

from core.excel import WorkbookItem, WorkbookStore
from core.models import Subject
from modules.overview import OverviewModule, _rolling_days


class OverviewBriefTests(unittest.TestCase):
    def setUp(self):
        self.today = date(2026, 1, 8)
        self.store = WorkbookStore(Path("."))
        self.addCleanup(self.store.close)
        self.days = [date(2025, 12, 25) + timedelta(days=i) for i in range(14)]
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
        with patch("modules.overview.datetime") as clock:
            clock.now.return_value.date.return_value = self.today
            board = OverviewModule().build(self.store, Subject("subject", name, kind))
        board = self.store.resolve_dashboard_sources(board)
        return board.views[grain]["pages"][period]["briefs"]

    def compose(self, reports, mode="week"):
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

    def test_adjacent_seven_day_windows_use_same_dates_for_shares_and_related_counts(self):
        self.add("鸿蒙智行", [100] * 7 + [120] * 7, [20] * 7 + [25] * 7)
        self.add("问界", [1] * 14, [25] * 7 + [28] * 7)
        self.add("智界", [1] * 14, [75] * 7 + [72] * 7)
        self.books["大定"]["鸿蒙智行by天"].append(["大定", "数量", "数量", *([25] * 14)])
        self.books["锁单"]["鸿蒙智行by天"].append(["已交付", "数量", "数量", *([3] * 14)])
        reports = self.reports()
        self.assertEqual(list(reports), ["week"])
        report = reports["week"]
        self.assertEqual((report["base_start"], report["base_end"]), ("2025-12-25", "2025-12-31"))
        self.assertEqual((report["start"], report["end"]), ("2026-01-01", "2026-01-07"))
        order, lock = report["totals"]
        self.assertEqual((order["current"], order["previous"]), (840, 700))
        self.assertEqual(order["related"]["current"], 175)
        self.assertEqual(lock["related"]["previous"], 21)
        self.assertEqual(lock["related"]["sources"][0]["file"], "锁单选配比例分析.xlsx")
        self.assertEqual(report["shares"][0]["current_base"], 700)
        text = self.compose(reports)
        self.assertIn("留存大定 840 单，较前7天增加 140 单，增长 20%", text)
        self.assertIn("交车锁单 175 单，较前7天增加 35 单，增长 25%", text)
        self.assertIn("由 25% 变为 28%，上升 3 个百分点", text)
        self.assertIn("批次 data-id", text)
        self.assertNotIn(".xlsx", text)
        self.assertNotIn("同期", text)
        self.assertNotIn("基期", text)

    def test_daily_uses_previous_calendar_day_only(self):
        self.add("鸿蒙智行", [1] * 12 + [12, 18], [4] * 14)
        reports = self.reports(grain="day", period="2026-01-07")
        self.assertEqual(list(reports), ["day"])
        report = reports["day"]
        self.assertEqual((report["end"], report["base_end"]), ("2026-01-07", "2026-01-06"))
        self.assertIsNone(report["totals"][0]["pace"])
        text = self.compose(reports, "day")
        self.assertIn("2026-01-07 对比 2026-01-06", text)
        self.assertIn("较前一天增加 6 单，增长 50%", text)
        for word in ("上周", "日均", "基期", "本期"):
            self.assertNotIn(word, text)

    def test_zero_base_blank_cell_and_unavailable_structure(self):
        self.add("鸿蒙智行", [0] * 7 + [2] * 7, [20, None] + [20] * 12)
        self.add("问界", [20] * 14, [0] * 7 + [23] * 7)
        reports = self.reports()
        self.assertEqual(reports["week"]["shares"], [])
        text = self.compose(reports)
        self.assertIn("留存大定从零增至 14 单", text)
        self.assertIn("交车锁单 140 单，前7天数据不完整", text)
        self.assertNotIn("%", text)

    def test_pace_uses_same_seven_day_periods(self):
        self.add("鸿蒙智行", [10] * 7 + [14] * 4 + [20, 8, 14], [4] * 14)
        reports = self.reports()
        order, lock = reports["week"]["totals"]
        self.assertEqual(order["pace"], {"days": 7, "mean": 14, "peak": 20,
                                         "peak_date": "2026-01-05", "previous_mean": 10})
        self.assertNotIn("peak", lock["pace"])
        text = self.compose(reports)
        self.assertIn("日均 14 单，较前7天日均增加 4 单", text)
        self.assertNotIn("上周同日", text)

    def test_missing_daily_values_do_not_create_averages_or_supplementary_zeroes(self):
        self.add("鸿蒙智行", [3] * 12 + [None, 5], [2] * 14)
        daily = self.reports(grain="day", period="2026-01-07")
        for report in (daily["day"], self.reports()["week"]):
            row = report["totals"][0]
            self.assertIsNone(row["pace"])
            self.assertNotIn("related", row)
        self.assertIsNone(daily["day"]["totals"][0]["previous"])

    def test_brand_models_rank_by_rate_excluding_zero_base_and_aggregates(self):
        self.add("问界", [100] * 7 + [120] * 7, [50] * 7 + [60] * 7)
        for name, base, current in (("M5", 0, 5), ("M6", 200, 210), ("M7", 1, 2),
                                    ("M8", 40, 30), ("M9", 30, 20), ("M10", 15, 14),
                                    ("M5&M6", 3, 500), ("F2N", 10, 300)):
            self.add(f"问界 {name} 2026款", [base] * 7 + [current] * 7, [2] * 14)
        self.add("智界 S7 2026款", [1] * 7 + [500] * 7, [10] * 14)
        results = self.reports("问界", "brand")["week"]
        changes = results["totals"][0]["changes"]
        self.assertEqual(results["totals"][0]["models"], {"count": 6, "up": 3, "down": 3})
        self.assertEqual([entry["rate"] for entry in changes], [1, .05, -1 / 3, -.25])
        self.assertEqual([entry["name"].split()[1] for entry in changes], ["M7", "M6", "M9", "M8"])
        text = self.compose({"week": results})
        self.assertIn("问界 M7 2026款 增长 100%，问界 M6 2026款 增长 5%", text)
        self.assertIn("问界 M9 2026款 下降 33.33%，问界 M8 2026款 下降 25%", text)
        self.assertNotIn("问界 M5", text)
        self.assertEqual(results["totals"][1]["changes"], [])
        self.assertEqual(results["shares"], [])

    def test_metrics_use_independent_model_sheets_without_future_years(self):
        self.add("问界", [30] * 7 + [40] * 7, [20] * 7 + [10] * 7)
        self.add("问界 M5 2025款", [10] * 7 + [14] * 7, None)
        self.add("问界 M6 2025款", None, [9] * 7 + [2] * 7)
        self.add("问界 M5 2027款", [None] * 14, [None] * 14)
        orders, locks = self.reports("问界", "brand")["week"]["totals"]
        self.assertEqual([(m["name"], m["delta"]) for m in orders["changes"]], [("问界 M5 2025款", 28)])
        self.assertEqual([(m["name"], m["delta"]) for m in locks["changes"]], [("问界 M6 2025款", -49)])

    def test_single_generation_omits_children_and_keeps_unknown_missing(self):
        name = "问界 M5 2026款"
        self.add(name, [20] * 11 + [30, None, 40], [10] * 7 + [0] * 7)
        report = self.reports(name, "generation")
        self.assertIsNone(report["week"]["totals"][0]["current"])
        self.assertFalse(report["week"]["shares"])
        text = self.compose(report)
        self.assertIn("留存大定数据不完整", text)
        self.assertIn("交车锁单 0 单，较前7天减少 70 单，下降 100%", text)
        self.assertNotIn("方面", text)

    def test_rolling_cutoff_today_and_boundary_days(self):
        today = date(2026, 12, 18)
        for grain, period, as_of, cutoff, end, length in (
            ("day", "2026-12-18", today, today, "2026-12-17", 1),
            ("day", "2026-12-10", today, today, "2026-12-10", 1),
            ("week", "26WK51", today, today, "2026-12-17", 7),
            ("week", "26WK50", today, today, "2026-12-13", 7),
            ("month", "26-12", today, today, "2026-12-17", 30),
            ("month", "26-12", date(2026, 12, 1), today, "2026-11-30", 30),
            ("week", "26WK51", date(2026, 12, 14), today, "2026-12-13", 7),
            ("week", "26WK51", today, date(2026, 12, 12), "2026-12-12", 7),
        ):
            with self.subTest(grain=grain, period=period, cutoff=cutoff):
                current, previous = _rolling_days(period, grain, cutoff, as_of, allow_lag=True)
                expected = date.fromisoformat(end)
                self.assertEqual(previous + current, tuple((expected - timedelta(days=i)).isoformat()
                                                          for i in reversed(range(length * 2))))
        self.assertEqual(_rolling_days("27-01", "month", today, today, allow_lag=True), ((), ()))

    def add_months(self, name, periods, orders, locks):
        for key, metric, counts in (("大定", "净大定", orders), ("锁单", "交车锁单", locks)):
            if counts is not None:
                sheet = self.books[key].create_sheet(name + "by月")
                sheet.append(["指标", "统计类型", "分类", *periods])
                sheet.append([metric, "数量", "数量", *counts])

    def test_historical_january_uses_december_and_current_february_keeps_rolling(self):
        self.today = date(2026, 2, 4)
        self.days = [date(2025, 12, 1) + timedelta(days=i) for i in range(65)]
        self.add("鸿蒙智行", [10] * 31 + [20] * 31 + [30] * 3, [40] * 65)
        self.add("问界 M6 2026款", [1] * 31 + [2] * 31 + [5] * 3, [5] * 65)
        self.add_months("鸿蒙智行", ["26-01", "26-02"], [9999] * 2, [9999] * 2)
        january = self.reports(grain="month", period="26-01")["month"]
        self.assertEqual((january["start"], january["end"]), ("2026-01-01", "2026-01-31"))
        self.assertEqual((january["base_start"], january["base_end"]), ("2025-12-01", "2025-12-31"))
        order = january["totals"][0]
        self.assertEqual((order["current"], order["previous"]), (620, 310))
        self.assertEqual(order["changes"][0]["delta"], 31)
        self.assertTrue(january["calendar_period"])
        self.assertNotIn("source_period", january)
        feb = self.reports(grain="month", period="26-02")
        self.assertEqual(list(feb), ["month"])
        report = feb["month"]
        self.assertEqual((report["start"], report["end"]), ("2026-01-05", "2026-02-03"))
        order = report["totals"][0]
        self.assertEqual((order["current"], order["previous"]), (630, 340))
        self.assertEqual(order["changes"][0]["delta"], 35)
        self.assertAlmostEqual(order["pace"]["previous_mean"], 340 / 30)
        text = self.compose(feb, "month")
        self.assertIn("经营月报（近30天）", text)
        self.assertIn("较前30天增加", text)
        for word in ("上月", "同比", "同期", "基期", "本期", "9999"):
            self.assertNotIn(word, text)

    def test_previous_calendar_month_includes_first_day_and_uses_real_month_lengths(self):
        self.today = date(2026, 12, 18)
        self.days = [date(2026, 10, 1) + timedelta(days=i) for i in range(61)]
        self.add("鸿蒙智行", [10] * 31 + [20] * 30, [5] * 61)
        self.add_months("鸿蒙智行", ["26-11"], [9999], None)
        reports = self.reports(grain="month", period="26-11")
        report = reports["month"]
        self.assertEqual((report["start"], report["end"]), ("2026-11-01", "2026-11-30"))
        self.assertEqual((report["base_start"], report["base_end"]), ("2026-10-01", "2026-10-31"))
        order = report["totals"][0]
        self.assertEqual((order["current"], order["previous"]), (600, 310))
        self.assertEqual((order["pace"]["mean"], order["pace"]["previous_mean"]), (20, 10))
        text = self.compose(reports, "month")
        self.assertIn("较上月增加 290 单", text)
        self.assertNotIn("近30天", text)
        self.assertNotIn("基期", text)

    def test_historical_week_runs_monday_through_sunday_across_iso_year(self):
        self.today = date(2026, 1, 5)
        self.days = [date(2025, 12, 22) + timedelta(days=i) for i in range(14)]
        self.add("鸿蒙智行", [3] * 7 + [5] * 7, [2] * 14)
        reports = self.reports(period="26WK01")
        week = reports["week"]
        self.assertTrue(week["calendar_period"])
        self.assertEqual((week["start"], week["end"]), ("2025-12-29", "2026-01-04"))
        self.assertEqual((week["base_start"], week["base_end"]), ("2025-12-22", "2025-12-28"))
        self.assertEqual(week["totals"][0]["current"], 35)
        self.assertIn("较上周增加 14 单", self.compose(reports))
        current = self.reports()["week"]
        self.assertFalse(current["calendar_period"])
        self.assertEqual(current["end"], week["end"])
        self.assertIn("近7天", self.compose({"week": current}))

    def test_short_daily_export_uses_only_matching_closed_period_sheets(self):
        self.today = date(2026, 2, 19)
        self.days = [date(2026, 2, 5) + timedelta(days=i) for i in range(14)]
        self.add("鸿蒙智行", [3] * 14, [2] * 14)
        self.add_months("鸿蒙智行", ["25-12", "26-01", "26-02"], [80, 120, 75], [90, 100, 48])
        self.assertFalse(self.reports(grain="month", period="26-02"))
        jan = self.reports(grain="month", period="26-01")["month"]
        self.assertEqual((jan["source_period"], jan["base_period"]), ("26-01", "25-12"))
        self.assertEqual((jan["totals"][0]["current"], jan["totals"][0]["previous"]), (120, 80))
        self.assertIsNone(jan["totals"][0]["pace"])
        self.assertTrue(jan["totals"][0]["sources"][0]["sheet"].endswith("by月"))
        week = self.reports()["week"]
        self.assertEqual((week["source_period"], week["base_period"]), ("26WK02", "26WK01"))
        self.assertEqual((week["totals"][0]["current"], week["totals"][0]["previous"]), (360, 700))
        self.assertTrue(week["totals"][0]["sources"][0]["sheet"].endswith("by周"))
        self.today = date(2026, 3, 1)
        self.assertFalse(self.reports(grain="month", period="26-02"))

    def test_leap_month_and_skipped_month_do_not_invent_a_comparison(self):
        self.add_months("鸿蒙智行", ["23-12", "24-02", "25-02"], [1, 3, 5], [2, 4, 6])
        for label, end in (("24-02", "2024-02-29"), ("25-02", "2025-02-28")):
            feb = self.reports(grain="month", period=label)["month"]
            self.assertEqual(feb["end"], end)
            self.assertIsNone(feb["totals"][0]["previous"])
            self.assertIsNone(feb["base_period"])

    def test_truncated_history_uses_month_pair_without_inventing_zero(self):
        self.today = date(2026, 2, 6)
        self.days = [date(2026, 1, 1) + timedelta(days=i) for i in range(31)]
        self.add("鸿蒙智行", [3] * 31, [2] * 31)
        self.add_months("鸿蒙智行", ["25-11", "25-12", "26-01"], [None, 41, 93], [None, 22, 62])
        self.days = [date(2025, 11, 1), date(2026, 2, 5)]
        self.add("问界", [2, 3], [1, 2])
        self.assertFalse(self.reports(grain="month", period="25-11"))
        jan = self.reports(grain="month", period="26-01")["month"]
        self.assertEqual(jan["totals"][1]["current"], 62)
        self.assertEqual(jan["totals"][1]["previous"], 22)
        self.assertFalse(jan["shares"])

    def test_subject_cutoff_uses_earliest_end_across_its_own_sheets(self):
        self.today = date(2026, 1, 31)
        self.days = [date(2025, 12, 1) + timedelta(days=i) for i in range(65)]
        self.add("鸿蒙智行", [4] * 65, None)
        self.days = self.days[:61]
        self.add("鸿蒙智行", None, [2] * 61)
        self.add_months("鸿蒙智行", ["26-01"], [999], None)
        self.days = [date(2026, 2, 5)]
        self.add("问界", [2], [1])
        report = self.reports(grain="month", period="26-01")["month"]
        self.assertNotIn("source_period", report)
        self.assertEqual(report["end"], "2026-01-30")
        self.assertEqual(report["totals"][0]["current"], 120)
