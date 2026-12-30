"""Serialize background refreshes. HTTP requests never have to parse input workbooks."""
from __future__ import annotations

import json
import hashlib
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from .config import DISPLAY_CONFIG_KEYS, load_config
from .data_paths import (SALES_SUMMARY, SalesSummaryRefreshing, database_versions, dynamic_log_directory,
                         is_input_workbook, order_workbooks)
from .model_identity import PINNED_CAMPAIGN, STAGE_SOURCE_NAME, CampaignNotPublished, campaign_edition
from .order_source import PublishedReport, SourceError

ROOT = Path(__file__).resolve().parents[1]
CHECK_SECONDS = 60
STABLE_SECONDS = 60
SALES_REFRESH_RETRY = 75  # Worker deferred publication until the sales workbook is ready.
BATCH_WORKBOOKS = (
    "鸿蒙智行小订退订分析.xlsx",
    "鸿蒙智行小订选配比例分析.xlsx",
    "鸿蒙智行首销期订单节奏.xlsx",
    "鸿蒙智行大定选配比例分析.xlsx",
    "鸿蒙智行锁单选配比例分析.xlsx",
    "鸿蒙智行订单7级转化报表.xlsx",
    "鸿蒙智行选配金统计.xlsx",
    "鸿蒙智行SKU收敛度报告.xlsx",
    SALES_SUMMARY,
)
LOG = logging.getLogger(__name__)


class BuildLock:
    """OS-owned lock, released on crashes too; shared by CLI and automatic builds."""
    def __init__(self, runtime: Path, name: str = ".build.lock"):
        self.path = runtime / name
        self.stream = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.stream = self.path.open("a+b")
        try:
            self.stream.seek(0, 2)
            if not self.stream.tell():
                self.stream.write(b"0")
                self.stream.flush()
            self.stream.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self.stream.close()
            self.stream = None
            raise RuntimeError("已有订单数据更新任务正在运行") from exc
        return self

    def __exit__(self, *_):
        if self.stream is not None:
            self.stream.close()
            self.stream = None


# Service and web-shell changes can reuse the current batch. For the config
# parser, hash the resulting data rules rather than its presentation helpers.
_NON_DATA_MODULES = {
    "core/annotations.py", "core/config.py", "core/revision.py",
    "core/server.py", "core/sync.py", "core/web_shell.py",
}


def calculation_revision(root: Path = ROOT) -> str:
    """Identify the code and rules that produce an immutable dataset."""
    config = load_config(root / "config.json")
    rules = {key: value for key, value in config.items() if key not in DISPLAY_CONFIG_KEYS}
    digest = hashlib.sha256(json.dumps(rules, sort_keys=True, separators=(",", ":")).encode("utf-8"))
    files = [root / "main.py", root / "requirements.txt"]
    for directory in ("core", "modules"):
        files.extend(path for path in (root / directory).rglob("*")
                     if path.is_file() and "__pycache__" not in path.parts
                     and path.suffix not in (".pyc", ".pyo")
                     and path.relative_to(root).as_posix() not in _NON_DATA_MODULES)
    for path in sorted(files, key=lambda item: item.relative_to(root).as_posix()):
        digest.update(path.relative_to(root).as_posix().encode("utf-8") + b"\0")
        content = path.read_bytes()
        if path.suffix in {".py", ".txt"}:
            content = content.replace(b"\r\n", b"\n")
        digest.update(hashlib.sha256(content).digest())
    return "data-v2:" + digest.hexdigest()


# The last release with a combined data/UI hash (61e19be) produced the same
# business payload as the first data-v2 release. These exact legacy digests
# cover LF, CRLF and the mixed Windows source checkout. Never map an unknown
# legacy release or derive the destination hash from the currently running code.
def compatible_signature(signature):
    if signature and signature.get("calculation_revision") in {
        "fb4ce718fb91260951d4888f42e559cbb9ce86d5e7ac4cbfa81fb08129c7da74",
        "2af219c2c7a428751a25087ca021b38dce349e34d8718002f45397b00d524fc3",
        "e8fca40d73623efd5dcb5d4ac530d8f3cb1b2ed0aaa40696227156559d669abc",
    }:
        return {**signature, "calculation_revision": "data-v2:a42880c28cc0cb737ade5eacf88c0449d871ef54a20da55b17064ebeb1269d64"}
    return signature


