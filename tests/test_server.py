from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
import mimetypes
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from core.server import SERVICE_FINGERPRINT, SnapshotStore, create_app, data_fingerprint


class OrderDashboardServerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.data = self.root / "runtime"
        self.web = self.root / "web"
        self.state = self.root / "state"
        (self.web / "assets").mkdir(parents=True)
        (self.web / "index.html").write_text("<html>订单看板</html>", encoding="utf-8")
        (self.web / "assets/app.js").write_text("window.loaded=true;", encoding="utf-8")
        self.write_snapshot("first", "old", b"first-workbook")
        self.set_current("first")
        self.app = create_app(self.data, self.state, web_dir=self.web)
        self.client = TestClient(self.app, base_url="http://localhost")
        self.addCleanup(self.client.close)

    def write_snapshot(self, dataset, marker, workbook):
        base = self.data / "datasets" / dataset
        for directory in ("boards", "raw", "workbooks", "charts"):
            (base / directory).mkdir(parents=True, exist_ok=True)
        catalog = {
            "subjects": [
                {"id": "group", "name": "鸿蒙智行", "type": "group", "parent": None, "modules": ["overview"]},
                {"id": "brand", "name": "问界", "type": "brand", "parent": "group", "modules": ["overview"]},
            ],
            "config": {},
            "raw_files": [{"name": "测试表.xlsx", "sheets": [{"name": "订单", "total_rows": 5}]}],
            "marker": marker,
            "chart_assets": {f"图表/{suffix}?": f"api/chart?dataset={dataset}&key={suffix}" for suffix in ("png", "jpg", "svg")},
        }
        (base / "catalog.json").write_text(json.dumps(catalog), encoding="utf-8")
        board = {"format": "shared-v1", "root": {"marker": marker}, "pool": []}
        key = hashlib.sha256(b"group|overview").hexdigest()
        (base / "boards" / (key + ".json.gz")).write_bytes(gzip.compress(json.dumps(board).encode()))
        rows = [["车型", "数量"], ["M7", 0], ["M9", 12], ["M7 旗舰", 25], ["引号,\"换行\n", None]]
        (base / "raw" / "0_0.json.gz").write_bytes(gzip.compress(json.dumps({"rows": rows}).encode()))
        (base / "workbooks" / "0.xlsx").write_bytes(workbook)
        for suffix in ("png", "jpg", "svg"):
            chart_key = hashlib.sha256(f"图表/{suffix}?".encode("utf-8")).hexdigest()
            (base / "charts" / f"{chart_key}.{suffix}").write_bytes((marker + "-" + suffix).encode("utf-8"))

    def set_current(self, dataset):
        (self.data / "current.json").write_text(json.dumps({"dataset_id": dataset}), encoding="utf-8")

    def test_catalog_is_small_and_health_identifies_instance(self):
        response = self.client.get("/api/catalog")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["dataset_id"], "first")
        self.assertNotIn("raw_blocks", response.json())
        self.assertEqual(response.headers["cache-control"], "no-store")
        health = self.client.get("/health").json()
        self.assertEqual(health["application"], "order-dashboard")
        self.assertEqual(health["data_fingerprint"], data_fingerprint(self.data))
        self.assertEqual(health["service_fingerprint"], SERVICE_FINGERPRINT)
        self.assertNotIn(str(self.data), json.dumps(health))

    def test_live_display_config_reuses_published_boards_and_generation_time(self):
        folder = self.data / "datasets" / "first"
        catalog_file = folder / "catalog.json"
        stored = json.loads(catalog_file.read_text(encoding="utf-8"))
        stored["meta"] = {"title": "原标题", "generated_at": "2026-11-27T10:20:30"}
        stored["config"] = {"module_order": ["overview", "raw"], "chart_render_mode": "original"}
        stored["subjects"][0]["modules"].append("raw")
        catalog_file.write_text(json.dumps(stored), encoding="utf-8")
        original_bytes = catalog_file.read_bytes()
        restored_module = hashlib.sha256(b"group|sku").hexdigest()
        (folder / "boards" / (restored_module + ".json.gz")).write_bytes(gzip.compress(b'{"marker":"sku"}'))

        config = {"title": "新标题", "module_order": ["sku", "overview", "raw"],
                  "module_labels": {"overview": "总览"}, "grain_labels": {"day": "按日"},
                  "chart_render_mode": "generated"}
        with patch("core.server.load_config", return_value=config):
            result = self.client.get("/api/catalog").json()
        self.assertEqual(result["dataset_id"], "first")
        self.assertEqual(result["meta"], {**stored["meta"], "title": "新标题"})
        self.assertEqual(result["config"], {**config, "chart_render_mode": "original"})
        self.assertEqual(result["subjects"][0]["modules"], ["sku", "overview", "raw"])
        self.assertEqual(result["subjects"][1]["modules"], ["overview"])
        params = {"dataset": "first", "subject": "group", "module": "sku"}
        self.assertEqual(self.client.get("/api/dashboard", params=params).json(), {"marker": "sku"})
        self.assertEqual(catalog_file.read_bytes(), original_bytes)
        self.assertEqual(self.app.state.snapshots.catalog()["meta"], stored["meta"])

    def test_running_service_fingerprint_does_not_reread_source(self):
        with patch.object(Path, "read_bytes", side_effect=AssertionError("health must not rehash source")):
            response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["service_fingerprint"], SERVICE_FINGERPRINT)

    def test_existing_dataset_requests_remain_consistent_after_publish(self):
        first = self.client.get("/api/catalog").json()["dataset_id"]
        self.write_snapshot("second", "new", b"second-workbook")
        self.set_current("second")
        self.assertEqual(self.client.get("/api/catalog").json()["marker"], "new")
        old_board = self.client.get("/api/dashboard", params={"dataset": first, "subject": "group", "module": "overview"})
        self.assertEqual(old_board.status_code, 200)
        self.assertEqual(old_board.json()["root"]["marker"], "old")
        self.assertEqual(old_board.headers["content-encoding"], "gzip")
        old_workbook = self.client.get("/api/workbook", params={"dataset": first, "file": 0})
        self.assertEqual(old_workbook.content, b"first-workbook")
        new_workbook = self.client.get("/api/workbook", params={"dataset": "second", "file": 0})
        self.assertEqual(new_workbook.content, b"second-workbook")

    def test_dashboard_honors_compression_negotiation(self):
        params = {"dataset": "first", "subject": "group", "module": "overview"}
        for encoding in ("identity", "gzip;q=0", "br, gzip;q=0"):
            response = self.client.get("/api/dashboard", params=params, headers={"Accept-Encoding": encoding})
            self.assertEqual(response.status_code, 200)
            self.assertNotIn("content-encoding", response.headers)
            self.assertEqual(response.json()["root"]["marker"], "old")
            self.assertEqual(response.headers["vary"], "Accept-Encoding")
        response = self.client.get("/api/dashboard", params=params, headers={"Accept-Encoding": "gzip"})
        self.assertEqual(response.headers["content-encoding"], "gzip")

    def test_chart_images_come_from_requested_snapshot_with_separate_web_dir(self):
        for suffix, media_type in (("png", "image/png"), ("jpg", "image/jpeg"), ("svg", "image/svg+xml")):
            params = {"dataset": "first", "key": f"图表/{suffix}?"}
            response = self.client.get("/api/chart", params=params)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.content, ("old-" + suffix).encode())
            self.assertTrue(response.headers["content-type"].startswith(media_type))
            self.assertEqual(self.client.head("/api/chart", params=params).status_code, 200)
            self.assertEqual(self.client.head("/api/chart", params=params).content, b"")
        self.write_snapshot("second", "new", b"new-workbook")
        self.set_current("second")
        params = {"dataset": "second", "key": "图表/png?"}
        self.assertEqual(self.client.get("/api/chart", params=params).content, b"new-png")
        self.assertEqual(self.client.get("/api/chart", params={**params, "dataset": "first"}).content, b"old-png")
        self.assertFalse(any(self.web.glob("assets/*.png")))

    def test_chart_endpoint_requires_declared_key_and_image_suffix(self):
        dataset = self.data / "datasets" / "first"
        undeclared = hashlib.sha256(b"undeclared").hexdigest()
        (dataset / "charts" / (undeclared + ".png")).write_bytes(b"private-image")
        for key in ("undeclared", "../../current.json", "absent"):
            self.assertEqual(self.client.get("/api/chart", params={"dataset": "first", "key": key}).status_code, 404)
        declared = hashlib.sha256("图表/png?".encode()).hexdigest()
        (dataset / "charts" / (declared + ".png")).unlink()
        (dataset / "charts" / (declared + ".js")).write_bytes(b"window.notPublic=true")
        self.assertEqual(self.client.get("/api/chart", params={"dataset": "first", "key": "图表/png?"}).status_code, 404)
        self.assertEqual(self.client.get("/api/chart", params={"dataset": "../escape", "key": "图表/png?"}).status_code, 422)

    def test_raw_search_and_pagination_preserve_header_and_zero(self):
        first = self.client.get("/api/raw", params={"dataset": "first", "q": "m7", "limit": 1}).json()
        self.assertEqual(first["rows"], [["车型", "数量"], ["M7", 0]])
        self.assertEqual(first["total"], 2)
        next_page = self.client.get("/api/raw", params={"dataset": "first", "q": " m7 ", "offset": 1, "limit": 1}).json()
        self.assertEqual(next_page["rows"], [["车型", "数量"], ["M7 旗舰", 25]])
        empty = self.client.get("/api/raw", params={"dataset": "first", "q": "missing"}).json()
        self.assertEqual(empty["rows"], [["车型", "数量"]])
        self.assertEqual(empty["total"], 0)

    def test_raw_filters_sort_before_pagination_and_export_the_same_rows(self):
        header = ["渠道", "版本", "地区", "数量"]
        source = [[("门店", "线上", "其他")[i % 3], "MAX" if i % 4 else "Pro",
                   "上海" if i % 5 else "南京", i] for i in range(600)]
        expected = [row for row in reversed(source) if row[0] != "其他" and row[1] == "MAX" and row[2] == "上海"]
        self.assertGreater(len(expected), 200)
        cached = [header, *source]
        params = {"dataset": "first", "q": " 上海 ", "filters": json.dumps([
            {"column": 0, "values": ["门店", "线上"]}, {"column": 1, "contains": " maX "},
        ]), "sort": 3, "direction": "desc", "offset": 200, "limit": 20}
        with patch.object(SnapshotStore, "rows", return_value=cached):
            page = self.client.get("/api/raw", params=params).json()
            self.assertEqual(page["total"], len(expected))
            self.assertEqual(page["rows"], [header, *expected[200:220]])
            response = self.client.get("/api/export/csv", params=params)
            result = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
            self.assertEqual(result, [header] + [list(map(str, row)) for row in expected])
            self.assertEqual(cached, [header, *source])
            self.assertEqual(self.client.get("/api/workbook", params=params).content, b"first-workbook")

    def test_raw_sort_display_values_is_stable_and_keeps_blanks_last(self):
        values = [None, "1,100.00", "50%", "1.5%", "0.50", "-2", 0,
                  "2026-10-01", "26/2/1", "2026年2月1日 09:01", "b", "A", "a", ""]
        header = ["序号", "混合列"]
        rows = [header] + [[i, text] for i, text in enumerate(values)] + [[14]]
        with patch.object(SnapshotStore, "rows", return_value=rows):
            for direction, expected in [
                ("asc", [5, 6, 3, 2, 4, 1, 8, 9, 7, 11, 12, 10, 0, 13, 14]),
                ("desc", [10, 11, 12, 7, 9, 8, 1, 2, 4, 3, 6, 5, 0, 13, 14]),
            ]:
                params = {"dataset": "first", "sort": 1, "direction": direction}
                page = self.client.get("/api/raw", params=params).json()
                self.assertEqual(page["rows"], [header] + [rows[i + 1] for i in expected])
            params = {"dataset": "first", "filters": json.dumps([{"column": 1, "values": ["", "0"]}])}
            page = self.client.get("/api/raw", params=params).json()
            self.assertEqual(page["rows"], [header, [0, None], [6, 0], [13, ""], [14]])

    def test_raw_column_options_ignore_self_and_search_all_matching_values(self):
        rows = [["地区", "车型"], ["上海", "M9"], ["上海", "M9"], ["上海", None], ["北京", "M8"]]
        rows.extend([["上海", f"M{i}"] for i in range(100, 315)])
        rules = [{"column": 0, "values": ["上海"]}, {"column": 1, "values": ["M9"]}]
        params = {"dataset": "first", "filters": json.dumps(rules), "facet": 1, "sort": 1, "offset": 2}
        with patch.object(SnapshotStore, "rows", return_value=rows):
            options = self.client.get("/api/raw", params=params).json()
            self.assertEqual(options["total"], 217)
            self.assertEqual(options["values"], ["M9", ""] + [f"M{i}" for i in range(100, 298)])
            params.update(term=" m31 ", q="4")
            self.assertEqual(self.client.get("/api/raw", params=params).json(), {"values": ["M314"], "total": 1})

    def test_invalid_raw_column_rules_are_rejected_before_csv_streaming(self):
        invalid = [{"sort": -1}, {"sort": 2}, {"direction": "other"}, {"filters": "not-json"}]
        invalid.extend({"filters": json.dumps(rule)} for rule in [
            {}, [None], [{"column": 3, "values": ["x"]}], [{"column": 1, "values": [123]}],
            [{"column": 0, "values": []}], [{"column": 0, "contains": " "}],
            [{"column": False, "contains": "a"}], [{"column": 0, "values": ["x"], "contains": "x"}],
            [{"column": 1, "contains": "x"}, {"column": 1, "values": ["a"]}],
        ])
        for route in ("/api/raw", "/api/export/csv"):
            for params in invalid:
                with self.subTest(route=route, params=params):
                    response = self.client.get(route, params={"dataset": "first", **params})
                    self.assertEqual(response.status_code, 422)
        self.assertEqual(self.client.get("/api/raw", params={"dataset": "first", "facet": 2}).status_code, 422)

    def test_raw_unfiltered_pages_use_row_offsets(self):
        header = [["车型", "数量"]]
        with patch("core.server.matching_rows", side_effect=AssertionError("unfiltered page scanned rows")):
            for offset, expected in ((0, [["M7", 0]]), (2, [["M7 旗舰", 25]]), (4, []), (99, [])):
                params = {"dataset": "first", "q": "　 ", "offset": offset, "limit": 1}
                with self.subTest(offset=offset):
                    result = self.client.get("/api/raw", params=params).json()
                    self.assertEqual(result["rows"], header + expected)
                    self.assertEqual(result["total"], 4)

    def test_raw_empty_sheets_preserve_any_header(self):
        for rows in ([], [["车型", "数量"]]):
            with self.subTest(rows=rows), patch.object(SnapshotStore, "rows", return_value=rows):
                result = self.client.get("/api/raw", params={"dataset": "first"}).json()
                self.assertEqual(result["rows"], rows)
                self.assertEqual(result["total"], 0)

    def test_csv_exports_every_match_and_quotes_cell_content(self):
        response = self.client.get("/api/export/csv", params={"dataset": "first", "q": "m7"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.content.startswith(b"\xef\xbb\xbf"))
        rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
        self.assertEqual(rows, [["车型", "数量"], ["M7", "0"], ["M7 旗舰", "25"]])
        complete = self.client.get("/api/export/csv", params={"dataset": "first"})
        full_rows = list(csv.reader(io.StringIO(complete.content.decode("utf-8-sig"))))
        self.assertEqual(full_rows[-1], ['引号,"换行\n', ""])
        self.assertIn("filename*=UTF-8''", response.headers["content-disposition"])

    def test_only_declared_files_and_modules_are_accessible(self):
        for params in (
            {"dataset": "first", "subject": "unknown", "module": "overview"},
            {"dataset": "first", "subject": "group", "module": "forecast"},
            {"dataset": "missing", "subject": "group", "module": "overview"},
        ):
            self.assertEqual(self.client.get("/api/dashboard", params=params).status_code, 404)
        for path in ("/api/raw", "/api/export/csv", "/api/workbook"):
            self.assertEqual(self.client.get(path, params={"dataset": "first", "file": 20}).status_code, 404)
        self.assertEqual(self.client.get("/api/raw", params={"dataset": "first", "sheet": 20}).status_code, 404)
        for path in ("/datasets/first/catalog.json", "/current.json", "/state/annotations.sqlite3", "/server.py"):
            self.assertEqual(self.client.get(path).status_code, 404)

    def test_invalid_indices_and_path_parameters_are_rejected(self):
        for params in (
            {"dataset": "../state"},
            {"dataset": r"..\state"},
            {"dataset": "first", "file": -1},
            {"dataset": "first", "sheet": -1},
            {"dataset": "first", "limit": 501},
            {"dataset": "first", "limit": 0},
            {"dataset": "first", "offset": -1},
        ):
            self.assertEqual(self.client.get("/api/raw", params=params).status_code, 422)
        self.assertEqual(self.client.get("/assets/%2e%2e/current.json").status_code, 404)

    def test_source_page_updates_css_without_publishing_a_new_dataset(self):
        import shutil
        from core.server import ROOT
        source = self.root / "source"
        templates = source / "templates"
        shutil.copytree(ROOT / "templates", templates)
        snapshot = self.data / "datasets" / "first" / "catalog.json"
        catalog = snapshot.read_bytes()
        pointer = (self.data / "current.json").read_bytes()
        # No-sync mode must keep serving data from its read-only location.
        with patch("core.server.ROOT", source):
            app = create_app(self.data, self.state)
            with TestClient(app, base_url="http://localhost") as client:
                first = client.get("/")
                self.assertEqual(first.status_code, 200)
                css = templates / "dashboard.css"
                css.write_bytes(css.read_bytes() + b"\n/* updated without importing Excel */")
                second = client.get("/index.html")
                self.assertEqual(second.status_code, 200)
                self.assertNotEqual(first.content, second.content)
                asset_name = hashlib.sha256(css.read_bytes()).hexdigest() + ".css"
                self.assertIn(asset_name, second.text)
                self.assertEqual(client.get("/assets/" + asset_name).content, css.read_bytes())
                self.assertEqual(client.get("/health").json()["dataset_id"], "first")
        self.assertFalse((self.data / "assets").exists())
        self.assertEqual(snapshot.read_bytes(), catalog)
        self.assertEqual((self.data / "current.json").read_bytes(), pointer)

    def test_frontend_aliases_assets_head_and_iframe_headers(self):
        for route in ("/", "/index.html", "/鸿蒙智行订单分析汇总.html"):
            self.assertIn("订单看板", self.client.get(route).text)
            response = self.client.head(route)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.content, b"")
            self.assertNotIn("x-frame-options", response.headers)
            self.assertNotIn("frame-ancestors", response.headers.get("content-security-policy", ""))
        self.assertEqual(self.client.get("/assets/app.js").text, "window.loaded=true;")
        (self.web / "assets/private.sqlite3").write_bytes(b"database")
        self.assertEqual(self.client.get("/assets/private.sqlite3").status_code, 404)
        for route in ("/health", "/api/health", "/api/catalog", "/api/raw?dataset=first",
                      "/api/export/csv?dataset=first", "/api/workbook?dataset=first",
                      "/api/dashboard?dataset=first&subject=group&module=overview"):
            self.assertEqual(self.client.head(route).status_code, 200)
            self.assertEqual(self.client.head(route).content, b"")

    def test_assets_ignore_incorrect_windows_mime_associations(self):
        expected = {"css": "text/css", "js": "text/javascript", "svg": "image/svg+xml",
                    "png": "image/png", "woff2": "font/woff2", "json": "application/json"}
        mimetypes.guess_type("app.css")  # Load any system mappings before overriding them.
        with patch.dict(mimetypes.types_map, {"." + ext: "text/plain" for ext in expected}):
            for ext, media_type in expected.items():
                with self.subTest(ext=ext):
                    self.assertEqual(mimetypes.guess_type("asset." + ext)[0], "text/plain")
                    name = "asset." + ext
                    (self.web / "assets" / name).write_bytes(b"fixture")
                    for method in (self.client.get, self.client.head):
                        response = method("/assets/" + name)
                        self.assertEqual(response.status_code, 200)
                        self.assertEqual(response.headers["content-type"].split(";")[0], media_type)
                        self.assertEqual(response.headers["x-content-type-options"], "nosniff")

    def test_missing_or_invalid_current_pointer_is_not_a_ready_service(self):
        self.set_current("../escape")
        self.assertEqual(self.client.get("/health").status_code, 503)
        (self.data / "current.json").unlink()
        self.assertEqual(self.client.get("/api/catalog").status_code, 503)

    def test_host_allowlist_rejects_unconfigured_hosts(self):
        self.assertEqual(self.client.get("/api/catalog", headers={"Host": "attacker.example"}).status_code, 400)
        configured = TestClient(
            create_app(self.data, self.state, web_dir=self.web, allowed_hosts=["portal.example"]),
            base_url="http://portal.example",
        )
        self.addCleanup(configured.close)
        self.assertEqual(configured.get("/api/catalog").status_code, 200)
        self.assertEqual(configured.get("/health", headers={"Host": "127.0.0.1"}).status_code, 200)

    def test_sheet_cache_is_bounded_and_keyed_by_dataset(self):
        store = SnapshotStore(self.data)
        first = store.rows("first", 0, 0)
        self.assertIs(store.rows("first", 0, 0), first)
        for index in range(6):
            self.write_snapshot("more" + str(index), str(index), b"workbook")
            store.rows("more" + str(index), 0, 0)
        self.assertLessEqual(store.rows.cache_info().currsize, 4)

    def test_catalog_json_error_has_safe_response(self):
        self.write_snapshot("invalid", "bad", b"workbook")
        (self.data / "datasets" / "invalid" / "catalog.json").write_text("{broken", encoding="utf-8")
        self.set_current("invalid")
        response = self.client.get("/api/catalog")
        self.assertEqual(response.status_code, 503)
        self.assertNotIn(str(self.data), response.text)


if __name__ == "__main__":
    unittest.main()
