from __future__ import annotations

import csv
from contextlib import ExitStack, asynccontextmanager
import gzip
import hashlib
import io
import json
import math
import os
import re
import zlib
from functools import lru_cache
from itertools import islice
from pathlib import Path
from tempfile import TemporaryDirectory, mkstemp
from threading import Lock
from typing import Any, Iterator, Literal, Sequence
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse

from core.sync import BATCH_WORKBOOKS, CHECK_SECONDS, STABLE_SECONDS, watched_workbook
from core.model_identity import campaign_edition
from core.revision import source_commit
from core.annotations import create_annotations_router
from core.config import apply_display_config, load_config


DATASET_PATTERN = r"^[A-Za-z0-9_-]{1,128}$"
ROOT = Path(__file__).resolve().parents[1]
SERVICE_COMMIT = source_commit(ROOT)
SERVICE_SOURCE_FILES = (
    "server.py", "main.py", "requirements.txt", "core/revision.py", "core/server.py",
    "core/annotations.py", "core/sync.py", "core/config.py", "core/renderer.py",
    "core/web_shell.py", "core/data_paths.py", "core/order_source.py",
    "core/order_reports.py", "core/report_views.py", "core/report_export.py",
)
# Keep the running process identity fixed even when a newer release is written.
SERVICE_FINGERPRINT = hashlib.sha256(
    b"".join((ROOT / name).read_bytes() for name in SERVICE_SOURCE_FILES)
).hexdigest()[:16]
from core.data_paths import PROJECT_ROOT, persistent_directory
DEFAULT_DATA_DIR = persistent_directory(PROJECT_ROOT) / "runtime"
DEFAULT_STATE_DIR = persistent_directory(PROJECT_ROOT) / "annotations"
LEGACY_ENTRY = "鸿蒙智行订单分析汇总.html"
# Keep the asset allowlist independent of Windows registry MIME associations.
ASSET_MEDIA_TYPES = {
    ".css": "text/css", ".js": "text/javascript", ".json": "application/json",
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
    ".svg": "image/svg+xml", ".webp": "image/webp", ".ico": "image/x-icon",
    ".woff": "font/woff", ".woff2": "font/woff2", ".ttf": "font/ttf",
}


def data_fingerprint(data_dir: Path) -> str:
    value = os.path.normcase(str(data_dir.resolve()))
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


def contained_file(root: Path, *parts: str) -> Path:
    """Resolve every path segment, including junctions, before exposing a file."""
    target = root.joinpath(*parts).resolve()
    if not target.is_relative_to(root.resolve()) or not target.is_file():
        raise HTTPException(404, "文件不存在")
    return target


def load_json(path: Path, compressed: bool = False) -> Any:
    try:
        opener = gzip.open if compressed else open
        with opener(path, "rt", encoding="utf-8") as stream:
            return json.load(stream)
    except (OSError, ValueError, EOFError, zlib.error) as exc:
        raise HTTPException(503, "数据快照暂不可用") from exc


