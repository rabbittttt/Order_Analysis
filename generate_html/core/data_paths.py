"""Locate shared Excel inputs without mixing them with a project's old copies."""

from __future__ import annotations

import os
from pathlib import Path


CODE_ROOT = Path(__file__).resolve().parents[2]
PROJECT_ROOT = CODE_ROOT.parent if CODE_ROOT.name.lower() == "scripts" else CODE_ROOT


SALES_SUMMARY = "鸿蒙智行销量数据汇总.xlsx"


class SalesSummaryRefreshing(RuntimeError):
    """Retry a build when the official sales workbook changed during generation."""


def is_input_workbook(filename: str) -> bool:
    """Ignore staging files by name, even if their writer never cleans them up."""
    name = filename.casefold()
    if not name.endswith(".xlsx") or name.startswith("~$") or name.endswith(".refreshing.xlsx"):
        return False
    return "销量数据汇总" not in name or name == SALES_SUMMARY.casefold()


def order_workbooks(directory: Path) -> list[Path]:
    workbooks = []
    summary = None
    for path in directory.iterdir():
        if not is_input_workbook(path.name):
            continue
        if path.name.casefold() == SALES_SUMMARY.casefold():
            if summary is None or path.name == SALES_SUMMARY:
                summary = path
        else:
            workbooks.append(path)
    if summary is not None:
        workbooks.append(summary)
    return sorted(workbooks, key=lambda path: path.name)


def verify_sales_summary(signature: dict) -> None:
    """Only a change to the published workbook invalidates the input snapshot."""
    live = order_workbooks(Path(signature["directory"]))
    expected = next((row for row in signature["files"] if row[0].casefold() == SALES_SUMMARY.casefold()), None)
    actual = None
    for path in live:
        if path.name.casefold() == SALES_SUMMARY.casefold():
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
