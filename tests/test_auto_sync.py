from __future__ import annotations
import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from core.sync import BATCH_WORKBOOKS, calculation_revision, AutoSync, BuildLock, RefreshSchedule, copy_stable_inputs, source_signature, published_signature, run_worker
from core.server import create_app


def setUpModule():
    # These fixtures create workbooks only. Keep the application default independent.
    from unittest import enterModuleContext
    from unittest.mock import patch
    enterModuleContext(patch.dict("os.environ", ORDER_SOURCE_MODE="excel"))


class AutoSyncTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / 'input'
        self.source.mkdir()
        self.books = [self.source / name for name in BATCH_WORKBOOKS]
        for book in self.books:
            book.write_bytes(b'first')
        self.book = self.books[0]
        self.runtime = self.root / 'runtime'

    def test_verified_legacy_upgrade_keeps_batch_until_inputs_or_rules_change(self):
        original = source_signature(self.source)
        legacy = dict(original, calculation_revision="e8fca40d73623efd5dcb5d4ac530d8f3cb1b2ed0aaa40696227156559d669abc")
        equivalent = dict(original, calculation_revision="data-v2:a42880c28cc0cb737ade5eacf88c0449d871ef54a20da55b17064ebeb1269d64")
        schedule = RefreshSchedule()
        self.assertEqual(schedule.observe(equivalent, legacy, 0), (False, 60))
        for before, after in (
            (legacy, dict(equivalent, calculation_revision="data-v2:changed")),
            (dict(legacy, calculation_revision="unknown-release"), equivalent),
            (legacy, dict(equivalent, campaign=[42, "new-publication"])),
        ):
            self.assertEqual(RefreshSchedule().observe(after, before, 0), (False, 60))

    def test_each_watched_mtime_alone_triggers_after_stability(self):
        old = source_signature(self.source)
        for row in old["files"]:
            with self.subTest(name=row[0]):
                rows = [list(item) for item in old["files"]]
                next(item for item in rows if item[0] == row[0])[2] += 1
                new = {**old, "files": rows}
                schedule = RefreshSchedule()
                self.assertEqual(schedule.observe(new, old, 0), (False, 60))
                self.assertEqual(schedule.observe(new, old, 59), (False, 1))
                self.assertEqual(schedule.observe(new, old, 60), (True, 0))
                self.assertEqual(schedule.observe(new, new, 61), (False, 60))

    def test_split_option_workbooks_trigger_refresh_and_merge_from_snapshot(self):
        from openpyxl import Workbook
        from core.excel import WorkbookStore, parse_metric_sheet
        from core.sync import watched_workbook

        original = source_signature(self.source)
        first = self.source / '鸿蒙智行大定选配比例分析_2025.xlsx'
        second = self.source / '鸿蒙智行大定选配比例分析_2026.xlsx'
        def write(path, period, value):
            book = Workbook()
            sheet = book.active
            sheet.title = '问界 M9 2026款by天'
            sheet.append(['指标', '统计类型', '分类', period])
            sheet.append(['净大定', '数量', '数量', value])
            book.save(path)
            book.close()
        write(first, '2025-12-31', 14)
        write(second, '2026-01-01', 25)
        added = source_signature(self.source)
        stamp = second.stat().st_mtime_ns + 2_000_000_000
        os.utime(second, ns=(stamp, stamp))
        edited = source_signature(self.source)
        snapshot = self.root / 'snapshot'
        snapshot.mkdir()
        copy_stable_inputs(self.source, snapshot, edited)
        store = WorkbookStore(snapshot)
        store.load(exclude_names=BATCH_WORKBOOKS)
        try:
            _, sheet = store.find_subject_sheet('大定选配比例', '问界 M9 2026款', 'day')
            values = {p: row['metrics']['留存大定'] for p, row in parse_metric_sheet(sheet).items()}
            self.assertEqual(values, {'2025-12-31': 14, '2026-01-01': 25})
        finally:
            store.close()
        second.unlink()
        removed = source_signature(self.source)
        for old, new in ((original, added), (added, edited), (edited, removed)):
            schedule = RefreshSchedule()
            self.assertEqual(schedule.observe(new, old, 0), (False, 60))
            self.assertEqual(schedule.observe(new, old, 60), (True, 0))
        self.assertTrue(watched_workbook('大定选配比例分析2022.xlsx'))
        self.assertFalse(watched_workbook('鸿蒙智行销量数据汇总_2025.xlsx'))
        self.assertFalse(watched_workbook('~$鸿蒙智行大定选配比例分析_2025.xlsx'))

    def test_stage_workbook_edit_waits_for_next_order_batch(self):
        stage = self.source / '小订及首销数据整理.xlsx'
        stage.write_bytes(b'previous')
        published = source_signature(self.source)
        stage.write_bytes(b'updated stage dates')
        stamp = stage.stat().st_mtime_ns + 2_000_000_000
        os.utime(stage, ns=(stamp, stamp))
        schedule = RefreshSchedule()
        self.assertEqual(schedule.observe(source_signature(self.source), published, 0), (False, 60))

        rhythm = self.source / '鸿蒙智行首销期订单节奏.xlsx'
        stamp = rhythm.stat().st_mtime_ns + 2_000_000_000
        os.utime(rhythm, ns=(stamp, stamp))
        current = source_signature(self.source)
        self.assertEqual(schedule.observe(current, published, 60), (False, 60))
        self.assertEqual(schedule.observe(current, published, 120), (True, 0))
        snapshot = self.root / 'snapshot'
        snapshot.mkdir()
        copy_stable_inputs(self.source, snapshot, current)
        self.assertEqual((snapshot / stage.name).read_bytes(), b'updated stage dates')

    def test_stale_marker_and_absent_peer_do_not_block_resaved_file(self):
        self.books[-1].unlink()
        marker = self.source / "orders.ready"
        marker.touch()
        os.utime(marker, (1, 1))
        old = source_signature(self.source)
        old["ready"] = [0, 1, 1]  # Previously published catalog.
        schedule = RefreshSchedule()
        (self.source / "临时备份.xlsx").write_bytes(b"other")
        self.assertEqual(schedule.observe(source_signature(self.source), old, 0), (False, 60))
        stamp = self.book.stat().st_mtime_ns
        os.utime(self.book, ns=(stamp, stamp + 2_000_000_000))
        new = source_signature(self.source)
        self.assertEqual(schedule.observe(new, old, 60), (False, 60))
        os.utime(self.book, ns=(stamp, stamp + 4_000_000_000))
        new = source_signature(self.source)
        self.assertEqual(schedule.observe(new, old, 120), (False, 60))
        self.assertEqual(schedule.observe(new, old, 180), (True, 0))

    def test_checks_only_metadata_and_detects_add_edit_delete(self):
        read_bytes = Path.read_bytes
        def read_program_only(path):
            self.assertFalse(path.is_relative_to(self.source), 'must not read Excel')
            return read_bytes(path)
        with patch.object(Path, 'read_bytes', autospec=True, side_effect=read_program_only):
            before = source_signature(self.source)
            (self.source / '~$orders.xlsx').write_text('lock')
            self.assertEqual(source_signature(self.source), before)
            summary = self.source / '鸿蒙智行销量数据汇总.xlsx'
            stamp = summary.stat().st_mtime_ns + 2_000_000_000
            os.utime(summary, ns=(stamp, stamp))
            current = source_signature(self.source)
            self.assertNotEqual(current, before)
            schedule = RefreshSchedule()
            self.assertEqual(schedule.observe(current, before, 0), (False, 60))
            self.assertEqual(schedule.observe(current, before, 60), (True, 0))
            self.assertEqual(schedule.observe(current, current, 61), (False, 60))
            before = current
            (self.source / 'extra.xlsx').write_text('new')
            self.assertNotEqual(source_signature(self.source), before)
            (self.source / 'extra.xlsx').unlink()
            self.assertEqual(source_signature(self.source), before)
            self.book.write_text('changed content')
            self.assertNotEqual(source_signature(self.source), before)

    def test_refreshing_files_neither_trigger_nor_delay_an_order_update(self):
        from core.sync import watched_workbook
        baseline = source_signature(self.source)
        marker = self.source / '.鸿蒙智行销量数据汇总.1234.refreshing.xlsx'
        staging = self.source / '鸿蒙智行大定选配比例分析_2026.REFRESHING.XLSX'
        for path in (marker, staging, self.source / '鸿蒙智行销量数据汇总.xlsx.refreshing'):
            path.write_bytes(b'partial')
            self.assertFalse(watched_workbook(path.name))
        self.assertEqual(source_signature(self.source), baseline)
        stamp = self.book.stat().st_mtime_ns + 2_000_000_000
        os.utime(self.book, ns=(stamp, stamp))
        expected = source_signature(self.source)
        sync = AutoSync(self.source, self.runtime)
        phases = []
        delays = []
        def wait(delay):
            delays.append(delay)
            phases.append((sync.phase, sync.error))
            if len(delays) == 2:
                marker.write_bytes(b'still writing')
                staging.unlink()
            return len(delays) == 3
        with patch.object(sync.stop_event, 'wait', side_effect=wait), \
             patch('core.sync.published_signature', return_value=baseline), \
             patch('core.sync.time.monotonic', side_effect=[0, 60]), \
             patch.object(sync, '_build', return_value=True) as build:
            sync._loop()
        self.assertEqual(delays, [0, 60, 0])
        self.assertEqual(phases[1:], [('waiting', None), ('idle', None)])
        build.assert_called_once_with(expected)
        self.assertEqual(marker.read_bytes(), b'still writing')

    def test_refresh_marker_created_during_copy_is_ignored(self):
        expected = source_signature(self.source)
        target = self.root / 'snapshot'
        target.mkdir()
        original = shutil.copy2
        def start_refresh(src, dst):
            (self.source / '鸿蒙智行销量数据汇总.xlsx.refreshing').touch()
            return original(src, dst)
        with patch('core.sync.shutil.copy2', side_effect=start_refresh):
            copy_stable_inputs(self.source, target, expected)
        self.assertEqual((target / '鸿蒙智行销量数据汇总.xlsx').read_bytes(), b'first')
        self.assertFalse(any('refreshing' in path.name for path in target.iterdir()))

    def test_copy_uses_original_bytes_and_rejects_concurrent_edit(self):
        expected = source_signature(self.source)
        destination = self.root / 'snapshot'
        destination.mkdir()
        copy_stable_inputs(self.source, destination, expected)
        self.assertEqual((destination / self.book.name).read_bytes(), b'first')
        original_copy = shutil.copy2
        def changing_copy(src, dst):
            original_copy(src, dst)
            if src == self.book:
                self.book.write_bytes(b'changed while copying')
        with patch('core.sync.shutil.copy2', side_effect=changing_copy):
            with self.assertRaisesRegex(RuntimeError, '复制期间'):
                copy_stable_inputs(self.source, destination, expected)

    def test_lock_excludes_other_builds_and_recovers_on_release(self):
        with BuildLock(self.runtime):
            with self.assertRaisesRegex(RuntimeError, '正在运行'):
                with BuildLock(self.runtime):
                    self.fail('second builder acquired lock')
        with BuildLock(self.runtime):
            pass

    def test_startup_reclaims_only_abandoned_snapshots_after_acquiring_build_lock(self):
        from core.sync import PINNED_CAMPAIGN
        snapshot = self.root / ".order-input-_umns8zr"
        snapshot.mkdir()
        (snapshot / self.book.name).write_bytes(b"copy")
        (snapshot / PINNED_CAMPAIGN).write_bytes(b"pinned")
        empty = self.root / ".order-input-1234abcd"
        empty.mkdir()
        keep = []
        for name, extra in [(".order-input-abcdefgh", "notes.xlsx"), (".order-input-12345678", "subdir"),
                            (".order-input-backup", "notes.txt"), ("datasets", "current.json")]:
            folder = self.root / name
            folder.mkdir()
            copied = folder / self.book.name
            copied.write_bytes(b"keep")
            keep.append(copied)
            if extra == "subdir":
                (folder / extra).mkdir()
            else:
                (folder / extra).touch()

        def restart():
            service = AutoSync(self.source, self.runtime)
            with patch.object(service.stop_event, "wait", return_value=True):
                service.start()
                service.stop()

        with BuildLock(self.runtime):
            restart()
            self.assertTrue((snapshot / self.book.name).exists())
        restart()
        self.assertFalse(snapshot.exists())
        self.assertFalse(empty.exists())
        self.assertTrue(all(path.read_bytes() == b"keep" for path in keep))
        self.assertEqual(self.book.read_bytes(), b"first")

    def test_cleanup_failure_does_not_block_worker_and_retries_on_next_build(self):
        folder = self.root / ".order-input-abcdefgh"
        folder.mkdir()
        copy = folder / self.book.name
        copy.write_bytes(b"copy")
        expected = source_signature(self.source)
        with patch("core.sync.published_signature", return_value=expected):
            with patch.object(Path, "unlink", side_effect=PermissionError("busy")), self.assertLogs("core.sync", "WARNING"):
                run_worker(self.source, self.runtime, expected)
            self.assertTrue(copy.exists())
            run_worker(self.source, self.runtime, expected)
            self.assertFalse(folder.exists())

    def test_snapshot_cleanup_skips_windows_reparse_points(self):
        from types import SimpleNamespace
        import stat
        folder = self.root / ".order-input-abc12345"
        folder.mkdir()
        copy = folder / self.book.name
        copy.write_bytes(b"keep")
        expected = source_signature(self.source)
        lstat = Path.lstat
        for linked in (copy, folder):
            def fake_lstat(path):
                if path == linked:
                    return SimpleNamespace(st_mode=lstat(path).st_mode,
                                           st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
                return lstat(path)
            with patch.object(Path, "lstat", fake_lstat), patch("core.sync.published_signature", return_value=expected):
                run_worker(self.source, self.runtime, expected)
            self.assertEqual(copy.read_bytes(), b"keep")

    def test_snapshot_cleanup_preserves_source_and_separately_locked_runtime(self):
        source = self.root / ".order-input-abcdefgh"
        source.mkdir()
        original = source / self.book.name
        original.write_bytes(b"source")
        sibling = self.root / ".order-input-00000000"
        sibling.mkdir()
        expected = source_signature(source)
        with patch("core.sync.published_signature", return_value=expected):
            run_worker(source, self.root / "other", expected)
            self.assertTrue(sibling.exists())
            run_worker(source, self.runtime, expected)
        self.assertFalse(sibling.exists())
        self.assertEqual(original.read_bytes(), b"source")

    def test_rejected_manual_build_does_not_remove_active_worker_cache(self):
        import main
        from types import SimpleNamespace
        args = SimpleNamespace(input=self.source, output=self.root / 'dashboard.html', debug=False)
        with patch('main.parse_args', return_value=args), patch('main.configure_runtime'), \
             patch('core.sync.BuildLock', side_effect=RuntimeError('busy')), \
             patch('main.cleanup_input_cache') as cleanup, patch('main.LOGGER'):
            self.assertEqual(main.main(), 1)
            cleanup.assert_not_called()

    def test_manual_generation_releases_lock_while_waiting_for_sales_refresh(self):
        import main
        from core.data_paths import SalesSummaryRefreshing
        from types import SimpleNamespace
        args = SimpleNamespace(input=self.source, output=self.root / 'dashboard.html', debug=False,
                               static=True, no_open=True, check=False)
        def finish_refresh(_seconds):
            with BuildLock(self.runtime):
                pass
        with patch('main.parse_args', return_value=args), patch('main.configure_runtime'), \
             patch('main.reuse_dashboard_data', side_effect=[SalesSummaryRefreshing('refreshing'), True]) as reuse, \
             patch('main.sleep', side_effect=finish_refresh) as sleep, patch('main.LOGGER'), \
             patch.dict(main.DIAGNOSTIC_COUNTS, {'ERROR': 0}):
            self.assertEqual(main.main(), 0)
        self.assertEqual(reuse.call_count, 2)
        sleep.assert_called_once_with(60)

    def test_failed_worker_keeps_previous_pointer(self):
        self.runtime.mkdir()
        pointer = self.runtime / 'current.json'
        pointer.write_text('{"dataset_id":"old"}')
        expected = source_signature(self.source)
        with patch.dict(os.environ), patch('main.configure_runtime'), patch('main.build', side_effect=RuntimeError('bad data')):
            with self.assertRaisesRegex(RuntimeError, 'bad data'):
                run_worker(self.source, self.runtime, expected)
        self.assertEqual(pointer.read_text(), '{"dataset_id":"old"}')
        self.assertFalse(list(self.root.glob('.order-input-*')))

    def test_service_without_dataset_starts_and_reports_pending(self):
        app = create_app(self.runtime, self.root / 'state', input_dir=self.source,
                         check_seconds=300, stable_seconds=60)
        with patch.object(AutoSync, '_build', autospec=True,
                          side_effect=lambda sync, *_: (sync.stop_event.wait(), False)[1]):
            with TestClient(app, base_url='http://localhost') as client:
                self.assertEqual(client.get('/').status_code, 200)
                self.assertEqual(client.get('/health').status_code, 200)
                status = client.get('/api/sync').json()
                self.assertIsNone(status['dataset_id'])
                self.assertEqual(status['check_seconds'], 300)
                self.assertEqual(status['stable_seconds'], 60)
                self.assertNotIn(str(self.source), json.dumps(status))
                self.assertEqual(client.get('/api/catalog').status_code, 503)

    def test_signature_is_internal_and_restart_skips_unchanged_input(self):
        expected = source_signature(self.source)
        batch = self.runtime / 'datasets' / 'old'
        batch.mkdir(parents=True)
        (batch / 'catalog.json').write_text(json.dumps({'source_signature':expected, 'subjects':[]}), encoding='utf-8')
        (self.runtime / 'current.json').write_text('{"dataset_id":"old"}')
        self.assertEqual(published_signature(self.runtime), expected)
        app = create_app(self.runtime, self.root / 'state', input_dir=self.source)
        with patch.object(AutoSync, '_build', side_effect=AssertionError('unchanged must not build')) as build:
            with TestClient(app, base_url='http://localhost') as client:
                deadline = time.monotonic() + 3
                while app.state.sync.checked_at is None and time.monotonic() < deadline:
                    time.sleep(.01)
                self.assertEqual(client.get('/api/sync').json()['phase'], 'idle')
                self.assertNotIn('source_signature', client.get('/api/catalog').json())
                build.assert_not_called()

    def test_cold_start_builds_immediately_without_waiting_for_stability(self):
        sig1 = source_signature(self.source)
        schedule = RefreshSchedule()
        self.assertEqual(schedule.observe(sig1, None, 0), (True, 0))
        stamp = self.book.stat().st_mtime_ns + 2_000_000_000
        os.utime(self.book, ns=(stamp, stamp))
        sig2 = source_signature(self.source)
        self.assertEqual(schedule.observe(sig2, sig1, 0), (False, 60))
        self.assertEqual(schedule.observe(sig2, sig1, 60), (True, 0))

        os.utime(self.book, ns=(stamp - 2_000_000_000, stamp - 2_000_000_000))
        sig1 = source_signature(self.source)
        sync = AutoSync(self.source, self.runtime)
        published = [None]
        delays = []
        built = []
        def build(sig):
            built.append(sig)
            published[0] = sig
            if len(built) == 1:
                os.utime(self.book, ns=(stamp, stamp))
            return True
        def wait(delay):
            delays.append(delay)
            return len(built) == 2
        with patch.object(sync.stop_event, 'wait', side_effect=wait), \
             patch('core.sync.published_signature', side_effect=lambda _: published[0]), \
             patch('core.sync.time.monotonic', side_effect=[0, 10, 70]), \
             patch.object(sync, '_build', side_effect=build):
            sync._loop()
        self.assertEqual(delays, [0, 0, 60, 0])
        self.assertEqual(built, [sig1, source_signature(self.source)])

    def test_shutdown_interrupts_long_wait(self):
        sync = AutoSync(self.source, self.runtime)
        start = time.monotonic()
        with patch('core.sync.published_signature', return_value=source_signature(self.source)):
            sync.start()
            sync.stop()
        self.assertLess(time.monotonic() - start, 2)

    def test_scheduler_coalesces_changes_after_long_build(self):
        sync = AutoSync(self.source, self.runtime, check_seconds=.05, stable_seconds=.02)
        published = [None]
        calls = []
        def build(signature):
            calls.append(signature)
            if len(calls) == 1:
                for book in self.books:
                    book.write_bytes(b'second')
                self.book.write_bytes(b'latest')
                time.sleep(.1)  # longer than both configured intervals
            published[0] = signature
            if len(calls) == 2:
                sync.stop_event.set()
            return True
        with patch.object(sync, '_build', side_effect=build), patch('core.sync.published_signature', side_effect=lambda _:published[0]):
            sync.start()
            sync.thread.join(timeout=3)
            sync.stop()
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[-1], source_signature(self.source))


