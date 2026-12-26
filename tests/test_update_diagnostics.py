import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from fastapi.testclient import TestClient
from core.server import create_app
from core.sync import BATCH_WORKBOOKS


class DiagnosticsTest(unittest.TestCase):
    def test_compares_visible_batch_and_published_file_timestamp(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "inputs"
            source.mkdir()
            book = source / BATCH_WORKBOOKS[0]
            book.touch()
            stamp = book.stat().st_mtime_ns
            runtime = root / "runtime"
            batch = runtime / "datasets" / "new"
            batch.mkdir(parents=True)
            baseline = {"directory": str(source), "files": [[book.name, 0, stamp, stamp]]}
            (batch / "catalog.json").write_text(json.dumps({"source_signature": baseline}))
            (runtime / "current.json").write_text('{"dataset_id":"new"}')
            # No lifespan context: the test samples read-only diagnostics, without starting a worker.
            client = TestClient(create_app(runtime, root / "state", input_dir=source), base_url="http://localhost")
            self.addCleanup(client.close)
            def sample():
                return client.get("/api/diagnostics", params={"page_dataset":"old"}).json()
            report = sample()
            self.assertFalse(report["page_is_current"])
            self.assertTrue(report["published_input_matches"])
            self.assertEqual(len(report["watched_files"]), len(BATCH_WORKBOOKS))
            self.assertFalse(report["watched_files"][0]["changed"])
            os.utime(book, ns=(stamp, stamp + 2_000_000_000))
            self.assertTrue(sample()["watched_files"][0]["changed"])
            part = source / "鸿蒙智行锁单选配比例分析_2025.xlsx"
            part.touch()
            entry = next(row for row in sample()["watched_files"] if row["name"] == part.name)
            self.assertTrue(entry["changed"])
            self.assertEqual(entry["current_mtime_ns"], str(part.stat().st_mtime_ns))

    def test_reports_campaign_edition_change_in_diagnostics(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "inputs"
            source.mkdir()
            runtime = root / "runtime"
            batch = runtime / "datasets" / "new"
            batch.mkdir(parents=True)
            pinned = source / "小订首销发布.json"
            pinned.write_text(json.dumps({"schemaVersion": 1, "revision": 1}), encoding="utf-8")
            from core.model_identity import campaign_edition
            first = list(campaign_edition(source).signature())
            baseline = {"directory": str(source), "files": [], "campaign": first}
            (batch / "catalog.json").write_text(json.dumps({"source_signature": baseline}))
            (runtime / "current.json").write_text('{"dataset_id":"new"}')
            client = TestClient(create_app(runtime, root / "state", input_dir=source), base_url="http://localhost")
            self.addCleanup(client.close)
            self.assertFalse(client.get("/api/diagnostics").json()["campaign"]["changed"])
            pinned.write_text(json.dumps({"schemaVersion": 1, "revision": 2}), encoding="utf-8")
            report = client.get("/api/diagnostics").json()["campaign"]
            self.assertTrue(report["changed"])
            self.assertEqual(report["published"], first)
            self.assertNotEqual(report["current"], first)