def source_signature(source: Path, *, paths: list[Path] | None = None) -> dict:
    entries = []
    if paths is None:
        paths = order_workbooks(source)
    campaign = campaign_edition(source)
    for path in paths:
        if campaign and path.name == STAGE_SOURCE_NAME:
            continue
        if isinstance(path, PublishedReport):
            entries.append([path.name, 0, path.saved_ns, 0])
            continue
        if not path.is_file() or path.is_symlink():
            raise ValueError("Excel 输入必须是普通文件")
        stat = path.stat()
        entries.append([path.name, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns])
    signature = {"directory": str(source.resolve()), "files": entries,
                 "calculation_revision": calculation_revision()}
    if versions := database_versions(source, paths):
        signature["database_versions"] = versions
    if campaign:
        signature["campaign"] = campaign.signature()
    return signature


def published_catalog(runtime: Path) -> dict | None:
    try:
        dataset = json.loads((runtime / "current.json").read_text(encoding="utf-8"))["dataset_id"]
        # This is internal state, but still contain its lookup.
        catalog = (runtime / "datasets" / dataset / "catalog.json").resolve()
        if not catalog.is_relative_to((runtime / "datasets").resolve()):
            return None
        data = json.loads(catalog.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) and data.get("dataset_id", dataset) == dataset else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def published_signature(runtime: Path) -> dict | None:
    catalog = published_catalog(runtime)
    return catalog.get("source_signature") if catalog is not None else None


_ORDER_REPORT_STEMS = tuple(Path(name).stem.removeprefix("鸿蒙智行").casefold()
                            for name in BATCH_WORKBOOKS if name != SALES_SUMMARY)


def watched_workbook(name: str) -> bool:
    if not is_input_workbook(name):
        return False
    filename = name.casefold()
    return filename == SALES_SUMMARY.casefold() or filename[:-5].removeprefix("鸿蒙智行").startswith(_ORDER_REPORT_STEMS)


def refresh_key(signature):
    if signature is None:
        return None
    signature = compatible_signature(signature)
    # Compare mtimes by filename, including catalogs published by older services.
    files = sorted((name.casefold(), mtime) for name, _, mtime, *_ in signature["files"] if watched_workbook(name))
    return (signature["directory"], files, signature.get("calculation_revision"), signature.get("campaign"),
            signature.get("database_versions"))


class RefreshSchedule:
    def __init__(self, check_seconds=CHECK_SECONDS, stable_seconds=STABLE_SECONDS):
        if check_seconds <= 0 or stable_seconds <= 0:
            raise ValueError("检查和稳定等待时间必须大于零")
        self.check_seconds = check_seconds
        self.stable_seconds = stable_seconds
        self.pending = None
        self.since = 0.0

    def observe(self, signature, published, now):
        if refresh_key(signature) == refresh_key(published):
            self.pending = None
            return False, self.check_seconds
        # Cold starts are immediate when no dataset has been published yet.
        if published is None and self.pending is None:
            return True, 0
        if signature != self.pending:
            self.pending, self.since = signature, now
            return False, self.stable_seconds
        remaining = self.stable_seconds - (now - self.since)
        return remaining <= 0, max(remaining, 0)