class SnapshotStore:
    def __init__(self, data_dir: Path):
        self.data_dir = data_dir.resolve()

    def current_id(self) -> str:
        try:
            pointer = load_json(contained_file(self.data_dir, "current.json"))
        except HTTPException as exc:
            raise HTTPException(503, "尚无可用的数据快照") from exc
        dataset = pointer.get("dataset_id") if isinstance(pointer, dict) else None
        if not isinstance(dataset, str) or not re.fullmatch(DATASET_PATTERN, dataset):
            raise HTTPException(503, "数据快照标识无效")
        return dataset

    def dataset_file(self, dataset: str, *parts: str) -> Path:
        if not re.fullmatch(DATASET_PATTERN, dataset):
            raise HTTPException(400, "数据快照标识无效")
        return contained_file(self.data_dir, "datasets", dataset, *parts)

    def workbook_cache_path(self, dataset: str, file_index: int) -> Path:
        if not re.fullmatch(DATASET_PATTERN, dataset):
            raise HTTPException(400, "数据快照标识无效")
        root = self.data_dir.resolve()
        target = (root / "datasets" / dataset / "workbooks" / f"{file_index}.xlsx").resolve()
        if not target.is_relative_to(root):
            raise HTTPException(404, "文件不存在")
        return target

    @lru_cache(maxsize=4)
    def _catalog(self, dataset: str) -> dict[str, Any]:
        catalog = load_json(self.dataset_file(dataset, "catalog.json"))
        if not isinstance(catalog, dict):
            raise HTTPException(503, "数据目录格式无效")
        return {**{key: value for key, value in catalog.items() if key != "source_signature"}, "dataset_id": dataset}

    def catalog(self, dataset: str | None = None) -> dict[str, Any]:
        return self._catalog(dataset or self.current_id())

    def dashboard_file(self, dataset: str, subject: str, module: str) -> Path:
        catalog = self.catalog(dataset)
        subjects = catalog.get("subjects", [])
        selected = next((item for item in subjects if item.get("id") == subject), None)
        # A module hidden by the batch's original menu can still have a published board.
        if selected is None or (module not in selected.get("modules", [])
                                and module in catalog.get("config", {}).get("module_order", [])):
            raise HTTPException(404, "当前主体没有该看板")
        key = hashlib.sha256((subject + "|" + module).encode("utf-8")).hexdigest()
        return self.dataset_file(dataset, "boards", key + ".json.gz")

    def raw_file(self, dataset: str, file_index: int) -> dict[str, Any]:
        files = self.catalog(dataset).get("raw_files", [])
        if file_index < 0 or file_index >= len(files):
            raise HTTPException(404, "底表文件不存在")
        return files[file_index]

    def raw_sheet(self, dataset: str, file_index: int, sheet_index: int) -> dict[str, Any]:
        sheets = self.raw_file(dataset, file_index).get("sheets", [])
        if sheet_index < 0 or sheet_index >= len(sheets):
            raise HTTPException(404, "底表 Sheet 不存在")
        return sheets[sheet_index]

    @lru_cache(maxsize=4)
    def rows(self, dataset: str, file_index: int, sheet_index: int) -> list[list[Any]]:
        self.raw_sheet(dataset, file_index, sheet_index)
        path = self.dataset_file(dataset, "raw", f"{file_index}_{sheet_index}.json.gz")
        payload = load_json(path, compressed=True)
        rows = payload.get("rows") if isinstance(payload, dict) else payload
        if not isinstance(rows, list) or any(not isinstance(row, list) for row in rows):
            raise HTTPException(503, "底表数据格式无效")
        return rows


def cell_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


ColumnFilters = dict[int, str | frozenset[str]]
_RAW_NUMBER = re.compile(r"[+-]?(?:(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?%?")
_RAW_DATE = re.compile(
    r"([0-9]{4}|[0-9]{2})[-/.年]([0-9]{1,2})(?:[-/.月]([0-9]{1,2})日?)?"
    r"(?:[ T]([0-9]{1,2}):([0-9]{1,2})(?::([0-9]{1,2}))?)?"
)


def parse_column_filters(rows, filters: str | None, sort: int | None, facet: int | None = None) -> ColumnFilters:
    """Validate before streaming a CSV and preserve direct slicing for unfiltered pages."""
    if filters is None and sort is None and facet is None:
        return {}
    width = max(map(len, rows), default=0)
    if any(column is not None and not 0 <= column < width for column in (sort, facet)):
        raise HTTPException(422, "底表列号超出范围")
    try:
        rules = json.loads(filters) if filters is not None else []
    except (ValueError, RecursionError):
        raise HTTPException(422, "底表筛选格式无效") from None
    if not isinstance(rules, list):
        raise HTTPException(422, "底表筛选应为数组")
    result = {}
    for rule in rules:
        column = rule.get("column") if isinstance(rule, dict) else None
        if type(column) is not int or not 0 <= column < width or column in result:
            raise HTTPException(422, "底表筛选列号无效或重复")
        if rule.keys() == {"column", "values"}:
            values = rule["values"]
            if not isinstance(values, list) or not values or not all(isinstance(v, str) for v in values):
                raise HTTPException(422, "请选择筛选值")
            result[column] = frozenset(values)
        elif rule.keys() == {"column", "contains"}:
            text = rule["contains"]
            if not isinstance(text, str) or not text.strip() or len(text) > 500:
                raise HTTPException(422, "筛选文字应为 1 至 500 个字符")
            result[column] = text.strip().lower()
        else:
            raise HTTPException(422, "底表筛选条件无效")
    if facet is not None:
        # Reopening a column must offer the alternatives allowed by the OTHER filters.
        result.pop(facet, None)
    return result


def column_text(row, column):
    return cell_text(row[column]) if column < len(row) else ""


