from __future__ import annotations

import os
import unittest
from copy import copy
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, PatternFill, Protection
from openpyxl.utils.indexed_list import IndexedList

from core.excel import parse_metric_sheet, load_data_workbook
from modules.option_fee import _option_layout


class PerformanceGuardTests(unittest.TestCase):

    def test_dynamic_cache_follows_bytes_across_worker_snapshots(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            cache = root / "runtime" / ".cache" / "excel"
            first, second = [root / folder / "历史.xlsx" for folder in ("worker1", "worker2")]
            first.parent.mkdir()
            second.parent.mkdir()
            book = Workbook()
            book.active.append([0, datetime(2025, 3, 1), .125])
            book.active["C1"].number_format = "0.0%"
            book.save(first)
            second.write_bytes(first.read_bytes())
            load_data_workbook(first, cache, by_content=True).close()
            with patch("core.excel.load_workbook", side_effect=AssertionError("unexpected parse")):
                warm = load_data_workbook(second, cache, by_content=True)
                self.assertEqual([c.value for c in warm.active[1]], [0, datetime(2025, 3, 1), .125])
                self.assertEqual(warm.active["C1"].number_format, "0.0%")
                warm.close()
            stamp = second.stat().st_mtime_ns
            book.active["A1"] = 9
            book.save(second)
            book.close()
            os.utime(second, ns=(stamp, stamp))
            fresh = load_data_workbook(second, cache, by_content=True)
            self.assertEqual(fresh.active["A1"].value, 9)
            fresh.close()
            [entry] = cache.glob("*.jsonl.gz")
            entry.write_bytes(entry.read_bytes()[:-4])
            with patch("core.excel.load_workbook", wraps=load_workbook) as read:
                load_data_workbook(second, cache, by_content=True).close()
                read.assert_called_once()

    def test_numeric_projection_preserves_missing_metrics_and_full_sheet(self):
        book = Workbook()
        sheet = book.active
        sheet.append(["指标", "统计类型", "分类", "26WK35", "26WK36"])
        sheet.append(["大定", "数量", "数量", 0, None])
        sheet.append(["动力", "占比", "增程", .25, .5])
        small = parse_metric_sheet(sheet, numeric_metrics_only=True, include_structures=False)
        full = parse_metric_sheet(sheet, numeric_metrics_only=True)
        self.assertEqual(small["26WK35"]["metrics"], {"大定": 0})
        self.assertEqual(small["26WK36"]["metrics"], {})
        self.assertEqual(small["26WK35"]["structures"], {})
        self.assertEqual(full["26WK35"]["structures"]["动力"][0]["share"], .25)
        book.close()

    def test_metric_and_option_layout_results_are_cached_per_sheet(self):
        workbook = Workbook()
        metric = workbook.active
        metric.cell(1, 4, "26WK35")
        metric.cell(2, 1, "大定")
        metric.cell(2, 2, "数量")
        metric.cell(2, 3, "数量")
        metric.cell(2, 4, 100)
        self.assertIs(parse_metric_sheet(metric), parse_metric_sheet(metric))

        option = workbook.create_sheet("选配金")
        option.cell(3, 3, "26-08")
        option.cell(4, 3, "免费")
        option.cell(4, 4, "0-5000")
        option.cell(5, 2, "订单数量")
        option.cell(5, 3, 10)
        option.cell(5, 4, 20)
        first = _option_layout(option)
        self.assertEqual(first, (3, 4, 5))
        self.assertIs(first, _option_layout(option))


if __name__ == "__main__":
    unittest.main()