def copy_stable_inputs(source: Path, destination: Path, expected: dict) -> None:
    paths = order_workbooks(source)
    if source_signature(source, paths=paths) != expected:
        raise RuntimeError("订单输入已变化，等待下一次稳定后更新")
    selected = {p.name: p for p in paths}
    if "campaign" in expected:
        campaign = campaign_edition(source)
        if campaign is None or campaign.signature() != expected["campaign"]:
            raise RuntimeError("小订与首销发布数据发生变化，请重试")
        (destination / PINNED_CAMPAIGN).write_bytes(campaign.payload)
    for name, size, *_ in expected["files"]:
        if isinstance(selected[name], PublishedReport):
            # The worker opens a single read snapshot and requires exactly this revision.
            continue
        shutil.copy2(selected[name], destination / name)
        if (destination / name).stat().st_size != size:
            raise RuntimeError("Excel 快照复制不完整")
    if source_signature(source) != expected:
        raise RuntimeError("复制期间 Excel 已变化，等待下一次稳定后更新")


def _snapshot_location(runtime: Path) -> tuple[Path, str]:
    # Only the standard runtime owns legacy snapshots beside it. Custom
    # --data-dir instances have independent locks, even under the same parent.
    if runtime.name == "runtime":
        return runtime.parent, ".order-input-"
    return runtime, ".order-input-private-"


