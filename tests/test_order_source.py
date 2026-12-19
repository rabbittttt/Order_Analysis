"""Integration of the order-preprocess store with live and frozen inputs."""
import base64
import os
import sqlite3
from contextlib import closing
from datetime import date
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from openpyxl import Workbook, load_workbook

import main as generator
from core.data_paths import SALES_SUMMARY, SalesSummaryRefreshing, order_workbooks, verify_sales_summary
from core.excel import _coverage_date
from core.order_source import ORDER_FILES, SourceError, database_path
from core.sync import copy_stable_inputs, refresh_key, source_signature

# block and block_cell are intentionally empty. They omit narrow regions.
SCHEMA = """
CREATE TABLE run (run_id TEXT PRIMARY KEY, created_at TEXT);
CREATE TABLE run_file(run_id, file_id, file_name, run_key, source, saved_at, sheets, rows, cells,
                      PRIMARY KEY (run_id,file_id));
CREATE TABLE sheet(run_id, parent_key, sheet_key, ordinal, name, rows, cols, freeze, state);
CREATE TABLE cell(run_id, parent_key, sheet_key, row, col, number, number_format, data_type, text);
CREATE TABLE "merge"(run_id, parent_key, sheet_key, min_row, min_col, max_row, max_col);
CREATE TABLE block(run_id, parent_key, sheet_key, block_no, title, min_row, max_row, min_col,
                   max_col, row_count, col_count, row_starts);
CREATE TABLE block_cell(run_id, parent_key, sheet_key, block_no, row, col, number, number_format, text);
"""


class OrderSourceTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.source = self.root / "shared" / "订单汇总"
        env = patch.dict(os.environ, ORDER_SOURCE_MODE="auto", ORDER_PREPROCESS_DB="",
                         PLANHUB_APP_DATA_DIR=str(self.root / "cache"))
        env.start()
        self.addCleanup(env.stop)
        self.db = self.root / "database" / "order-preprocess" / "order-preprocess.sqlite3"
        self.assertEqual(database_path(self.source), self.db)
        self.db.parent.mkdir(parents=True)
        with closing(sqlite3.connect(self.db)) as conn:
            conn.executescript(SCHEMA)

    def insert(self, name, number, run="r1", day=1):
        stamp = f"2026-12-{day:02d} 12:34:56.001"
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("INSERT OR IGNORE INTO run VALUES (?,?)", (run, stamp))
            conn.execute("INSERT INTO run_file VALUES (?,?,?,?,?,?,2,3,2)",
                         (run, name, name, run, None, stamp))
            for ordinal, title, state in [(1, "汇总", "hidden"), (0, "鸿蒙智行", "visible")]:
                conn.execute("INSERT INTO sheet VALUES (?,?,?,?,?,3,4,'B2',?)",
                             (run, name, title, ordinal, title, state))
            conn.execute("""INSERT INTO "merge" VALUES (?,?,'鸿蒙智行',1,1,1,2)""", (run, name))
            conn.executemany("INSERT INTO cell VALUES (?,?,'鸿蒙智行',?,?,?,?,?,?)", [
                (run, name, 1, 1, None, "General", "s", "指标"),
                (run, name, 2, 1, None, "General", "s", "26/12/1"),
                (run, name, 2, 2, number, "0.0%", "n", None),
                (run, name, 2, 3, 0.456, "0%", "n", None),
                (run, name, 2, 4, None, "General", "f", "=1+1"),
                (run, name, 3, 1, None, "General", "s", "26-12-01 00:00"),
            ])

    def local(self, name):
        self.source.mkdir(parents=True, exist_ok=True)
        path = self.source / name
        wb = Workbook()
        wb.active.title = "鸿蒙智行"
        wb.active["A1"] = "Excel"
        wb.save(path)
        return path

    def test_auto_selects_latest_per_filename_keeps_excel_and_history(self):
        a, b, c = ORDER_FILES[:3]
        history = a[:-5] + "_2021-2025.xlsx"
        shadowed = self.local(a)
        original = shadowed.read_bytes()
        fallback = self.local(b)
        self.insert(a, 7.1, run="r9")
        self.insert(a, 28.2, day=3)
        self.insert(c, -81.2)
        self.insert(history, 12.5)
        paths = {p.name: p for p in order_workbooks(self.source)}
        self.assertEqual(paths[b], fallback)
        self.assertEqual(shadowed.read_bytes(), original)
        for name, ratio in [(a, .282), (c, -.812), (history, .125)]:
            book = load_workbook(paths[name], data_only=True)
            self.assertEqual(book.sheetnames, ["鸿蒙智行", "汇总"])
            self.assertEqual(book["汇总"].sheet_state, "hidden")
            sheet = book.active
            self.assertEqual(sheet.freeze_panes, "B2")
            self.assertIn("A1:B1", sheet.merged_cells)
            self.assertIsNone(sheet["B1"].value)
            self.assertAlmostEqual(sheet["B2"].value, ratio)
            self.assertEqual(sheet["C2"].value, .456)
            self.assertEqual(sheet["D2"].value, "=1+1")
            for addr in ("A2", "A3"):
                self.assertEqual(_coverage_date(sheet[addr]), date(2026, 12, 1))
            book.close()

    def test_strict_requires_current_files_and_accepts_db_without_excel_directory(self):
        os.environ["ORDER_SOURCE_MODE"] = "sqlite"
        for name in ORDER_FILES[:-1]:
            self.insert(name, 28.2)
        last = ORDER_FILES[-1]
        self.insert(last[:-5] + "_2021-2025.xlsx", 12.3)
        with self.assertRaisesRegex(SourceError, last):
            order_workbooks(self.source)
        self.insert(last, 23.4)
        self.assertEqual(len(order_workbooks(self.source)), 9)
        self.assertEqual(self.local(SALES_SUMMARY), next(
            p for p in order_workbooks(self.source) if p.name == SALES_SUMMARY))

    def test_excel_does_not_open_db_and_auto_rejects_unreadable_store(self):
        excel = self.local(ORDER_FILES[0])
        self.db.write_bytes(b"invalid db")
        with patch.dict(os.environ, ORDER_SOURCE_MODE="excel"), patch("sqlite3.connect") as connect:
            self.assertEqual(order_workbooks(self.source), [excel])
            connect.assert_not_called()
        with self.assertRaises(SourceError):
            order_workbooks(self.source)

    def test_worker_pins_inputs_and_refuses_publish_after_overwrite(self):
        name = ORDER_FILES[0]
        self.insert(name, 15.2)
        os.environ["ORDER_PREPROCESS_DB"] = str(self.db)
        before = source_signature(self.source)
        snapshot = self.root / "snapshot"
        snapshot.mkdir()
        copy_stable_inputs(self.source, snapshot, before)
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("UPDATE run_file SET saved_at='2026-12-02 00:00:00.000'")
            conn.execute("UPDATE cell SET number=22.4 WHERE col=2")
        after = source_signature(self.source)
        self.assertNotEqual(refresh_key(before), refresh_key(after))
        with self.assertRaises(SalesSummaryRefreshing):
            verify_sales_summary(before)
        with self.assertRaises(RuntimeError):
            copy_stable_inputs(self.source, snapshot, before)
        self.assertEqual(order_workbooks(snapshot, frozen=True), [snapshot / name])
        self.assertAlmostEqual(load_workbook(snapshot / name).active["B2"].value, .152)

    def test_static_download_is_resolved_workbook_not_shadowed_excel(self):
        name = ORDER_FILES[0]
        self.local(name)
        self.insert(name, 28.2)
        output = self.root / "dashboard.html"
        with patch.object(generator, "MODULES", []), patch("core.discovery.generation_records", return_value=[]), \
                patch.object(generator, "validate_manifest", return_value=[]):
            manifest, _ = generator.build(self.source, output, static=True)
        self.assertTrue(output.is_file())
        row = next(row for row in manifest["raw_files"] if row["name"] == name)
        content = base64.b64decode(manifest["raw_blocks"][row["workbook_key"]])
        self.assertAlmostEqual(load_workbook(BytesIO(content)).active["B2"].value, .282)

    def test_dynamic_download_and_failed_source_preserve_last_batch(self):
        name = ORDER_FILES[0]
        self.insert(name, 36.9)
        output = self.root / "dashboard.html"
        runtime = output.parent / "runtime"
        with patch.object(generator, "MODULES", []), patch("core.discovery.generation_records", return_value=[]), \
                patch.object(generator, "validate_manifest", return_value=[]):
            generator.build(self.source, output, publish_only=True)
        current = (runtime / "current.json").read_bytes()
        download, = (runtime / "datasets").glob("*/workbooks/*.xlsx")
        self.assertAlmostEqual(load_workbook(download).active["B2"].value, .369)
        self.db.write_bytes(b"invalid db")
        with self.assertRaises(SourceError):
            generator.build(self.source, output, publish_only=True)
        self.assertEqual(current, (runtime / "current.json").read_bytes())
        self.assertTrue(download.is_file())
