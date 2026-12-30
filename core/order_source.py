"""Select read-only contract 2.0 reports or explicitly requested Excel inputs."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import re
import sqlite3

from .data_paths import SALES_SUMMARY
from .order_reports import catalog, open_source

ORDER_FILES = tuple(f"鸿蒙智行{name}.xlsx" for name in (
    "小订选配比例分析", "大定选配比例分析", "锁单选配比例分析", "小订退订分析",
    "选配金统计", "首销期订单节奏", "SKU收敛度报告", "订单7级转化报表",
))
_NAMES = {name.casefold(): name for name in ORDER_FILES}
_NAMES["鸿蒙智行首销订单节奏.xlsx"] = ORDER_FILES[5]
_NAMES.update({key.removeprefix("鸿蒙智行"): value for key, value in _NAMES.items()})


class SourceError(RuntimeError):
    """No usable snapshot. The caller must not replace published data."""


@dataclass(frozen=True)
class PublishedReport:
    """A logical report, never a filesystem path. Pin by revision across workers."""
    name: str
    database: Path
    version: str
    saved_ns: int

    @classmethod
    def from_record(cls, db, row):
        saved = datetime.fromisoformat(row["saved_at"]).replace(tzinfo=timezone(timedelta(hours=8)))
        version = f"op2:{row['report_id']}:{row['revision']}"
        return cls(row["file_name"], db, version, round(saved.timestamp() * 1000) * 1_000_000)


def frozen_reports(signature):
    versions = signature.get("database_versions", {})
    for name, _, saved_ns, *_ in signature.get("files", ()):
        version = versions.get(name, "")
        if version.startswith("op2:"):
            yield PublishedReport(name, database_path(signature["directory"]), version, saved_ns)
        elif version.startswith("fs2:"):
            yield PublishedReport(name, forecast_summary_database_path(signature["directory"]), version, saved_ns)


def load_reports(paths):
    selected = [p for p in paths if isinstance(p, PublishedReport)]
    if not selected:
        return {}
    from .report_views import forecast_summary_view, report_view
    op2_refs = [p for p in selected if p.version.startswith("op2:")]
    fs2_refs = [p for p in selected if p.version.startswith("fs2:")]
    books = {}
    if op2_refs:
        db = op2_refs[0].database
        with open_source(db) as conn:
            current = catalog(conn)
            for ref in op2_refs:
                row = current.get(ref.name)
                if not row or ref != PublishedReport.from_record(db, row):
                    raise SourceError(f"{ref.name} 报表已变更，等待下次刷新")
                books[ref.name] = report_view(conn, row)
        # Independently published reports can straddle a display-name change.
        # Use the latest name for a stable key and fail closed on ambiguous aliases.
        from .excel import compact_text
        names, keys = {}, {}

        def shared(code):
            return compact_text(str(code).split(":", 1)[-1])

        for ref in sorted(op2_refs, key=lambda entry: entry.saved_ns):
            for sheet in books[ref.name].worksheets:
                names[sheet.subject_key] = sheet.subject
        for code in list(names):
            names.setdefault(shared(code), names[code])
        for ref in op2_refs:
            book = books[ref.name]
            for sheet in book.worksheets:
                name = names[sheet.subject_key]
                # Map both display name and prefix-stripped key to the subject key;
                # distinct views with suffixed display names (e.g. "#月" -> "_月") keep their own display name.
                if keys.setdefault(compact_text(name), sheet.subject_key) != sheet.subject_key:
                    raise SourceError(f"主体 {name} 对应不同业务编码，请核对映射")
                shared_key = shared(sheet.subject_key)
                if compact_text(name) != shared_key:
                    keys.setdefault(shared_key, sheet.subject_key)
                if name != names.get(shared_key, name):
                    names[shared_key] = name
                subject_suffix = getattr(sheet, "_subject_suffix", "")
                base_name = name[:-len(subject_suffix)] if subject_suffix and name.endswith(subject_suffix) else name
                sheet.title = base_name + sheet._suffix if hasattr(sheet, "_suffix") else name + sheet.title[len(sheet.subject):]
                sheet.subject = name
                for member in sheet.members:
                    member["name"] = names.get(member["member_key"], member["name"])
            book.sheetnames = [s.title for s in book.worksheets]
    for ref in fs2_refs:
        try:
            with open_source(ref.database) as conn:
                books[ref.name] = forecast_summary_view(conn, expected_version=ref.version)
        except SourceError:
            raise
        except ValueError as exc:
            raise SourceError(str(exc)) from exc
        except (OSError, sqlite3.Error, KeyError, TypeError, OverflowError) as exc:
            raise SourceError(f"销量汇总数据库读取失败，请稍后重试（{type(exc).__name__}）") from exc
    return books


def mode():
    value = os.getenv("ORDER_SOURCE_MODE", "").strip().lower() or "auto"
    if value == "sqlite":  # Existing installations use this spelling for strict mode.
        return "database"
    if value not in ("database", "auto", "excel"):
        raise SourceError("ORDER_SOURCE_MODE 必须是 database、excel 或 auto（sqlite 等同 database）")
    return value


def database_path(directory):
    base = Path(directory).resolve().parent.parent
    configured = os.getenv("ORDER_PREPROCESS_DB", "").strip()
    if configured:
        return (base / Path(configured).expanduser()).resolve()
    return base / "database" / "order-preprocess" / "order-preprocess.sqlite3"


def forecast_summary_database_path(directory):
    base = Path(directory).resolve().parent.parent
    configured = os.getenv("FORECAST_SUMMARY_DB", "").strip()
    if configured:
        return (base / Path(configured).expanduser()).resolve()
    # The workbench can mount shared files separately from its database directory.
    from .data_paths import shared_data_root
    app_data = os.getenv("PLANHUB_APP_DATA_DIR", "").strip()
    if app_data and Path(directory).resolve() == (shared_data_root() / "订单汇总").resolve():
        return Path(app_data).resolve().parent / "forecast" / "sales-summary.sqlite3"
    return base / "database" / "forecast" / "sales-summary.sqlite3"


def forecast_summary_report(directory):
    if mode() == "excel":
        return None
    db = forecast_summary_database_path(directory)
    try:
        stat = db.stat()
    except FileNotFoundError:
        return None
    try:
        with open_source(db) as conn:
            version_row = conn.execute("PRAGMA user_version").fetchone()
            if not version_row or version_row[0] != 2:
                raise ValueError("不支持的销量汇总数据库版本")
            editions = conn.execute("SELECT signature, contents_sha256 FROM _forecast_edition").fetchall()
            if len(editions) != 1:
                raise ValueError("销量汇总数据库版本记录无效")
            signature, contents_sha256 = editions[0]
            if not isinstance(signature, str) or not signature or not isinstance(contents_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", contents_sha256):
                raise ValueError("销量汇总数据库校验信息无效")
            sheet_count = conn.execute("SELECT COUNT(*) FROM _forecast_sheets").fetchone()[0]
            if not sheet_count or sheet_count <= 0:
                raise ValueError("销量汇总数据库缺少工作表")
        return PublishedReport(SALES_SUMMARY, db, f"fs2:{contents_sha256}", stat.st_mtime_ns)
    except SourceError:
        raise
    except ValueError as exc:
        raise SourceError(f"销量汇总数据库读取失败：{exc}") from exc
    except (OSError, sqlite3.Error, KeyError, TypeError, OverflowError) as exc:
        raise SourceError(f"销量汇总数据库读取失败，请稍后重试（{type(exc).__name__}）") from exc


def family(name):
    return _NAMES.get(re.sub(r"_[0-9]{4}(?:-[0-9]{4})?(?=\.xlsx$)", "", name.casefold()))


def is_order_file(name):
    return family(name) is not None


def missing_names(paths, required=ORDER_FILES):
    """Archives never satisfy a request for a current workbook."""
    found = {_NAMES.get(Path(path).name.casefold()) for path in paths}
    return [key for key in required if key not in found]


def resolve_files(directory, *, required=(), only=None):
    """Pin current reports. Default auto mode fills absent families from Excel."""
    directory = Path(directory)
    selected = mode()
    families = set(ORDER_FILES if only is None else only)
    files = {}
    try:
        # Auxiliary workbooks are independent of the order report source.
        if selected != "database" or only is None:
            try:
                paths = list(directory.iterdir())
            except FileNotFoundError:
                paths = []
            files = {p.name.casefold(): p for p in paths
                     if not p.name.startswith("~$") and p.suffix.lower() == ".xlsx"
                     and (selected != "database" or not is_order_file(p.name)) and p.is_file()}
        if selected != "excel":
            db = database_path(directory)
            try:
                db.stat()
            except FileNotFoundError:
                if selected == "database":
                    raise SourceError("缺数据：未找到订单预处理库 order-preprocess.sqlite3") from None
            else:
                with open_source(db) as conn:
                    current = catalog(conn)
                if selected == "database" and (missing := missing_names(current, required)):
                    raise SourceError("缺数据：" + "、".join(missing))
                # A published report owns its history, including aliases and archived years.
                covered = families.intersection(current)
                files = {k: p for k, p in files.items() if family(k) not in covered}
                for name in covered:
                    row = current[name]
                    files[name.casefold()] = PublishedReport.from_record(db, row)
        return sorted(files.values(), key=lambda p: p.name)
    except SourceError:
        raise
    except ValueError as exc:
        raise SourceError(f"订单预处理数据读取失败：{exc}") from exc
    except (OSError, sqlite3.Error, KeyError, TypeError, OverflowError) as exc:
        raise SourceError(f"订单预处理数据读取失败，请稍后重试（{type(exc).__name__}）") from exc
