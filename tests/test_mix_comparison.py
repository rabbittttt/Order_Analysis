from __future__ import annotations

import shutil
import subprocess
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from openpyxl import Workbook

from core.excel import WorkbookItem, WorkbookStore
from core.models import Subject
from modules.order_mix import LockMixModule, OrderMixModule, SmallOrderMixModule


class StageComparisonTests(unittest.TestCase):
    subject = Subject("m5", "问界 M5 2025款", "generation", "问界")

    def setUp(self):
        self.store = WorkbookStore(Path("."))
        self.addCleanup(self.store.close)

    def add_sheet(self, module, rows, dates=("2025-09-01", "2025-09-02"), suffix=""):
        book = Workbook()
        sheet = book.active
        sheet.title = self.subject.name + "by天"
        sheet.append(["指标", "统计类型", "分类", *dates])
        for row in rows:
            sheet.append(row)
        self.store.items.append(WorkbookItem(Path(module.keyword + "分析" + suffix + ".xlsx"), book))

    def facts(self, module):
        board = self.store.resolve_dashboard_sources(module.build(self.store, self.subject))
        day = board.views["day"]
        sections = next(iter(day["pages"].values()))["sections"]
        self.assertIn("选配偏好变化排行", [section["title"] for section in sections])
        return day["mix_facts"]

    @unittest.skipUnless(shutil.which("node"), "Node.js unavailable")
    def test_browser_calculations(self):
        subprocess.run(["node", str(Path(__file__).with_name("mix_comparison.cjs"))], check=True)

    def test_share_only_row_retains_name_without_inventing_counts(self):
        module = OrderMixModule()
        self.add_sheet(module, [
            ["净大定", "数量", "数量", 100, 100],
            ["版本", "数量", "Max", 80, 100],
            ["版本", "占比", "Max", .8, 1.0],
            [None, None, "Pro", .2, None],
        ])
        dim = self.facts(module)["dimensions"][0]
        self.assertEqual(dim["rows"][1], {"label": "Pro", "counts": [None, None], "uncounted": [0]})
        self.assertFalse(dim["complete"][0])

    def test_independent_bases_and_zero_change(self):
        cases = [
            (SmallOrderMixModule(), "小订", [30, 80], [100, 200], 10),
            (OrderMixModule(), "净大定", [20, 15], [50, 50], -10),
            (LockMixModule(), "交车锁单", [5, 10], [20, 40], 0),
        ]
        for module, metric, counts, bases, _ in cases:
            self.add_sheet(module, [[metric, "数量", "数量", *bases],
                                    ["版本", "占比", "Max", *[n / d for n, d in zip(counts, bases)]],
                                    ["版本", "数量", "Max", *counts]])
        for module, metric, counts, bases, change in cases:
            dim = self.facts(module)["dimensions"][0]
            self.assertEqual(dim["basis"], [metric, metric])
            self.assertEqual(dim["bases"], bases)
            self.assertEqual(dim["complete"], [False, False])
            actual = dim["rows"][0]["counts"]
            self.assertEqual(actual, counts)
            self.assertAlmostEqual((actual[1] / bases[1] - actual[0] / bases[0]) * 100, change)

    def test_complete_distribution_with_rounding_and_ended_dates_only(self):
        module = OrderMixModule()
        today = datetime.now(timezone(timedelta(hours=8))).date()
        self.add_sheet(module, [
            ["大定", "数量", "数量", 90, 80, 35, 1, 1, 5],
            ["版本", "数量", "Max", 40, 20, 3, 1, 1, 4],
            [None, None, "Pro", 20, 10, 3, 1, 1, 4],
            [None, None, "已下架", None, None, None, None, None, None],
            ["版本", "占比", "Max", .6667, .6667, .5, .5, .5, .5],
            [None, None, "Pro", .3333, .3333, .5, .5, .5, .5],
        ], ["2025-09-02", "2025-09-01", "总计", today, today + timedelta(days=1), "近28天"])
        facts = self.facts(module)
        self.assertEqual(facts["dates"], ["2025-09-01", "2025-09-02"])
        dim = facts["dimensions"][0]
        self.assertEqual(dim["bases"], [30, 60])
        self.assertEqual(dim["complete"], [True, True])
        self.assertEqual(dim["rows"][0]["counts"], [20, 40])

    def test_unknown_zero_duplicate_and_multi_selection(self):
        module = LockMixModule()
        self.add_sheet(module, [
            ["交车锁单", "数量", "数量", 100, None],
            ["已交付", "数量", "数量", 80, 40],
            ["选装包", "数量", "A", 60, 10],
            [None, None, "B", 40, None],
            [None, None, "C", 0, 0],
            ["版本", "数量", "Max", 10, 40],
            [None, None, "Max", 20, 30],
            [None, None, "Pro", 30, None],
        ])
        package, version = self.facts(module)["dimensions"]
        self.assertFalse(package["exclusive"])
        self.assertEqual(package["complete"], [False, False])
        self.assertEqual(package["bases"], [100, None])
        self.assertEqual(package["rows"][1]["counts"], [40, None])
        self.assertEqual(package["rows"][2]["counts"], [0, 0])
        self.assertEqual(version["complete"], [False, False])
        self.assertEqual(version["rows"], [{"label": "Max", "counts": [None, None]},
                                           {"label": "Pro", "counts": [30, None]}])

    def test_two_physical_sources_keep_renamed_options_separate(self):
        module = SmallOrderMixModule()
        for index, name in enumerate(["Pro", "Pro 新版"], 1):
            self.add_sheet(module, [["小订", "数量", "数量", 100], ["版本", "数量", name, index]],
                           [f"2025-09-0{index}"], str(index))
        facts = self.facts(module)
        self.assertEqual({s["file"] for s in facts["sources"]},
                         {item.path.name for item in self.store.items})
        self.assertEqual(facts["dates"], ["2025-09-01", "2025-09-02"])
        self.assertEqual({row["label"]: row["counts"] for row in facts["dimensions"][0]["rows"]},
                         {"Pro": [1, None], "Pro 新版": [None, 2]})
