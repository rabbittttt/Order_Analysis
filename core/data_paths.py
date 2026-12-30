"""Resolve live order inputs or consume an immutable worker snapshot."""

from __future__ import annotations

import os
from pathlib import Path

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .order_source import PublishedReport


PROJECT_ROOT = Path(__file__).resolve().parents[1]


SALES_SUMMARY = "鸿蒙智行销量数据汇总.xlsx"


class SalesSummaryRefreshing(RuntimeError):
    """Retry a build when the official sales workbook changed during generation."""


def is_input_workbook(filename: str) -> bool:
    """Ignore staging files by name, even if their writer never cleans them up."""
    name = filename.casefold()
    if not name.endswith(".xlsx") or name.startswith("~$") or name.endswith(".refreshing.xlsx"):
        return False
    return "销量数据汇总" not in name or name == SALES_SUMMARY.casefold()


def order_workbooks(directory: Path, *, frozen: bool = False, signature=None) -> list[Path | PublishedReport]:
    """Select once for live inputs. Worker snapshots are already resolved."""
    from .order_source import ORDER_FILES, forecast_summary_report, frozen_reports, mode, resolve_files

    paths = directory.iterdir() if frozen else resolve_files(directory, required=ORDER_FILES)
    workbooks = []
    summary = None
    for path in paths:
        if not is_input_workbook(path.name):
            continue
        if path.name.casefold() == SALES_SUMMARY.casefold():
            if summary is None or path.name == SALES_SUMMARY:
                summary = path
        else:
            workbooks.append(path)
    if frozen and signature:
        workbooks.extend(frozen_reports(signature))
    elif not frozen:
        db_summary = forecast_summary_report(directory)
        if db_summary is not None:
            summary = db_summary
        elif mode() == "database":
            summary = None
    if summary is not None:
        workbooks.append(summary)
    if not workbooks and not directory.is_dir():
        raise FileNotFoundError(f"订单输入目录不存在: {directory}")
    return sorted(workbooks, key=lambda path: path.name)


def database_versions(directory: Path, paths: list[Path]) -> dict:
    """Only contract reports have a published database identity."""
    from .order_source import PublishedReport
    return {p.name: p.version for p in paths if isinstance(p, PublishedReport)}


def verify_sales_summary(signature: dict) -> None:
    """Reject a sales replacement or DB revision change before publication."""
    from .order_source import PublishedReport
    from .model_identity import STAGE_SOURCE_NAME
    directory = Path(signature["directory"])
    live = order_workbooks(directory)
    if database_versions(directory, live) != signature.get("database_versions", {}):
        raise SalesSummaryRefreshing("订单预处理来源已变化，等待数据稳定后重新生成")
    if any(isinstance(p, PublishedReport) for p in live):
        previous = {row[0]: tuple(row[1:3]) for row in signature["files"]}
        for p in live:
            if isinstance(p, PublishedReport) or (signature.get("campaign") and p.name == STAGE_SOURCE_NAME):
                continue
            info = p.stat()
            if previous.get(p.name) != (info.st_size, info.st_mtime_ns):
                raise SalesSummaryRefreshing("混合来源已变化，等待重新生成")
        if set(previous) != {p.name for p in live if not (signature.get("campaign") and p.name == STAGE_SOURCE_NAME)}:
            raise SalesSummaryRefreshing("订单输入文件已变化，等待重新生成")
    expected = next((row for row in signature["files"] if row[0].casefold() == SALES_SUMMARY.casefold()), None)
    actual = None
    for path in live:
        if path.name.casefold() == SALES_SUMMARY.casefold():
            if isinstance(path, PublishedReport):
                actual = (0, path.saved_ns)
            else:
                stat = path.stat()
                actual = (stat.st_size, stat.st_mtime_ns)
            break
    if actual != (tuple(expected[1:3]) if expected is not None else None):
        raise SalesSummaryRefreshing("销量数据汇总已替换，等待正式文件稳定后重新生成")


def workbench_root(project_root):
    configured = os.environ.get("PLANHUB_DATA_ROOT", "").strip()
    root = Path(project_root)
    return (root / configured).resolve() if configured else root.parent / "工作台数据"


def shared_data_root(project_root: Path = PROJECT_ROOT) -> Path | None:
    """Resolve explicit relative roots from the project, not the shell cwd."""
    configured = os.environ.get("SHARED_DATA_ROOT", "").strip()
    if configured:
        candidate = Path(configured).expanduser()
        return (candidate if candidate.is_absolute() else project_root / candidate).resolve()
    return workbench_root(project_root) / "shared"


def orders_input_directory(project_root: Path = PROJECT_ROOT) -> Path:
    configured = os.environ.get("ORDER_DASHBOARD_INPUT", "").strip()
    if configured:
        candidate = Path(configured).expanduser()
        return (candidate if candidate.is_absolute() else project_root / candidate).resolve()
    return shared_data_root(project_root) / "订单汇总"


def dynamic_log_directory(project_root: Path = PROJECT_ROOT) -> Path:
    root = Path(project_root).resolve()
    configured = os.environ.get("PLANHUB_APP_LOG_DIR")
    if configured:
        return (root / configured).resolve()
    return workbench_root(root) / "logs" / "orderiq"


def persistent_directory(root):
    root = Path(root).resolve()
    destination = workbench_root(root) / "database" / "orderiq"
    if not destination.exists() and (root / "data" / "order_dashboard" / "annotations.sqlite3").exists():
        raise RuntimeError("旧持久数据尚未迁移，请先停止服务并运行门户的数据迁移工具；不会创建空库。")
    return destination