def matches_columns(row, filters: ColumnFilters) -> bool:
    for column, condition in filters.items():
        text = column_text(row, column)
        if isinstance(condition, str):
            if condition not in text.lower():
                return False
        elif text not in condition:
            return False
    return True


def raw_sort_key(value: str, descending: bool) -> tuple:
    """Sort the published Excel display text without modifying it. Blanks always go last."""
    text = value.strip()
    if not text:
        return (-1 if descending else 3,)
    if _RAW_NUMBER.fullmatch(text):
        number = float(text.removesuffix("%").replace(",", ""))
        if math.isfinite(number):
            return (0, number / 100 if text.endswith("%") else number)
    date = _RAW_DATE.fullmatch(text)
    if date:
        year, month, day, hour, minute, second = date.groups()
        year = int(year)
        return (1, year + 2000 if year < 100 else year, int(month), int(day or 1),
                int(hour or 0), int(minute or 0), int(second or 0))
    return (2, text.lower().encode("utf-16-be"))  # Same lexical comparison as JavaScript.


def matching_rows(rows: list[list[Any]], query: str, filters: ColumnFilters | None = None,
                  sort: int | None = None, direction: str = "asc") -> Iterator[list[Any]]:
    keyword = query.strip().lower()
    data_rows = islice(rows, 1, None)
    if filters:
        data_rows = (row for row in data_rows if matches_columns(row, filters))
    if keyword:
        data_rows = (row for row in data_rows if any(keyword in cell_text(value).lower() for value in row))
    if sort is None:
        return data_rows
    descending = direction == "desc"
    return iter(sorted(data_rows, key=lambda row: raw_sort_key(column_text(row, sort), descending),
                       reverse=descending))


def facet_values(rows, column, term):
    keyword = term.strip().lower()
    seen, values = set(), []
    for row in rows:
        value = column_text(row, column)
        if value in seen or (keyword and keyword not in value.lower()):
            continue
        seen.add(value)
        if len(values) < 200:
            values.append(value)
    return {"values": values, "total": len(seen)}


def safe_filename(value: str) -> str:
    return re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", value).strip(". ") or "download"


def csv_cell(value: Any) -> str:
    text = cell_text(value)
    if isinstance(value, str):
        trimmed = text.replace("\ufeff", " ").strip()
        if trimmed.startswith(("=", "+", "-", "@")) and not _RAW_NUMBER.fullmatch(trimmed):
            return "'" + text
    return text


def csv_chunks(rows: list[list[Any]], query: str, filters: ColumnFilters | None = None,
               sort: int | None = None, direction: str = "asc") -> Iterator[bytes]:
    yield b"\xef\xbb\xbf"
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\r\n")
    if rows:
        writer.writerow([csv_cell(value) for value in rows[0]])
    for index, row in enumerate(matching_rows(rows, query, filters, sort, direction), start=1):
        writer.writerow([csv_cell(value) for value in row])
        if index % 200 == 0:
            yield buffer.getvalue().encode("utf-8")
            buffer.seek(0)
            buffer.truncate(0)
    if buffer.tell():
        yield buffer.getvalue().encode("utf-8")


def accepts_gzip(request: Request) -> bool:
    encodings = {}
    for part in request.headers.get("accept-encoding", "").lower().split(","):
        fields = [field.strip() for field in part.split(";")]
        quality = 1.0
        for field in fields[1:]:
            if field.startswith("q="):
                try:
                    quality = float(field[2:])
                except ValueError:
                    quality = 0.0
        encodings[fields[0]] = quality
    return encodings.get("gzip", encodings.get("*", 0.0)) > 0