def _plain_entry(path: Path, expected_type: int) -> bool:
    info = path.lstat()
    return (stat.S_IFMT(info.st_mode) == expected_type
            and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _cleanup_snapshots(runtime: Path, source: Path) -> None:
    """Called only under this runtime's build lock, before creating a snapshot."""
    root, prefix = _snapshot_location(runtime)
    try:
        source = source.resolve()
        if root.resolve().is_relative_to(source) or not _plain_entry(root, stat.S_IFDIR):
            return
        candidates = list(root.glob(prefix + "*"))
    except (OSError, RuntimeError):
        LOG.warning("无法检查订单输入快照，下次重试", exc_info=True)
        return
    for folder in candidates:
        if not re.fullmatch(re.escape(prefix) + r"[a-z0-9_]{8}", folder.name):
            continue
        try:
            if not _plain_entry(folder, stat.S_IFDIR) or source.is_relative_to(folder.resolve()):
                continue
            files = list(folder.iterdir())
            if not all(_plain_entry(path, stat.S_IFREG) and (
                    path.name == PINNED_CAMPAIGN or watched_workbook(path.name)
                    or (is_input_workbook(path.name) and (source / path.name).is_file()))
                    for path in files):
                continue
            for path in files:
                path.unlink()
            folder.rmdir()
            LOG.info("已清理遗留订单输入快照 %s", folder.name)
        except FileNotFoundError:
            continue
        except (OSError, RuntimeError):
            LOG.warning("订单输入快照暂未清理，下次重试：%s", folder.name, exc_info=True)


def run_worker(source: Path, runtime: Path, expected: dict) -> None:
    # Lock before snapshotting. A second service/CLI must not calculate in parallel.
    with BuildLock(runtime):
        _cleanup_snapshots(runtime, source)
        # A manual publication can advance the baseline after the scheduler checks it.
        published = published_signature(runtime)
        if refresh_key(published) == refresh_key(expected):
            return
        root, prefix = _snapshot_location(runtime)
        with tempfile.TemporaryDirectory(prefix=prefix, dir=root) as folder:
            snapshot = Path(folder)
            copy_stable_inputs(source, snapshot, expected)
            os.environ["ORDER_DASHBOARD_INPUT"] = str(snapshot)
            # Import business modules only after the stage-identity source is pinned.
            import main as generator
            generator.configure_runtime(runtime.parent, False, dynamic=True)
            try:
                generator.build(snapshot, runtime.parent / "鸿蒙智行订单分析汇总.html",
                                runtime_dir=runtime, source_signature=expected, publish_only=True)
            finally:
                generator.cleanup_input_cache(runtime.parent)


class AutoSync:
    def __init__(self, source: Path, runtime: Path, check_seconds=CHECK_SECONDS, stable_seconds=STABLE_SECONDS):
        self.source, self.runtime = source.resolve(), runtime.resolve()
        self.schedule = RefreshSchedule(check_seconds, stable_seconds)
        self.stop_event = threading.Event()
        self.thread = None
        self.process = None
        self.phase = "waiting"
        self.error = None
        self.checked_at = None
        self.last_scan = None
        self.owner = None

    def status(self):
        return {"phase": self.phase, "error": self.error, "checked_at": self.checked_at,
                "check_seconds": self.schedule.check_seconds, "stable_seconds": self.schedule.stable_seconds}

    def start(self):
        # Refuse duplicate schedulers for the same runtime, even on different ports.
        self.owner = BuildLock(self.runtime, ".sync.lock")
        self.owner.__enter__()
        self.thread = threading.Thread(target=self._loop, name="order-auto-sync", daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join()  # loop interrupts and reaps its own child promptly
        if self.owner:
            self.owner.__exit__()

    def _terminate_worker(self):
        if self.process is None or self.process.poll() is not None:
            return
        if os.name == "nt":
            # A venv python.exe may be a redirector with a real Python child.
            # Stop only this worker's owned tree, never a port/global process list.
            subprocess.run(["taskkill", "/PID", str(self.process.pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           creationflags=subprocess.CREATE_NO_WINDOW, timeout=10)
        else:
            self.process.terminate()
        self.process.wait(timeout=10)

    def _build(self, signature):
        log_dir = dynamic_log_directory()
        log_dir.mkdir(parents=True, exist_ok=True)
        flags = (subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS) if os.name == "nt" else 0
        with (log_dir / "auto_sync.log").open("ab") as log:
            self.process = subprocess.Popen(
                [sys.executable, str(ROOT / "server.py"), "--sync-worker", "--input", str(self.source),
                 "--data-dir", str(self.runtime)], cwd=ROOT,
                stdin=subprocess.PIPE, stdout=log, stderr=log, creationflags=flags,
            )
            self.process.stdin.write(json.dumps(signature, ensure_ascii=False).encode("utf-8"))
            self.process.stdin.close()
            while self.process.poll() is None:
                if self.stop_event.wait(0.5):
                    self._terminate_worker()
                    return False
            code = self.process.returncode
            self.process = None
            if code == SALES_REFRESH_RETRY:
                raise SalesSummaryRefreshing("销量数据汇总正在更新，等待文件稳定")
            if code != 0:
                raise RuntimeError("更新失败，当前显示上次数据")
            if refresh_key(published_signature(self.runtime)) != refresh_key(signature):
                raise RuntimeError("更新未发布，当前显示上次数据")
            return True

    def _loop(self):
        # A restart may have no changes to publish. Keep the sweep off the
        # HTTP startup path and skip it if a surviving worker holds the lock.
        try:
            with BuildLock(self.runtime):
                _cleanup_snapshots(self.runtime, self.source)
        except (RuntimeError, OSError):
            LOG.info("启动时未取得生成锁，遗留快照留待下次重建清理")
        delay = 0
        while not self.stop_event.wait(delay):
            try:
                signature = source_signature(self.source)
                self.last_scan = signature
                self.checked_at = time.time()
                build, delay = self.schedule.observe(signature, published_signature(self.runtime), time.monotonic())
                if not build:
                    self.phase = "waiting" if self.schedule.pending else "idle"
                    if not self.schedule.pending:
                        self.error = None
                    continue
                self.phase = "building"
                if self._build(signature):
                    self.phase, self.error = "idle", None
                    # Immediately observe again after a long build; changes coalesce.
                    delay = 0
            except SalesSummaryRefreshing as exc:
                if self.phase != "waiting" or self.checked_at is None:
                    LOG.info("%s", exc)
                self.checked_at = time.time()
                self.phase, self.error = "waiting", None
                self.schedule.pending = None
                delay = self.schedule.stable_seconds
            except Exception as exc:
                self._terminate_worker()
                LOG.exception("订单自动同步失败；保留上一批可用数据")
                self.phase = "error"
                self.error = str(exc) if isinstance(exc, (CampaignNotPublished, SourceError)) else "更新失败，当前显示上次数据"
                self.schedule.pending = None
                delay = self.schedule.check_seconds