class CalculationRevisionTests(unittest.TestCase):
    def test_calculation_revision_only_tracks_dataset_inputs(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "source"
            root.mkdir()
            business = ("main.py", "requirements.txt", "core/excel.py", "core/renderer.py", "modules/a.py")
            display = ("server.py", "core/server.py", "core/web_shell.py", "templates/dashboard.js",
                       "templates/dashboard.html", "templates/dashboard.css", "templates/brand-logo.png",
                       "templates/trend_annotations.js", "output_file/data.json")
            for name in (*business, *display):
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"v1")
            (root / "config.json").write_text('{"chart_render_mode":"generated"}', encoding="utf-8")
            original = calculation_revision(root)
            moved = Path(folder) / "moved"
            shutil.copytree(root, moved)
            self.assertEqual(calculation_revision(moved), original)

            for name in display:
                with self.subTest(name=name):
                    (moved / name).write_bytes(b"v2")
                    self.assertEqual(calculation_revision(moved), original)
            config = {"title": "changed", "module_order": ["raw"], "grain_labels": {"day": "D"},
                      "module_labels": {"raw": "R"}, "chart_render_mode": "generated"}
            config_file = moved / "config.json"
            config_file.write_text("// comment\n" + json.dumps(config, indent=2), encoding="utf-8")
            self.assertEqual(calculation_revision(moved), original)
            for name in business:
                with self.subTest(name=name):
                    (moved / name).write_bytes(b"v2")
                    self.assertNotEqual(calculation_revision(moved), original)
                    (moved / name).write_bytes(b"v1")
            for overrides in ({"chart_render_mode": "original"}, {"future_dataset_rule": 1}):
                with self.subTest(overrides=overrides):
                    config_file.write_text(json.dumps({**config, **overrides}), encoding="utf-8")
                    self.assertNotEqual(calculation_revision(moved), original)

    def test_code_only_upgrade_refreshes_existing_batch(self):
        old = {"directory": "inputs", "files": [], "calculation_revision": "old"}
        new = {**old, "calculation_revision": "new"}
        schedule = RefreshSchedule()
        self.assertEqual(schedule.observe(new, old, 0), (False, 60))
        self.assertEqual(schedule.observe(new, old, 60), (True, 0))