def create_app(
    data_dir: Path | str | None = None,
    state_dir: Path | str | None = None,
    *,
    web_dir: Path | str | None = None,
    allowed_hosts: Sequence[str] | None = None,
    allowed_origins: Sequence[str] = (),
    input_dir: Path | str | None = None,
    check_seconds: float = CHECK_SECONDS,
    stable_seconds: float = STABLE_SECONDS,
) -> FastAPI:
    store = SnapshotStore(Path(data_dir or DEFAULT_DATA_DIR))
    web_root = Path(web_dir).resolve() if web_dir else store.data_dir
    state_root = Path(state_dir or DEFAULT_STATE_DIR).resolve()
    from core.sync import AutoSync
    sync = AutoSync(Path(input_dir), store.data_dir, check_seconds, stable_seconds) if input_dir is not None else None

    shell_lock = Lock()
    shell_revision = None

    def refresh_source_shell():
        nonlocal shell_revision
        if web_dir is not None:
            return
        templates = ROOT / "templates"
        with shell_lock:
            # Checked when entering the page, independently of Excel polling.
            revision = tuple((path.name, path.stat().st_mtime_ns) for path in sorted(templates.iterdir()) if path.is_file())
            if revision != shell_revision:
                from core.web_shell import render_dynamic_shell
                render_dynamic_shell(templates, web_root)
                shell_revision = revision

    @asynccontextmanager
    async def lifespan(app):
        nonlocal web_root, shell_revision
        with ExitStack() as stack:
            if web_dir is None and sync is None:
                # --no-sync can serve a read-only dataset directory.
                web_root = Path(stack.enter_context(TemporaryDirectory(prefix="order-web-")))
            shell_revision = None
            refresh_source_shell()
            if sync:
                sync.start()
                stack.callback(sync.stop)
            yield

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.sync = sync
    app.state.snapshots = store
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=list(dict.fromkeys(("127.0.0.1", "localhost", *(allowed_hosts or ())))),
    )

    @app.middleware("http")
    async def response_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Cache-Control", "no-store")
        return response

    @app.api_route("/health", methods=["GET", "HEAD"])
    @app.api_route("/api/health", methods=["GET", "HEAD"])
    def health(request: Request):
        try:
            dataset_id = store.current_id()
        except HTTPException:
            if sync is None:
                raise
            dataset_id = None
        return {
            "status": "ok",
            "application": "order-dashboard",
            "service_port": (request.scope.get("server") or (None, None))[1],
            "dataset_id": dataset_id,
            "data_fingerprint": data_fingerprint(store.data_dir),
            "service_fingerprint": SERVICE_FINGERPRINT,
            "commit": SERVICE_COMMIT,
            "input_fingerprint": data_fingerprint(sync.source) if sync else None,
            "check_seconds": sync.schedule.check_seconds if sync else None,
            "stable_seconds": sync.schedule.stable_seconds if sync else None,
        }

    @app.api_route("/api/sync", methods=["GET", "HEAD"])
    def sync_status():
        try:
            dataset = store.current_id()
        except HTTPException:
            dataset = None
        return {"dataset_id": dataset, **(sync.status() if sync else {"phase": "idle", "error": None})}

    @app.get("/api/diagnostics")
    def diagnostics(request: Request, page_dataset: str | None = Query(default=None, pattern=DATASET_PATTERN)):
        """Read the watched file timestamps only when someone opens diagnostics."""
        info = health(request)
        dataset = info["dataset_id"]
        baseline = None
        if dataset:
            catalog = load_json(store.dataset_file(dataset, "catalog.json"))
            baseline = catalog.get("source_signature")
        baseline_dir = (baseline or {}).get("directory")
        same_input = bool(sync and baseline_dir and
                          data_fingerprint(Path(baseline_dir)) == info["input_fingerprint"])
        previous = {row[0]: row[2] for row in (baseline or {}).get("files", [])}
        files = []
        if sync:
            names = {name.casefold(): name for name in BATCH_WORKBOOKS}
            for name in previous:
                if watched_workbook(name):
                    names[name.casefold()] = name
            try:
                for path in sorted(sync.source.iterdir()):
                    if watched_workbook(path.name) and path.is_file() and not path.is_symlink():
                        names[path.name.casefold()] = path.name
            except OSError:
                pass  # Still report the standard and previously published files.
            # Read materialized sources from the latest background scan; HTTP never opens the DB.
            observed = sync.last_scan or (baseline if same_input else None) or {}
            db_versions = observed.get("database_versions", {})
            previous_versions = (baseline or {}).get("database_versions", {})
            sampled = {row[0]: row[2] for row in observed.get("files", [])}
            names.update({name.casefold(): name for name in db_versions})
            for name in names.values():
                if name in db_versions:
                    current = sampled[name]
                    changed = current != previous.get(name) or db_versions[name] != previous_versions.get(name)
                    files.append({"name": name, "source": "sqlite", "current_mtime_ns": str(current),
                                  "published_mtime_ns": str(previous[name]) if name in previous else None,
                                  "changed": changed if same_input else None})
                    continue
                try:
                    current = (sync.source / name).stat().st_mtime_ns
                except FileNotFoundError:
                    current = None
                except OSError:
                    files.append({"name": name, "state": "unreadable"})
                    continue
                files.append({"name": name, "current_mtime_ns": str(current) if current is not None else None,
                              "published_mtime_ns": str(previous[name]) if name in previous else None,
                              "changed": (current != previous.get(name) or name in previous_versions) if same_input else None})
        campaign_status = None
        if sync:
            published_campaign = (baseline or {}).get("campaign")
            published_value = list(published_campaign) if isinstance(published_campaign, (list, tuple)) else published_campaign
            if sync.last_scan and "campaign" in sync.last_scan:
                raw_current = sync.last_scan.get("campaign")
                current_campaign = list(raw_current) if isinstance(raw_current, (list, tuple)) else raw_current
            else:
                try:
                    edition = campaign_edition(sync.source)
                    current_campaign = list(edition.signature()) if edition is not None else None
                except Exception:
                    current_campaign = None
            campaign_status = {
                "current": current_campaign,
                "published": published_value,
                "changed": (current_campaign != published_value) if same_input else None,
            }
        return {**info, "sync": sync.status() if sync else {"phase": "disabled"},
                "page_dataset": page_dataset, "page_is_current": page_dataset == dataset if page_dataset else None,
                "published_input_matches": same_input if sync and baseline else None,
                "watched_files": files, "campaign": campaign_status}

    @app.api_route("/api/catalog", methods=["GET", "HEAD"])
    def catalog():
        batch = store.catalog()

        def has_dashboard(subject: str, module: str) -> bool:
            try:
                store.dashboard_file(batch["dataset_id"], subject, module)
            except HTTPException as exc:
                if exc.status_code != 404:
                    raise
                return False
            return True

        display = apply_display_config(batch, load_config(ROOT / "config.json"), has_dashboard=has_dashboard)
        return JSONResponse(display, headers={"Cache-Control": "no-store"})

    @app.api_route("/api/dashboard", methods=["GET", "HEAD"])
    def dashboard(
        request: Request,
        dataset: str = Query(pattern=DATASET_PATTERN),
        subject: str = Query(min_length=1, max_length=200),
        module: str = Query(min_length=1, max_length=100),
    ):
        path = store.dashboard_file(dataset, subject, module)
        headers = {
            "Cache-Control": "private, max-age=31536000, immutable",
            "Vary": "Accept-Encoding",
        }
        if accepts_gzip(request):
            headers["Content-Encoding"] = "gzip"
            return FileResponse(path, media_type="application/json", headers=headers)
        try:
            body = gzip.decompress(path.read_bytes())
        except (OSError, EOFError, zlib.error) as exc:
            raise HTTPException(503, "数据快照暂不可用") from exc
        return Response(body, media_type="application/json", headers=headers)

    @app.api_route("/api/chart", methods=["GET", "HEAD"])
    def chart(
        dataset: str = Query(pattern=DATASET_PATTERN),
        key: str = Query(min_length=1, max_length=1000),
    ):
        if key not in store.catalog(dataset).get("chart_assets", {}):
            raise HTTPException(404, "图表图片不存在")
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
        for suffix, media_type in ((".png", "image/png"), (".jpg", "image/jpeg"), (".svg", "image/svg+xml")):
            try:
                path = store.dataset_file(dataset, "charts", digest + suffix)
            except HTTPException as exc:
                if exc.status_code == 404:
                    continue
                raise
            return FileResponse(
                path,
                media_type=media_type,
                headers={"Cache-Control": "private, max-age=31536000, immutable"},
            )
        raise HTTPException(404, "图表图片不存在")

    @app.api_route("/api/raw", methods=["GET", "HEAD"])
    def raw(
        dataset: str = Query(pattern=DATASET_PATTERN),
        file: int = Query(default=0, ge=0),
        sheet: int = Query(default=0, ge=0),
        q: str = Query(default="", max_length=500),
        filters: str | None = Query(default=None, max_length=16384),
        sort: int | None = Query(default=None, ge=0),
        direction: Literal["asc", "desc"] = "asc",
        facet: int | None = Query(default=None, ge=0),
        term: str = Query(default="", max_length=500),
        offset: int = Query(default=0, ge=0),
        limit: int = Query(default=200, ge=1, le=500),
    ):
        rows = store.rows(dataset, file, sheet)
        rules = parse_column_filters(rows, filters, sort, facet)
        if facet is not None:
            return facet_values(matching_rows(rows, q, rules), facet, term)
        if q.strip() or rules or sort is not None:
            page_rows, total = [], 0
            end = offset + limit
            for row in matching_rows(rows, q, rules, sort, direction):
                if offset <= total < end:
                    page_rows.append(row)
                total += 1
        else:
            total = max(0, len(rows) - 1)
            start = offset + 1  # The header is returned separately on every page.
            page_rows = rows[start:start + limit]
        return {
            "column_controls": True,
            "rows": rows[:1] + page_rows,
            "total": total,
            "offset": offset,
            "limit": limit,
            "dataset_id": dataset,
        }

    @app.api_route("/api/export/csv", methods=["GET", "HEAD"])
    def export_csv(
        dataset: str = Query(pattern=DATASET_PATTERN),
        file: int = Query(default=0, ge=0),
        sheet: int = Query(default=0, ge=0),
        q: str = Query(default="", max_length=500),
        filters: str | None = Query(default=None, max_length=16384),
        sort: int | None = Query(default=None, ge=0),
        direction: Literal["asc", "desc"] = "asc",
    ):
        source = store.raw_file(dataset, file)
        rows = store.rows(dataset, file, sheet)
        rules = parse_column_filters(rows, filters, sort)
        selected_sheet = store.raw_sheet(dataset, file, sheet)
        name = Path(source.get("name") or "底表.xlsx").stem + "_" + (selected_sheet.get("name") or "Sheet") + ".csv"
        headers = {
            "Content-Disposition": "attachment; filename*=UTF-8''" + quote(safe_filename(name)),
            "Cache-Control": "no-store",
        }
        return StreamingResponse(
            csv_chunks(rows, q, rules, sort, direction),
            media_type="text/csv; charset=utf-8",
            headers=headers,
        )

    @app.api_route("/api/workbook", methods=["GET", "HEAD"])
    def workbook(
        request: Request,
        dataset: str = Query(pattern=DATASET_PATTERN),
        file: int = Query(default=0, ge=0),
    ):
        source = store.raw_file(dataset, file)
        media_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        if source.get("report_revision"):
            headers = {
                "Cache-Control": "no-store",
                "Content-Disposition": "attachment; filename*=UTF-8''" + quote(safe_filename(source["name"])),
            }
            cached = store.workbook_cache_path(dataset, file)
            if cached.is_file():
                return FileResponse(cached, media_type=media_type, headers=headers)
            if request.method == "HEAD":
                return Response(b"", media_type=media_type, headers=headers)
            from core.report_export import workbook_bytes
            tables = ((s["name"], store.rows(dataset, file, i)) for i, s in enumerate(source["sheets"]))
            data = workbook_bytes(tables)
            temp_path = None
            try:
                cached.parent.mkdir(parents=True, exist_ok=True)
                fd, raw_temp = mkstemp(dir=cached.parent, prefix=f".{file}.", suffix=".tmp")
                temp_path = Path(raw_temp)
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data)
                os.replace(temp_path, cached)
                temp_path = None
            except OSError:
                if temp_path is not None:
                    temp_path.unlink(missing_ok=True)
            return Response(data, media_type=media_type, headers=headers)
        return FileResponse(
            store.dataset_file(dataset, "workbooks", f"{file}.xlsx"),
            media_type=media_type,
            filename=safe_filename(source.get("name") or f"底表{file}.xlsx"),
            headers={"Cache-Control": "no-store"},
        )

    @app.api_route("/", methods=["GET", "HEAD"])
    @app.api_route("/index.html", methods=["GET", "HEAD"])
    @app.api_route("/" + LEGACY_ENTRY, methods=["GET", "HEAD"])
    def index():
        refresh_source_shell()
        return FileResponse(
            contained_file(web_root, "index.html"),
            media_type="text/html",
            headers={"Cache-Control": "no-store"},
        )

    @app.api_route("/assets/{asset_path:path}", methods=["GET", "HEAD"])
    def asset(asset_path: str):
        relative = Path(asset_path)
        media_type = ASSET_MEDIA_TYPES.get(relative.suffix.lower())
        if media_type is None or any(part.startswith(".") for part in relative.parts):
            raise HTTPException(404, "资源不存在")
        return FileResponse(
            contained_file(web_root, "assets", asset_path),
            media_type=media_type,
            headers={"Cache-Control": "private, max-age=3600"},
        )

    app.include_router(create_annotations_router(
        state_root, lambda: store.catalog().get("subjects", []),
        allowed_origins=allowed_origins,
    ))
    return app
