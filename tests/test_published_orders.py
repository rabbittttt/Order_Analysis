"""Exercise the business-table path independently of the data producer."""
import os
from pathlib import Path
import sqlite3
from contextlib import closing
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from openpyxl import load_workbook
from io import BytesIO

from core.data_paths import order_workbooks, verify_sales_summary, SalesSummaryRefreshing
from core.excel import WorkbookStore, parse_metric_sheet
from core.order_reports import catalog, open_source
from core.order_source import (
    ORDER_FILES, PublishedReport, SourceError, database_path, forecast_summary_database_path,
)
from core.report_export import workbook_bytes
from core.sync import copy_stable_inputs, refresh_key, source_signature
from modules.cancellation import _parse_daily_retreat, CancellationModule
from modules.order_mix import _option_base
from core.models import Subject


# Intentionally omit unrelated tables. Discovery must only inspect the catalog.
SQL = """
CREATE VIEW op2_contract AS SELECT 2 AS major,0 AS minor;
CREATE TABLE op2_head(file_name, report_id);
CREATE TABLE op2_report(report_id,file_name,kind,revision,series_count,period_count,fact_count,saved_at,data_as_of);
CREATE VIEW op2_current AS SELECT r.* FROM op2_head h JOIN op2_report r USING(report_id,file_name);
CREATE TABLE op2_series(series_id,report_id,subject_key,scope,name,brand,phase,phase_label,grain,sort_no);
CREATE TABLE op2_member(series_id,member_key,name);
CREATE TABLE op2_period(series_id,period_no,period_key,start_at,end_at,status);
CREATE TABLE op2_mix_item(series_id,item_no,role,dimension,label);
CREATE TABLE op2_mix(series_id,item_no,period_no,quantity,share,stores,base_count);
CREATE TABLE op2_cancel_version(series_id,period_no,version,cancel_rate);
CREATE TABLE op2_cancel_day(series_id,period_no,small_cancel,order_cancel,cancelled,
    small_cancel_cum,order_cancel_cum,cancelled_cum,small_share,conversion_rate,small_cancel_rate,
    order_cancel_rate,cancel_rate);
"""


class PublishedInputTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src = self.root / "shared" / "订单汇总"
        self.src.mkdir(parents=True)
        env = patch.dict(os.environ, ORDER_SOURCE_MODE="auto", ORDER_PREPROCESS_DB="", FORECAST_SUMMARY_DB="")
        env.start()
        self.addCleanup(env.stop)
        self.path = database_path(self.src)
        self.path.parent.mkdir(parents=True)
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.executescript(SQL)
        for sid, kind, name, count in [(1,"small_mix", ORDER_FILES[0], 3), (2,"cancel",ORDER_FILES[3],1)]:
            self.db.execute("INSERT INTO op2_report VALUES(?,?,?,?,1,1,?,'2026-12-02 01:00:00.000',"
                            "'2026-12-02 00:00:00')", (sid, name, kind, str(sid)*32, count))
            self.db.execute("INSERT INTO op2_head VALUES(?,?)", (name, sid))
            self.db.execute("INSERT INTO op2_series VALUES(?,?,'gen:问界 M6 2026款','generation',"
                            "'问界 M6 2026款','问界',0,NULL,'day',0)", (sid, sid))
            self.db.execute("INSERT INTO op2_period VALUES(?,1,'2026-12-01','2026-12-01 00:00:00',"
                            "'2026-12-02 00:00:00','observed')", (sid,))
        self.db.executescript("""
            INSERT INTO op2_mix_item VALUES(1,1,'kpi','小订',''),(1,2,'kpi','留存小订',''),(1,3,'option','版本','基础版');
            INSERT INTO op2_mix VALUES(1,1,1,100,NULL,NULL,NULL),(1,2,1,90,NULL,NULL,NULL),(1,3,1,28,0.28,NULL,100);
            INSERT INTO op2_cancel_day VALUES(2,1,3,7,10,3,7,10,NULL,NULL,NULL,NULL,NULL);
        """)

    def test_poll_and_auto_fallback(self):
        for name in (ORDER_FILES[0], ORDER_FILES[0].replace(".xlsx","_2021-2025.xlsx"), ORDER_FILES[1]):
            (self.src / name).touch()
        with open_source(self.path) as conn:
            trace = []
            conn.set_trace_callback(trace.append)
            self.assertEqual(len(catalog(conn)), 2)
            self.assertFalse(any("op2_mix" in sql or "op2_series" in sql for sql in trace))
            with self.assertRaises(sqlite3.OperationalError):
                conn.execute("DELETE FROM op2_head")
        chosen = {p.name:p for p in order_workbooks(self.src)}
        self.assertEqual(set(chosen), {ORDER_FILES[0], ORDER_FILES[1], ORDER_FILES[3]})
        self.assertIsInstance(chosen[ORDER_FILES[0]], PublishedReport)
        self.assertEqual(chosen[ORDER_FILES[1]], self.src / ORDER_FILES[1])
        with patch.dict(os.environ, ORDER_SOURCE_MODE="sqlite"), self.assertRaisesRegex(SourceError, "缺数据"):
            order_workbooks(self.src)
        with patch.dict(os.environ, ORDER_SOURCE_MODE="excel"), patch("sqlite3.connect", side_effect=AssertionError):
            self.assertEqual(len(order_workbooks(self.src)), 3)

    def test_frozen_and_download(self):
        sig = source_signature(self.src)
        frozen = self.root / "frozen"
        frozen.mkdir()
        copy_stable_inputs(self.src, frozen, sig)
        self.assertFalse(list(self.root.rglob("*.xlsx")))
        inputs = order_workbooks(frozen, frozen=True, signature=sig)
        store = WorkbookStore(frozen)
        self.addCleanup(store.close)
        with patch("core.excel.load_workbook", side_effect=AssertionError):
            store.load(paths=inputs)
        small = store.find("小订选配比例").workbook.worksheets[0]
        option = parse_metric_sheet(small)["2026-12-01"]["structures"]["版本"][0]
        self.assertEqual((option["count"], option["share"]), (28, .28))
        options = parse_metric_sheet(small, strict_options=True)["2026-12-01"]["structures"]["版本"]
        self.assertEqual(_option_base("small", "版本", {}, options), (100, None, False))
        day = store.find("小订退订").workbook.worksheets[0]
        parsed = _parse_daily_retreat(day)[0]
        self.assertEqual((parsed["daily"], parsed["big_daily"], parsed["total_daily"]), (3,7,10))
        subject = Subject("test", "问界 M6 2026款", "generation", "问界")
        board = CancellationModule().build(store, subject)
        cards = next(iter(board.views["day"]["pages"].values()))["kpis"]
        self.assertEqual([c["value"] for c in cards[:3]], [100,90,10])
        self.db.execute("UPDATE op2_report SET revision=? WHERE report_id=1", ("a"*32,))
        self.db.commit()
        self.assertNotEqual(refresh_key(sig), refresh_key(source_signature(self.src)))
        with self.assertRaises(SalesSummaryRefreshing):
            verify_sales_summary(sig)
        with self.assertRaises(SourceError):
            WorkbookStore(frozen).load(paths=inputs)
        # Already published bytes belong to the old report even after an upstream switch.
        content = workbook_bytes([(day.title, day.displayed()), ("=name", [["=label"]])])
        with closing(load_workbook(BytesIO(content))) as book:
            self.assertEqual(int(book.active["D2"].value), 10)
            self.assertEqual(book.worksheets[1]["A1"].data_type,"s")

    def test_topic_snapshot_survives_republication_and_keeps_excel_separate(self):
        import base64
        from fastapi.testclient import TestClient
        from openpyxl import Workbook
        from core.data_paths import SALES_SUMMARY
        from core.server import create_app
        from main import build

        summary = self.src / SALES_SUMMARY
        book = Workbook()
        book.active.append(["车型", "大定"])
        book.active.append(["测试", 7])
        book.save(summary)
        # A shadow workbook must never replace the published topic or be opened.
        (self.src / ORDER_FILES[0]).write_bytes(b"stale")
        runtime = self.root / "runtime"
        output = self.root / "index.html"
        offline, _ = build(self.src, self.root / "offline.html", static=True)
        build(self.src, output, runtime_dir=runtime, publish_only=True)
        with TestClient(create_app(runtime, self.root / "state"), base_url="http://localhost") as client:
            catalog = client.get("/api/catalog").json()
            files = catalog["raw_files"]
            self.assertEqual(files, offline["raw_files"])
            names = [f["name"] for f in files]
            self.assertCountEqual(names, [ORDER_FILES[0], ORDER_FILES[3], SALES_SUMMARY])
            index = names.index(ORDER_FILES[0])
            topic = files[index]
            self.assertTrue(topic["report_revision"].startswith("op2:1:"))
            self.assertEqual(topic["sheets"][0]["source_sheet"], "问界 M6 2026款 by天")
            params = {"dataset": catalog["dataset_id"], "file": index}
            self.db.execute("UPDATE op2_mix SET quantity=77, share=0.77 WHERE item_no=3")
            self.db.execute("UPDATE op2_report SET revision=? WHERE report_id=1", ("b"*32,))
            self.db.commit()
            build(self.src, output, runtime_dir=runtime, publish_only=True)
            current = client.get("/api/catalog").json()
            self.assertNotEqual(current["dataset_id"], params["dataset"])
            latest = client.get("/api/raw", params={**params, "dataset": current["dataset_id"]})
            self.assertIn("77.00%", latest.text)
            filtered = dict(params, q="28.00%")
            rows = client.get("/api/raw", params=filtered).json()
            self.assertEqual(rows["total"], 1)
            self.assertEqual(rows["rows"][1][-1], "28.00%")
            csv = client.get("/api/export/csv", params=filtered).text
            self.assertIn("28.00%", csv)
            self.assertNotIn("77.00%", csv)
            for content in (client.get("/api/workbook", params=params).content,
                            base64.b64decode(offline["raw_blocks"][topic["workbook_key"]])):
                with closing(load_workbook(BytesIO(content))) as exported:
                    self.assertEqual(exported.sheetnames, [topic["sheets"][0]["name"]])
                    self.assertIn(tuple(rows["rows"][1]), list(exported.active.values))
            other = names.index(SALES_SUMMARY)
            self.assertNotIn("report_revision", files[other])
            self.assertEqual(client.get("/api/workbook", params=dict(params, file=other)).content,
                             summary.read_bytes())

    def test_incomplete_publication_never_reads_shadow_excel(self):
        (self.src / ORDER_FILES[0]).touch()
        self.db.execute("DELETE FROM op2_mix WHERE item_no=1")
        self.db.commit()
        with self.assertRaisesRegex(ValueError, "不完整"):
            WorkbookStore(self.src).load()
        self.db.execute("DELETE FROM op2_report WHERE report_id=1")
        self.db.commit()
        with self.assertRaises(SourceError):
            order_workbooks(self.src)

    def test_renamed_member_and_explicit_group_without_ampersand(self):
        self.db.execute("UPDATE op2_series SET name='原名' WHERE report_id=1")
        self.db.execute("UPDATE op2_report SET saved_at='2026-12-02 02:00:00.000' WHERE report_id=2")
        self.db.commit()
        store = WorkbookStore(self.src)
        self.addCleanup(store.close)
        store.load()
        self.assertEqual(store.items[0].workbook.worksheets[0].subject, "问界 M6 2026款")
        self.db.execute("UPDATE op2_series SET name='问界 合并车型 2026款',scope='combined',"
                        "subject_key='combined:example' WHERE report_id=1")
        self.db.execute("INSERT INTO op2_member VALUES(1,'gen:问界 M6 2026款','旧名'),(1,'gen:other','成员二')")
        self.db.commit()
        from modules.overview import _members
        fresh = WorkbookStore(self.src)
        self.addCleanup(fresh.close)
        fresh.load()
        self.assertEqual(_members(fresh, "问界 合并车型 2026款"), ["问界 M6 2026款","成员二"])

    def test_newer_contract_is_not_a_legacy_database(self):
        self.db.executescript("DROP VIEW op2_contract; CREATE VIEW op2_contract AS SELECT 3 major,0 minor;")
        with self.assertRaises(SourceError):
            source_signature(self.src)

    def test_brand_fee_paid_does_not_shadow_penetration_ranking(self):
        self.db.executescript("""
            CREATE TABLE op2_fee_rights(series_id,credit_fen,terms);
            CREATE TABLE op2_fee_band(series_id,band_no,band_kind,label);
            CREATE TABLE op2_fee_volume(series_id,period_no,band_no,basis,orders);
            CREATE TABLE op2_fee_item(series_id,item_no,category,label);
            CREATE TABLE op2_fee_rate(series_id,period_no,band_no,basis,item_no,rate);
            CREATE TABLE op2_fee_amount(series_id,period_no,version,sort_no,mean_option_yuan,mean_actual_yuan);
            CREATE TABLE op2_fee_rank(series_id,period_no,band_no,basis,position,label,rate,prices_fen_json);
            INSERT INTO op2_report VALUES(3, '鸿蒙智行选配金统计.xlsx', 'fee', '33333333333333333333333333333333',
                                          3, 3, 9, '2026-12-02 01:00:00.000', '2026-12-02 00:00:00');
            INSERT INTO op2_head VALUES('鸿蒙智行选配金统计.xlsx', 3);
            INSERT INTO op2_series VALUES
                (10, 3, 'brand:问界', 'brand', '问界', '问界', 0, NULL, 'month', 0),
                (11, 3, 'gen:问界 M5 2025款', 'generation', '问界 M5 2025款', '问界', 0, NULL, 'month', 1),
                (12, 3, 'gen:问界 M5 2025款', 'generation', '问界 M5 2025款', '问界', 0, NULL, 'all', 2);
            INSERT INTO op2_period VALUES
                (10, 1, '2026-11', '2026-11-01 00:00:00', '2026-12-01 00:00:00', 'observed'),
                (11, 1, '2026-11', '2026-11-01 00:00:00', '2026-12-01 00:00:00', 'observed'),
                (12, 1, 'total', '2026-11-01 00:00:00', '2026-12-01 00:00:00', 'observed');
            INSERT INTO op2_fee_rights VALUES(10, 600000, '权益'), (11, 600000, '权益');
            INSERT INTO op2_fee_band VALUES
                (10, 1, 'free', '免费'), (10, 2, 'total', '汇总'),
                (11, 1, 'free', '免费'), (11, 2, 'total', '汇总'),
                (12, 1, 'total', '总计');
            INSERT INTO op2_fee_volume VALUES
                (10, 1, 1, 'paid', 100), (10, 1, 2, 'paid', 200),
                (11, 1, 1, 'penetration', 50), (11, 1, 2, 'penetration', 100);
            INSERT INTO op2_fee_item VALUES
                (10, 1, '付费选配', '冷暖箱'),
                (11, 1, '外观选配', '曜石黑');
            INSERT INTO op2_fee_rate VALUES
                (10, 1, 2, 'paid', 1, 0.3),
                (11, 1, 2, 'penetration', 1, 0.4);
            INSERT INTO op2_fee_amount VALUES
                (10, 1, '', 0, 12000.0, 6000.0),
                (11, 1, '', 0, 12000.0, 6000.0);
            INSERT INTO op2_fee_rank VALUES
                (12, 1, 1, 'penetration', 1, '冷暖箱', 0.3, '[300000]');
        """)
        self.db.commit()
        store = WorkbookStore(self.src)
        self.addCleanup(store.close)
        store.load()
        titles = store.find("选配金统计").workbook.sheetnames
        self.assertNotIn("问界_选配渗透率", titles)
        self.assertIn("问界_付费选配占比", titles)
        self.assertIn("问界_选配渗透率排名", titles)
        from modules.option_fee import OptionFeeModule
        board = OptionFeeModule().build(store, Subject("b", "问界", "brand", "问界"))
        self.assertIsNotNone(board)

    def _seed_forecast_summary(self, *, note="测试说明", user_version=2, row_count_override=None):
        import json
        summary_db = forecast_summary_database_path(self.src)
        summary_db.parent.mkdir(parents=True, exist_ok=True)
        summary_db.unlink(missing_ok=True)
        with closing(sqlite3.connect(summary_db)) as conn:
            conn.execute(f"PRAGMA user_version={user_version}")
            conn.executescript("""
                DROP TABLE IF EXISTS _forecast_sheets;
                DROP TABLE IF EXISTS _forecast_edition;
                DROP TABLE IF EXISTS "说明与来源";
                DROP TABLE IF EXISTS "车型基本信息";
                CREATE TABLE _forecast_sheets (name TEXT PRIMARY KEY, headers TEXT, types TEXT, rows INTEGER);
                CREATE TABLE _forecast_edition (source_sha256 TEXT, signature TEXT, metadata TEXT, metadata_sha256 TEXT, contents_sha256 TEXT);
                CREATE TABLE "说明与来源" (_excel_row INTEGER PRIMARY KEY, _excel_types TEXT, "类型" TEXT, "内容" TEXT);
                CREATE TABLE "车型基本信息" (_excel_row INTEGER PRIMARY KEY, _excel_types TEXT, "代际名" TEXT, "启用" INTEGER, "上市日期" TEXT, "备注");
            """)
            conn.execute("INSERT INTO _forecast_sheets VALUES(?,?,?,?)",
                         ("说明与来源", json.dumps(["类型", "内容"], ensure_ascii=False), None, 2))
            conn.execute("INSERT INTO _forecast_sheets VALUES(?,?,?,?)",
                         ("车型基本信息", json.dumps(["代际名", "启用", "上市日期", "备注"], ensure_ascii=False), None,
                          3 if row_count_override is None else row_count_override))
            conn.execute('INSERT INTO "说明与来源" VALUES(?,?,?,?)', (2, None, "口径", note))
            conn.execute('INSERT INTO "车型基本信息" VALUES(?,?,?,?,?,?)',
                         (2, json.dumps({"1": "bool", "2": "datetime"}), "测试车型 A", 1, "2026-07-01T00:00:00", None))
            conn.execute('INSERT INTO "车型基本信息" VALUES(?,?,?,?,?,?)',
                         (3, json.dumps({"1": "bool", "2": "datetime"}), "测试车型 B", 0, "2026-07-01T14:30:00", 123.5))
            import hashlib
            records = []
            for entry in conn.execute("SELECT * FROM _forecast_sheets ORDER BY rowid"):
                records.append(entry)
                records.extend(conn.execute(f'SELECT * FROM "{entry[0]}" ORDER BY _excel_row'))
            payload = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in records)
            digest = hashlib.sha256(payload.encode()).hexdigest()
            conn.execute("INSERT INTO _forecast_edition VALUES(?,?,?,?,?)",
                         (None, "sig-1", "{}", "d" * 64, digest))
            self.summary_version = "fs2:" + digest
            conn.commit()
        return summary_db

    def test_sales_summary_sqlite_preferred_and_isolated(self):
        import base64
        from fastapi.testclient import TestClient
        from core.data_paths import SALES_SUMMARY
        from core.server import create_app
        from main import build

        summary_db = self._seed_forecast_summary()
        stale_xlsx = self.src / SALES_SUMMARY
        stale_xlsx.write_bytes(b"corrupt xlsx")

        chosen = {p.name: p for p in order_workbooks(self.src)}
        self.assertIsInstance(chosen[SALES_SUMMARY], PublishedReport)
        self.assertEqual(chosen[SALES_SUMMARY].database, summary_db)
        self.assertEqual(chosen[SALES_SUMMARY].version, self.summary_version)

        sig = source_signature(self.src)
        self.assertEqual(sig["database_versions"][SALES_SUMMARY], self.summary_version)
        frozen = self.root / "frozen"
        frozen.mkdir()
        copy_stable_inputs(self.src, frozen, sig)
        self.assertFalse(list(frozen.rglob("*.xlsx")))

        runtime = self.root / "runtime"
        output = self.root / "index.html"
        with patch("core.excel.load_workbook", side_effect=AssertionError("must not open xlsx")):
            offline, _ = build(self.src, self.root / "offline.html", static=True)
            build(self.src, output, runtime_dir=runtime, publish_only=True)

        self.assertNotIn("测试车型 A", [s["name"] for s in offline["subjects"]])
        self.assertNotIn("测试车型 B", [s["name"] for s in offline["subjects"]])

        with TestClient(create_app(runtime, self.root / "state"), base_url="http://localhost") as client:
            catalog_data = client.get("/api/catalog").json()
            files = catalog_data["raw_files"]
            self.assertEqual(files, offline["raw_files"])
            names = [f["name"] for f in files]
            self.assertIn(SALES_SUMMARY, names)
            idx = names.index(SALES_SUMMARY)
            entry = files[idx]
            self.assertEqual(entry["report_revision"], self.summary_version)
            self.assertEqual([s["name"] for s in entry["sheets"]], ["说明与来源", "车型基本信息"])

            params = {"dataset": catalog_data["dataset_id"], "file": idx, "sheet": 1}
            raw_data = client.get("/api/raw", params=params).json()
            self.assertEqual(raw_data["rows"][0], ["代际名", "启用", "上市日期", "备注"])
            self.assertEqual(raw_data["rows"][1], ["测试车型 A", "TRUE", "2026-07-01", ""])
            self.assertEqual(raw_data["rows"][2], ["测试车型 B", "FALSE", "2026-07-01 14:30:00", 123.5])

            csv_text = client.get("/api/export/csv", params=params).text
            self.assertIn("TRUE", csv_text)
            self.assertIn("2026-07-01 14:30:00", csv_text)

            for content in (
                client.get("/api/workbook", params={"dataset": params["dataset"], "file": idx}).content,
                base64.b64decode(offline["raw_blocks"][entry["workbook_key"]]),
            ):
                with closing(load_workbook(BytesIO(content))) as exported:
                    self.assertEqual(exported.sheetnames, ["说明与来源", "车型基本信息"])
                    self.assertEqual(list(exported["车型基本信息"].values)[1],
                                     ("测试车型 A", "TRUE", "2026-07-01", None))

        stale_xlsx.write_bytes(b"still ignored")
        self.assertEqual(refresh_key(sig), refresh_key(source_signature(self.src)))
        stale_xlsx.unlink()
        self.assertEqual(refresh_key(sig), refresh_key(source_signature(self.src)))

        frozen_inputs = order_workbooks(frozen, frozen=True, signature=sig)
        self._seed_forecast_summary(note="第二版")
        self.assertNotEqual(refresh_key(sig), refresh_key(source_signature(self.src)))
        with self.assertRaises(SalesSummaryRefreshing):
            verify_sales_summary(sig)
        with self.assertRaises(SourceError):
            WorkbookStore(frozen).load(paths=frozen_inputs)

    def test_summary_rejects_modified_values_even_with_unchanged_row_counts(self):
        db = self._seed_forecast_summary()
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute('UPDATE "车型基本信息" SET "备注"=77 WHERE _excel_row=3')
        with self.assertRaisesRegex(SourceError, "校验值"):
            WorkbookStore(self.src).load()

    def test_sales_summary_fallback_and_fail_closed(self):
        from core.data_paths import SALES_SUMMARY

        xlsx = self.src / SALES_SUMMARY
        xlsx.write_bytes(b"excel summary")
        summary_db = forecast_summary_database_path(self.src)
        self.assertFalse(summary_db.exists())

        auto_chosen = {p.name: p for p in order_workbooks(self.src)}
        self.assertEqual(auto_chosen[SALES_SUMMARY], xlsx)
        with patch.dict(os.environ, ORDER_SOURCE_MODE="database"), patch("core.order_source.resolve_files", return_value=[xlsx]):
            db_chosen = {p.name: p for p in order_workbooks(self.src)}
            self.assertNotIn(SALES_SUMMARY, db_chosen)

        self._seed_forecast_summary()
        with patch.dict(os.environ, ORDER_SOURCE_MODE="excel"), patch("sqlite3.connect", side_effect=AssertionError):
            excel_chosen = {p.name: p for p in order_workbooks(self.src)}
            self.assertEqual(excel_chosen[SALES_SUMMARY], xlsx)

        summary_db.write_bytes(b"broken")
        with self.assertRaises(SourceError):
            order_workbooks(self.src)

        self._seed_forecast_summary(user_version=1)
        with self.assertRaises(SourceError):
            order_workbooks(self.src)

        self._seed_forecast_summary(row_count_override=99)
        with self.assertRaises(SourceError):
            WorkbookStore(self.src).load()

    def test_workbook_bytes_handles_types_escaping_and_wide_sheets(self):
        long_title = "超长工作表标题" * 6
        row_values = [True, False, 42, 3.5, float("nan"), float("inf"),
                      "=SUM(1,2)", " 前后空格\r\n换行\t制表 ", 'a&b<c>"d"', "", None,
                      "双  空格", *range(20)]
        data = workbook_bytes([
            (long_title, [row_values]),
            (long_title.upper(), [["ok"]]),
            ("=name", [["=label"]]),
        ])
        with closing(load_workbook(BytesIO(data), data_only=False)) as book:
            self.assertEqual(len(book.sheetnames), 3)
            self.assertEqual(book.sheetnames[1], book.sheetnames[0][:29] + "_2")
            ws = book.worksheets[0]
            self.assertIs(ws["A1"].value, True)
            self.assertIs(ws["B1"].value, False)
            self.assertEqual(ws["C1"].value, 42)
            self.assertEqual(ws["D1"].value, 3.5)
            self.assertIsNone(ws["E1"].value)
            self.assertIsNone(ws["F1"].value)
            self.assertEqual(ws["G1"].value, "=SUM(1,2)")
            self.assertEqual(ws["G1"].data_type, "s")
            self.assertEqual(ws["H1"].value, " 前后空格\n换行\t制表 ")
            self.assertEqual(ws["I1"].value, 'a&b<c>"d"')
            self.assertIsNone(ws["J1"].value)
            self.assertIsNone(ws["K1"].value)
            self.assertEqual(ws["L1"].value, "双  空格")
            self.assertEqual(ws["AF1"].value, 19)
            self.assertEqual(book.worksheets[2]["A1"].data_type, "s")
            self.assertEqual(book.worksheets[2]["A1"].value, "=label")

    def test_dynamic_workbook_cache_and_head_short_circuit(self):
        from fastapi.testclient import TestClient
        from core.server import create_app
        from main import build

        runtime = self.root / "runtime"
        build(self.src, self.root / "index.html", runtime_dir=runtime, publish_only=True)
        with TestClient(create_app(runtime, self.root / "state"), base_url="http://localhost") as client:
            catalog_data = client.get("/api/catalog").json()
            dataset = catalog_data["dataset_id"]
            index = next(i for i, f in enumerate(catalog_data["raw_files"]) if f.get("report_revision"))
            cached_path = runtime / "datasets" / dataset / "workbooks" / f"{index}.xlsx"
            params = {"dataset": dataset, "file": index}

            with patch("core.report_export.workbook_bytes", side_effect=AssertionError("HEAD must not build")):
                head = client.head("/api/workbook", params=params)
                self.assertEqual(head.status_code, 200)
                self.assertFalse(cached_path.exists())

            first = client.get("/api/workbook", params=params)
            self.assertEqual(first.status_code, 200)
            self.assertTrue(cached_path.is_file())
            self.assertEqual(cached_path.read_bytes(), first.content)

            with patch("core.report_export.workbook_bytes", side_effect=AssertionError("cache miss")):
                second = client.get("/api/workbook", params=params)
                self.assertEqual(second.status_code, 200)
                self.assertEqual(second.content, first.content)

            cached_path.unlink()
            with patch("core.server.os.replace", side_effect=OSError("read-only")):
                readonly_resp = client.get("/api/workbook", params=params)
                self.assertEqual(readonly_resp.status_code, 200)
                self.assertEqual(readonly_resp.content, first.content)
                self.assertFalse(list(cached_path.parent.glob(".*.tmp")))
