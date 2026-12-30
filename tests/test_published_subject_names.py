"""发布库里主体键带前缀（group:/gen:）时，网页侧显示名与 Excel 打平，不误报“对应不同业务编码”."""
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from core.order_source import PublishedReport, load_reports
from core.report_views import _funnel

DDL = """
CREATE TABLE op2_contract(major INTEGER, minor INTEGER);
CREATE TABLE op2_head(report_id INTEGER PRIMARY KEY, kind TEXT, file_name TEXT, revision TEXT,
                      saved_at TEXT, data_as_of TEXT, series_count INTEGER, period_count INTEGER, fact_count INTEGER);
CREATE TABLE op2_current(report_id INTEGER PRIMARY KEY, kind TEXT, file_name TEXT, revision TEXT,
                         saved_at TEXT, data_as_of TEXT, series_count INTEGER, period_count INTEGER,
                         fact_count INTEGER, report_id_ref INTEGER);
CREATE TABLE op2_series(series_id INTEGER PRIMARY KEY, report_id INTEGER, sort_no INTEGER, subject_key TEXT,
                        name TEXT, scope TEXT, brand TEXT, grain TEXT, phase INTEGER, phase_label TEXT, member_json TEXT);
CREATE TABLE op2_period(series_id INTEGER, period_no INTEGER, period_key TEXT, status TEXT);
CREATE TABLE op2_member(series_id INTEGER, member_key TEXT, name TEXT);
CREATE TABLE op2_mix_item(series_id INTEGER, item_no INTEGER, dimension TEXT, label TEXT, role TEXT, basis TEXT, sort_no INTEGER);
CREATE TABLE op2_mix(series_id INTEGER, period_no INTEGER, item_no INTEGER, quantity REAL, share REAL, stores REAL, base_count REAL);
CREATE TABLE op2_funnel(series_id INTEGER, period_no INTEGER, orders INTEGER, retained INTEGER,
                        sales_locked INTEGER, delivery_locked INTEGER, shipped INTEGER, arrived INTEGER,
                        delivered INTEGER, order_to_lock_days REAL, lock_to_delivery_days REAL);
"""

REPORTS = {
    # 选配：集团主体（库键带 group: 前缀，显示名不带）
    "鸿蒙智行小订选配比例分析.xlsx": ("small_mix", [("group:鸿蒙智行", "鸿蒙智行", "day")]),
    # 转化：集团主体周表 + 月表（月表键带 #月），发布时两张表的显示名都是“鸿蒙智行”
    "鸿蒙智行订单7级转化报表.xlsx": ("funnel", [("group:鸿蒙智行", "鸿蒙智行", "week"),
                                             ("group:鸿蒙智行#月", "鸿蒙智行", "month")]),
}
REVISION = "a" * 32


