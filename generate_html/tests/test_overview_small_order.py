"""Reservation trends switch source only at the subject and time-grain boundary."""
from pathlib import Path
from unittest import TestCase

from openpyxl import Workbook

from core.excel import WorkbookItem, WorkbookStore
from core.models import Subject
from modules.overview import OverviewModule


MODEL = "问界 M6 2026款"


def detail(book, name, suffix, periods, metrics):
    sheet = book.create_sheet(name + "by" + suffix)
    sheet.append(["指标", "统计类型", "分类", *periods])
    for metric, values in metrics.items():
        sheet.append([metric, "数量", "数量", *values])
    return sheet


def chart(book, title, subject, metric, periods, totals):
    sheet = book.create_sheet(title)
    sheet.append([subject])
    sheet.append([None, metric, *periods])
    sheet.append([None, "总计", *totals])
    return sheet


class SmallOrderTrendTests(TestCase):
    def setUp(self):
        self.store = WorkbookStore(Path("."))
        self.addCleanup(self.store.close)
        self.small = self.book("小订")

    def book(self, stage, suffix=""):
        book = Workbook()
        book.remove(book.active)
        path = Path(f"鸿蒙智行{stage}选配比例分析{suffix}.xlsx")
        self.store.items.append(WorkbookItem(path, book))
        return book

    def build(self):
        return OverviewModule().build(self.store, Subject("m6", MODEL, "generation", "问界"))

    def test_detail_wins_even_at_zero_or_blank_and_other_grains_fall_back(self):
        days = ["2026-12-01", "2026-12-02", "2026-12-03"]
        sheet = detail(self.small, MODEL, "天", days, {"小订": [90, 91, 92], "净小订": [12, 0, None]})
        sheet.append(["版本", "占比", "Max", .75, 0, 0])
        chart(self.small, "问界净小订by天图表", MODEL, "净小订", days, [33, 34, 35])
        chart(self.small, "问界净小订by周图表", MODEL, "周净小订", ["26WK49"], [28])
        chart(self.small, "问界by月图表", "问界 M7 2026款", "留存小订", ["26-12"], [250])
        board = self.build()
        self.assertEqual(set(board.views), {"day", "week"})
        day = board.views["day"]["pages"][days[0]]["sections"][0]
        self.assertEqual(day["data"]["totals"], [12, 0, 0])
        self.assertEqual(day["data"]["series"], [{"name": "Max", "values": [.75, 0, 0]}])
        self.assertEqual(day["source"]["sheet"], sheet.title)
        week = board.views["week"]["pages"]["26WK49"]["sections"][0]
        self.assertTrue(week["title"].endswith("留存小订趋势"))
        self.assertEqual(week["source"]["sheet"], "问界净小订by周图表")
        self.assertEqual(week["data"]["totals"], [28])
        self.assertEqual([s.sheet for s in board.sources], [sheet.title, "问界净小订by周图表"])

    def test_missing_metric_is_not_a_missing_sheet(self):
        detail(self.small, MODEL, "周", ["26WK49"], {"其他指标": [20]})
        chart(self.small, "问界by周图表", MODEL, "留存小订", ["26WK49"], [900])
        self.assertIsNone(self.build())

    def test_keep_gross_and_retained_quantities_separate_across_workbooks(self):
        detail(self.small, MODEL, "天", ["2026-12-01"], {"小订": [99]})
        chart(self.small, "问界by月图表", MODEL, "小订", ["26-12"], [110])
        chart(self.small, "问界净小订by月图表", MODEL, "净小订", ["26-12"], [44])
        chart(self.book("小订", "_2025"), "问界by月图表", MODEL, "小订", ["25-12"], [500])
        chart(self.book("小订", "_补充"), "问界by月图表", MODEL, "留存小订", ["26-11"], [22])
        board = self.build()
        day = board.views["day"]["pages"]["2026-12-01"]["sections"][0]
        self.assertEqual(day["title"], MODEL + "日度小订趋势")
        self.assertEqual(day["data"]["totals"], [99])
        month = board.views["month"]["pages"]["26-12"]["sections"][0]
        self.assertTrue(month["title"].endswith("留存小订趋势"))
        self.assertEqual(month["data"]["periods"], ["26-11", "26-12"])
        self.assertEqual(month["data"]["totals"], [22, 44])

    def test_chart_only_does_not_change_order_and_lock_metrics_or_periods(self):
        detail(self.book("大定"), MODEL, "周", ["26WK48"], {"大定": [50], "留存大定": [40]})
        detail(self.book("锁单"), MODEL, "周", ["26WK48"], {"交车锁单": [30], "已交付": [20]})
        chart(self.small, "问界by周图表", MODEL, "周小订", ["26WK49"], [80])
        view = self.build().views["week"]
        self.assertEqual(view["periods"], ["26WK48"])
        self.assertEqual(view["default_period"], "26WK48")
        page = view["pages"]["26WK48"]
        self.assertEqual([k["value"] for k in page["kpis"]], [50, 40, 30, 20])
        small = page["sections"][2]
        self.assertEqual(small["title"], MODEL + "周度小订趋势")
        self.assertEqual(small["data"]["totals"], [80])
        self.assertEqual(small["source"]["sheet"], "问界by周图表")