class PublishedSubjectNamesTest(TestCase):
    def test_group_key_and_month_view_do_not_collide(self):
        with TemporaryDirectory() as temp:
            db = Path(temp) / "order-preprocess.sqlite3"
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.executescript(DDL)
                conn.execute("INSERT INTO op2_contract VALUES (2, 0)")
                for report_id, (name, (kind, series)) in enumerate(REPORTS.items(), 1):
                    stamp = f"2026-12-25 15:0{report_id}:00.000"
                    conn.execute("INSERT INTO op2_head VALUES (?,?,?,?,?,?,?,?,?)",
                                 (report_id, kind, name, REVISION, "2026-12-24 00:00:00", stamp, len(series), len(series), len(series)))
                    conn.execute("INSERT INTO op2_current VALUES (?,?,?,?,?,?,?,?,?,?)",
                                 (report_id, kind, name, REVISION, stamp, "2026-12-24 00:00:00", len(series), len(series), len(series), report_id))
                    for series_id, (key, display, grain) in enumerate(series, report_id * 10):
                        conn.execute("INSERT INTO op2_series VALUES (?,?,?,?,?,?,?,?,0,NULL,NULL)",
                                     (series_id, report_id, 0, key, display,
                                      "group", None, grain))
                        conn.execute("INSERT INTO op2_period VALUES (?,1,?,'observed')",
                                     (series_id, "2026-W01" if grain == "week" else "2026-01"))
                        if kind == "funnel":
                            conn.execute("INSERT INTO op2_funnel VALUES (?,1,10,9,8,7,6,5,4,1.5,2.5)", (series_id,))
                        else:
                            conn.execute("INSERT INTO op2_mix_item VALUES (?,1,'颜色','白','option',NULL,0)", (series_id,))
                            conn.execute("INSERT INTO op2_mix VALUES (?,1,1,10,0.5,NULL,10)", (series_id,))
            with closing(sqlite3.connect(db)) as conn, conn:
                refs = [PublishedReport.from_record(db, dict(zip(
                    ("file_name", "report_id", "revision", "saved_at"), row))) for row in conn.execute(
                    "SELECT file_name, report_id, revision, saved_at FROM op2_current ORDER BY report_id")]
            books = load_reports(refs)
            subjects = sorted(sheet.subject for book in books.values() for sheet in book.worksheets)
            # 集团主体不触发“对应不同业务编码”；周表/月表同名时月表用“鸿蒙智行_月”区分
            self.assertEqual(subjects, ["鸿蒙智行", "鸿蒙智行", "鸿蒙智行_月"])

    def test_month_series_gets_suffix(self):
        series = {"name": "鸿蒙智行", "subject_key": "group:鸿蒙智行#月", "scope": "group", "brand": None,
                  "member": [], "phase": 0, "phase_label": None, "grain": "month", "period": [], "funnel": []}
        sheet, = _funnel(series)
        self.assertEqual(sheet.subject, "鸿蒙智行_月")
        self.assertEqual(sheet.title.strip(), "鸿蒙智行 by月")

    def test_month_title_discovery_and_conversion_views(self):
        import os
        from unittest.mock import patch
        from core.discovery import discover_subjects
        from core.excel import WorkbookStore
        from core.order_source import database_path
        from modules.conversion import ConversionModule

        with TemporaryDirectory() as temp, patch.dict(
            os.environ, ORDER_SOURCE_MODE="auto", ORDER_PREPROCESS_DB="", FORECAST_SUMMARY_DB=""
        ), patch("core.discovery.generation_records", return_value=[]):
            src = Path(temp) / "shared" / "订单汇总"
            src.mkdir(parents=True)
            db = database_path(src)
            db.parent.mkdir(parents=True)
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.executescript(DDL)
                conn.execute("INSERT INTO op2_contract VALUES (2, 0)")
                for report_id, (name, (kind, series)) in enumerate(REPORTS.items(), 1):
                    stamp = f"2026-12-25 15:0{report_id}:00.000"
                    conn.execute("INSERT INTO op2_head VALUES (?,?,?,?,?,?,?,?,?)",
                                 (report_id, kind, name, REVISION, "2026-12-24 00:00:00", stamp, len(series), len(series), len(series)))
                    conn.execute("INSERT INTO op2_current VALUES (?,?,?,?,?,?,?,?,?,?)",
                                 (report_id, kind, name, REVISION, stamp, "2026-12-24 00:00:00", len(series), len(series), len(series), report_id))
                    for series_id, (key, display, grain) in enumerate(series, report_id * 10):
                        conn.execute("INSERT INTO op2_series VALUES (?,?,?,?,?,?,?,?,0,NULL,NULL)",
                                     (series_id, report_id, 0, key, display, "group", None, grain))
                        conn.execute("INSERT INTO op2_period VALUES (?,1,?,'observed')",
                                     (series_id, "2026-W01" if grain == "week" else "2026-01"))
                        if kind == "funnel":
                            conn.execute("INSERT INTO op2_funnel VALUES (?,1,10,9,8,7,6,5,4,1.5,2.5)", (series_id,))
                        else:
                            conn.execute("INSERT INTO op2_mix_item VALUES (?,1,'颜色','白','option',NULL,0)", (series_id,))
                            conn.execute("INSERT INTO op2_mix VALUES (?,1,1,10,0.5,NULL,10)", (series_id,))
            store = WorkbookStore(src)
            self.addCleanup(store.close)
            store.load()
            funnel = store.find("订单7级转化").workbook
            self.assertEqual(funnel.sheetnames, ["鸿蒙智行 by周", "鸿蒙智行 by月"])
            self.assertEqual(store.report_subjects["鸿蒙智行"].subject_key, "group:鸿蒙智行")
            subjects = discover_subjects(store)
            self.assertEqual([s.name for s in subjects], ["鸿蒙智行"])
            board = ConversionModule().build(store, subjects[0])
            self.assertIsNotNone(board)
            self.assertEqual(set(board.views), {"week", "month"})

    def test_distinct_business_codes_with_same_name_still_raise(self):
        from core.order_source import SourceError

        with TemporaryDirectory() as temp:
            db = Path(temp) / "order-preprocess.sqlite3"
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.executescript(DDL)
                conn.execute("INSERT INTO op2_contract VALUES (2, 0)")
                for rid, kind, name, key in (
                    (1, "small_mix", "鸿蒙智行小订选配比例分析.xlsx", "gen:code_a"),
                    (2, "order_mix", "鸿蒙智行大定选配比例分析.xlsx", "gen:code_b"),
                ):
                    stamp = f"2026-12-25 15:0{rid}:00.000"
                    conn.execute("INSERT INTO op2_head VALUES (?,?,?,?,?,?,?,?,?)",
                                 (rid, kind, name, REVISION, "2026-12-24 00:00:00", stamp, 1, 1, 1))
                    conn.execute("INSERT INTO op2_current VALUES (?,?,?,?,?,?,?,?,?,?)",
                                 (rid, kind, name, REVISION, stamp, "2026-12-24 00:00:00", 1, 1, 1, rid))
                    sid = rid * 10
                    conn.execute("INSERT INTO op2_series VALUES (?,?,0,?,'问界 M9 2026款','generation','问界','day',0,NULL,NULL)",
                                 (sid, rid, key))
                    conn.execute("INSERT INTO op2_period VALUES (?,1,'2026-01-01','observed')", (sid,))
                    conn.execute("INSERT INTO op2_mix_item VALUES (?,1,'颜色','白','option',NULL,0)", (sid,))
                    conn.execute("INSERT INTO op2_mix VALUES (?,1,1,10,0.5,NULL,10)", (sid,))
            with closing(sqlite3.connect(db)) as conn, conn:
                refs = [PublishedReport.from_record(db, dict(zip(
                    ("file_name", "report_id", "revision", "saved_at"), row))) for row in conn.execute(
                    "SELECT file_name, report_id, revision, saved_at FROM op2_current ORDER BY report_id")]
            with self.assertRaisesRegex(SourceError, "对应不同业务编码"):
                load_reports(refs)
