"""Project business records into the dashboard's in-memory table interface.

These views have no file backing. Raw rows, charts and downloads refer to exactly
the same published report. Dates, option counts and ratios stay typed.
"""
from collections import defaultdict
import hashlib
import json
import math
import re
from typing import NamedTuple

from .excel import WorkbookView
from .order_reports import iter_series


_GRAINS = {"day": "天", "week": "周", "month": "月", "hour": "时"}
_TOTALS = {"total": "总计", "last28": "近28天"}
_PERCENT = "0.00%"


class _Cell(NamedTuple):
    value: object
    number_format: str = "General"


class ReportTable:
    """Keep dense values by row, without allocating an Excel cell per observation."""

    def __init__(self, series, suffix, subject_suffix=""):
        self.title = series["name"] + suffix
        self._suffix = suffix
        self._subject_suffix = subject_suffix
        # subject_suffix distinguishes co-existing grains of the same subject (e.g. funnel week vs month).
        self.subject = series["name"] + subject_suffix
        self.subject_key = series["subject_key"]
        self.scope = series["scope"]
        self.brand = series["brand"]
        self.members = series["member"]
        self.phase = series["phase"]
        self.phase_label = series["phase_label"]
        self.rows = []
        self.formats = {}
        self.max_column = 0

    @property
    def max_row(self):
        return len(self.rows)

    def append(self, values, *, percent_from=None, rates=()):
        row = tuple(values)
        self.rows.append(row)
        self.max_column = max(self.max_column, len(row))
        if percent_from or rates:
            self.formats[len(self.rows)] = range(percent_from, len(row)+1) if percent_from else rates

    def cell(self, row, column):
        values = self.rows[row-1] if row <= len(self.rows) else ()
        value = values[column-1] if column <= len(values) else None
        return _Cell(value, _PERCENT if column in self.formats.get(row, ()) else "General")

    def iter_rows(self, *, values_only):
        for r in range(1, self.max_row+1):
            yield tuple(self.rows[r-1]) if values_only else tuple(
                self.cell(r, c) for c in range(1, self.max_column+1))

    def displayed(self):
        from .excel_format import format_excel_value
        for r, row in enumerate(self.rows, 1):
            rates = self.formats.get(r, ())
            yield [format_excel_value(value, _PERCENT) if c in rates and value is not None
                   else value if value is not None else "" for c, value in enumerate(row, 1)]


def _label(key):
    if key in _TOTALS:
        return _TOTALS[key]
    if len(key) == 8 and key[4:6] == "-W":
        return key[2:4] + "WK" + key[6:]
    if len(key) == 7 and key[4] == "-":
        return key[2:]
    return key


def _details(s):
    return [p for p in s["period"] if p["period_key"] not in _TOTALS and p["status"] == "observed"]


def _by(s):
    return " by" + _GRAINS[s["grain"]]


def _mix(s):
    sheet = ReportTable(s, _by(s))
    periods = [p for p in s["period"] if p["status"] == "observed"]
    sheet.append(["指标", "统计类型", "分类", *(_label(p["period_key"]) for p in periods)])
    # Board calculations consume normalized facts directly. Row projection below
    # is shared only by the raw viewer and the legacy channel breakdown.
    sheet.mix_data = {_label(p["period_key"]): {"metrics": {}, "structures": {}} for p in _details(s)}
    facts = {(f["item_no"], f["period_no"]): f for f in s["mix"]}
    items = {i["item_no"] for i in s["mix_item"]}
    if any(f["item_no"] not in items for f in s["mix"]):
        raise ValueError("选配事实缺少字典项")
    for item in sorted(s["mix_item"], key=lambda t: t["item_no"]):
        row = [facts.get((item["item_no"], p["period_no"]), {}) for p in periods]
        metric = item["dimension"]
        for p, fact in zip(periods, row):
            if not fact or p["period_key"] in _TOTALS:
                continue
            data = sheet.mix_data[_label(p["period_key"])]
            if item["role"] == "kpi" and fact["quantity"] is not None:
                data["metrics"][metric] = fact["quantity"]
            elif item["role"] == "option":
                data["structures"].setdefault(metric, []).append({
                    "label": item["label"], "share": fact["share"], "count": fact["quantity"],
                    "basis": item.get("basis"), "base_count": fact["base_count"],
                })
        if item["role"] == "kpi":
            sheet.append([metric, "数量", "数量", *(f.get("quantity") for f in row)])
            continue
        if item["role"] == "subtotal":
            sheet.append([metric, "小计", item["label"], *(f.get("quantity") for f in row)])
            continue
        for field, label in (("quantity", "数量"), ("share", "占比"), ("stores", "贡献门店数"),
                             ("base_count", "分母")):
            if field not in ("quantity", "share") and not any(f.get(field) is not None for f in row):
                continue
            sheet.append([metric, label, item["label"], *(f.get(field) for f in row)],
                         percent_from=4 if field == "share" else None)
    yield sheet


def _cancel(s):
    grain = s["grain"]
    suffix = {"hour": "_小订分时退订", "day": "_日度退订", "all": "_选配退订"}[grain]
    sheet = ReportTable(s, suffix + (f"第{s['phase']}期" if s["phase"] else ""))
    if grain == "all":
        groups = defaultdict(list)
        for row in sorted(s["cancel_option"], key=lambda r: r["sort_no"]):
            groups[row["dimension"]].append(row)
        for dimension, rows in groups.items():
            sheet.append([dimension + "退订比例"])
            sheet.append([dimension, "小订数", "总退订数", "小订后退订比例", "大定后退订比例", "总退订比例"])
            for row in rows:
                sheet.append([row[k] for k in ("label", "small_orders", "cancelled", "small_cancel_rate",
                                                "order_cancel_rate", "cancel_rate")], percent_from=4)
        yield sheet
        return
    versions = sorted({r["version"] for r in s["cancel_version"]})
    values = {(r["period_no"], r["version"]): r["cancel_rate"] for r in s["cancel_version"]}
    columns = (["小订日期", "小订小时", "小订数", "总退订数"] if grain == "hour" else
               ["取消日期", "当日小订后退订", "当日大定后退订", "当日退订数", "累计小订退", "累计大定退", "累计退订数"])
    sheet.append([*columns, "整体 - 小订订单 %", "整体 - 小订转大定 %", "整体 - 小订退 %",
                  "整体 - 大定退 %", "整体 - 总退 %", *versions])
    facts = {r["period_no"]: r for r in s["cancel_" + grain]}
    for period in _details(s):
        key, no = period["period_key"], period["period_no"]
        f = facts.get(no)
        if not f:
            continue
        if grain == "hour":
            fields = [key[:10], int(key[11:13]), f["small_orders"], f["cancelled"]]
        else:
            fields = [key, f["small_cancel"], f["order_cancel"], f["cancelled"],
                      f["small_cancel_cum"], f["order_cancel_cum"], f["cancelled_cum"]]
        sheet.append([*fields, f["small_share"], f["conversion_rate"], f["small_cancel_rate"],
                      f["order_cancel_rate"], f["cancel_rate"], *(values.get((no, v)) for v in versions)],
                     percent_from=len(columns)+1)
    yield sheet


def _launch(s):
    sheet = ReportTable(s, _by(s) + f"第{s['phase']}期")
    periods = _details(s)
    sheet.append(["周期", *(p["period_key"] for p in periods)])
    sheet.append(["时间", *(p["start_at"] for p in periods)])
    facts = {f["period_no"]: f for f in s["launch"]}
    rows = [facts.get(p["period_no"], {}) for p in periods]
    for field, label in (("converted", "小订转大定"), ("direct", "直接大定"), ("orders", "大定"),
                         ("retained", "留存大定"), ("locked", "交车锁单"), ("delivered", "已交付")):
        sheet.append(["当日" + label + "数量", *(r.get(field) for r in rows)])
        sheet.append(["累计" + label + "数量", *(r.get(field + "_cum") for r in rows)])
    for field, label in (("small_conversion_rate", "累计小订转化率"),
                         ("order_conversion_rate", "累计大定转化率"), ("direct_progress", "直接大定进度")):
        sheet.append([label, *(r.get(field) for r in rows)], percent_from=2)
    yield sheet


def _funnel(s):
    from modules.conversion import STAGES
    # Same-subject funnel week/month views carry "#月" on the month series key while sharing the same name in DB.
    subject_suffix = "_" + _GRAINS[s["grain"]] if s["subject_key"].endswith("#月") else ""
    sheet = ReportTable(s, _by(s), subject_suffix)
    sheet.append(["周期", *STAGES, "大定到交车锁单天数", "交车锁单到交付天数"])
    sheet.append(["", *(["数量"] * len(STAGES)), "天", "天"])
    facts = {r["period_no"]: r for r in s["funnel"]}
    for p in _details(s):
        row = facts.get(p["period_no"])
        if row:
            sheet.append([_label(p["period_key"]), *(row[k] for k in (
                "orders", "retained", "sales_locked", "delivery_locked", "shipped", "arrived",
                "delivered", "order_to_lock_days", "lock_to_delivery_days"))])
    yield sheet

def _sku(s):
    periods = _details(s)
    nos = [p["period_no"] for p in periods]
    total = next((p["period_no"] for p in s["period"] if p["period_key"] == "total"), None)
    labels = [_label(p["period_key"]) for p in periods]
    sku = ReportTable(s, "_SKU")
    sku.append(["SKU 编码", "版本中文名称", "外饰", "内饰", "轮毂套件", *labels, "总计占比",
                "累计锁单", *labels, "总计", "销量排名", *labels, "总计"])
    lookup = {(r["item_no"], r["period_no"]): r for r in s["sku"]}
    groups = defaultdict(dict)
    for r in s["top"]:
        groups[r["grouping"]][r["top_n"], r["period_no"]] = r
    tops = groups.pop("sku", {})
    items = sorted(s["sku_item"], key=lambda item: item["item_no"])
    n = len(nos)
    rates = (*range(6, n+7), *range(n+8, 2*n+9))
    sku.sales_ranks = {}
    ranks = sorted({k[0] for k in tops})
    for index in range(max(len(items), len(ranks))):
        fields = [None] * (n+6)
        ranking = [None] * (n+2)
        if index < len(items):
            item = items[index]
            facts = [lookup.get((item["item_no"], no), {}) for no in (*nos, total)]
            fields = [item["code"], item["version"], item["exterior"], item["interior"], item["wheel"],
                      *(f.get("share") for f in facts)]
            ranking = [item["code"], *(f.get("sales_rank") for f in facts)]
            if nos:
                sku.sales_ranks[item["code"]] = facts[-2].get("sales_rank")
        rank = ranks[index] if index < len(ranks) else None
        label = f"TOP{rank}" if rank else None
        sku.append([*fields, label, *(tops.get((rank, no), {}).get("cumulative_share") for no in (*nos, total)),
                    *ranking], rates=rates)
    yield sku

    combo = ReportTable(s, "_组合")
    dimensions = {"exterior": "外饰", "interior": "内饰", "wheel": "轮毂"}
    blocks = []
    for grouping, data in groups.items():
        keys = grouping.split("_")
        dims = [dimensions[k] for k in keys]
        block = [["配置组合_" + " × ".join(dims)], ["累计锁单", *dims, *labels, "总计"]]
        for rank in sorted({key[0] for key in data}):
            latest = data.get((rank, nos[-1] if nos else total), {})
            block.append([f"TOP{rank}", *(latest.get(k) for k in keys),
                          *(data.get((rank, no), {}).get("cumulative_share") for no in (*nos, total))])
        blocks.append((block, len(dims)))
    for index in range(max((len(b) for b, _ in blocks), default=0)):
        values, percents = [], []
        for block, size in blocks:
            width = len(block[1])
            if index >= 2:
                percents.extend(range(len(values)+size+2, len(values)+width+1))
            row = block[index] if index < len(block) else []
            values.extend(row + [None]*(width-len(row)))
        combo.append(values, rates=percents)
    if not blocks:
        combo.append(["累计锁单", *labels, "总计"])
    yield combo


def _fee(s):
    bands = sorted(s["fee_band"], key=lambda b: b["band_no"])
    periods = sorted(s["period"], key=lambda p: p["period_key"] == "total")
    columns = [(p, b) for p in periods for b in bands]
    rights = next(iter(s["fee_rights"]), {})
    amounts = {(a["period_no"], a["version"]): a for a in s["fee_amount"]}
    versions = dict.fromkeys(a["version"] for a in sorted(s["fee_amount"],
                             key=lambda a: (not a["version"], a["sort_no"])))
    has_penetration = (
        any(v["basis"] == "penetration" for v in s["fee_volume"])
        or any(r["basis"] == "penetration" for r in s["fee_rate"])
    )
    has_paid = (
        any(v["basis"] == "paid" for v in s["fee_volume"])
        or any(r["basis"] == "paid" for r in s["fee_rate"])
    )
    emit_penetration = has_penetration or (bool(amounts) and not has_paid and s["scope"] != "brand")
    for basis, title in (("penetration", "_选配渗透率"), ("paid", "_付费选配占比")):
        if basis == "penetration" and not emit_penetration:
            continue
        if basis == "paid" and not has_paid:
            continue
        volume = {(v["period_no"], v["band_no"]): v["orders"] for v in s["fee_volume"] if v["basis"] == basis}
        sheet = ReportTable(s, title)
        sheet.append(["权益金额", rights["credit_fen"]/100 if rights.get("credit_fen") is not None else None])
        sheet.append(["权益内容", rights.get("terms")])
        sheet.append(["一级指标", "二级指标", *(_label(p["period_key"]) if b is bands[0] else None for p, b in columns)])
        sheet.append(["", "", *("汇总" if b["band_kind"] == "total" else b["label"] for _, b in columns)])
        sheet.append(["订单量", "总计", *(volume.get((p["period_no"], b["band_no"])) for p, b in columns)])
        sheet._order_analysis_option_layout = (3, 4, 5)
        rates = {(r["item_no"], r["period_no"], r["band_no"]): r["rate"]
                 for r in s["fee_rate"] if r["basis"] == basis}
        rate_items = {item_no for item_no, _, _ in rates}
        for item in sorted(s["fee_item"], key=lambda i: i["item_no"]):
            if item["item_no"] not in rate_items:
                continue
            sheet.append([item["category"], item["label"],
                          *(rates.get((item["item_no"], p["period_no"], b["band_no"])) for p, b in columns)],
                         percent_from=3)
        if (basis == "penetration" and emit_penetration) or (basis == "paid" and not emit_penetration and bool(amounts)):
            target = next((b for b in bands if b["band_kind"] == "total"), bands[0] if bands else None)
            for version in versions:
                for label, key in (("选配金额", "mean_option_yuan"), ("实际金额", "mean_actual_yuan")):
                    sheet.append([version or "合计", label if version else label + "总计",
                                  *(amounts.get((p["period_no"], version), {}).get(key) if b is target else None
                                    for p, b in columns)])
        yield sheet


def _rankings(series, rankings):
    if series["scope"] == "combined" or not series["brand"]:
        return
    keys = {p["period_no"]: _label(p["period_key"]) for p in series["period"]}
    total_bands = {b["band_no"] for b in series["fee_band"] if b["band_kind"] == "total"}
    for row in series["fee_rank"]:
        if row["band_no"] not in total_bands and len(series["fee_band"]) > 1:
            continue
        label = row["label"]
        if row["rate"] is not None:
            label += f" {row['rate']*100:.8g}%"
        if prices := json.loads(row["prices_fen_json"] or "[]"):
            label += " (" + "/".join(f"{p/100:g}" for p in prices) + ")"
        rankings[series["brand"], row["basis"]][series["name"], row["position"]][keys[row["period_no"]]] = label


def report_view(conn, record):
    kind = record["kind"]
    convert = _mix if kind.endswith("_mix") else {
        "launch": _launch, "cancel": _cancel, "funnel": _funnel, "sku": _sku, "fee": _fee,
    }[kind]
    sheets = []
    rankings = defaultdict(lambda: defaultdict(dict))
    for series in iter_series(conn, record):
        sheets.extend(convert(series))
        if kind == "fee":
            _rankings(series, rankings)
    existing_titles = {sheet.title for sheet in sheets}
    for (brand, basis), rows in rankings.items():
        info = dict(name=brand, brand=brand, scope="brand", member=[], subject_key="brand:" + brand,
                    phase=0, phase_label=None)
        suffix = "_选配渗透率排名" if basis == "penetration" else (
            "_付费选配占比排名" if f"{brand}_付费选配占比" in existing_titles else "_付费选配占比"
        )
        sheet = ReportTable(info, suffix)
        periods = sorted({p for values in rows.values() for p in values}, key=lambda p: (p == "总计", p))
        sheet.append(["代际", "排名", *periods])
        for (model, rank), values in sorted(rows.items()):
            sheet.append([model, rank, *(values.get(p) for p in periods)])
        sheets.append(sheet)
        existing_titles.add(sheet.title)
    if not sheets or len({sheet.title for sheet in sheets}) != len(sheets):
        raise ValueError(f"{record['file_name']} 无可用数据或主体与期次重名")
    return WorkbookView(sheets)


class SummaryTable:
    """Read-only table view for sales-summary.sqlite3; never enters subject discovery."""

    sheet_state = "visible"

    def __init__(self, title, headers, data_rows, row_types):
        self.title = title
        self.headers = tuple(headers)
        self.rows = [self.headers, *data_rows]
        self._types = row_types
        self.max_row = len(self.rows)
        self.max_column = max((len(row) for row in self.rows), default=0)

    def displayed(self):
        yield [str(value) if value is not None else "" for value in self.headers]
        for values, types_map in zip(self.rows[1:], self._types):
            out = []
            for col_idx, value in enumerate(values):
                if value is None:
                    out.append("")
                else:
                    cell_type = types_map.get(str(col_idx))
                    if cell_type == "bool":
                        out.append("TRUE" if value else "FALSE")
                    elif cell_type in ("datetime", "date") and isinstance(value, str):
                        out.append(value[:-9] if value.endswith("T00:00:00") else value.replace("T", " "))
                    elif isinstance(value, float) and not math.isfinite(value):
                        out.append("")
                    else:
                        out.append(value)
            yield out


def forecast_summary_view(conn, expected_version=None):
    version_row = conn.execute("PRAGMA user_version").fetchone()
    if not version_row or version_row[0] != 2:
        raise ValueError("不支持的销量汇总数据库版本")
    editions = conn.execute("SELECT signature, contents_sha256 FROM _forecast_edition").fetchall()
    if len(editions) != 1:
        raise ValueError("销量汇总数据库版本记录无效")
    signature, contents_sha256 = editions[0]
    if not isinstance(signature, str) or not signature or not isinstance(contents_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", contents_sha256):
        raise ValueError("销量汇总数据库校验信息无效")
    if expected_version is not None and f"fs2:{contents_sha256}" != expected_version:
        raise ValueError("销量数据汇总已变更，等待下次刷新")
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    meta_rows = conn.execute("SELECT name, headers, types, rows FROM _forecast_sheets ORDER BY rowid").fetchall()
    if not meta_rows:
        raise ValueError("销量汇总数据库缺少工作表目录")
    sheets = []
    # The publisher seals the ordered directory entries and stored rows as JSON lines.
    # Check them during the existing read, never during the minute-by-minute scan.
    digest = hashlib.sha256()

    def include(record):
        digest.update(json.dumps(record, ensure_ascii=False, allow_nan=False).encode("utf-8"))
        digest.update(b"\n")

    for entry in meta_rows:
        include(entry)
        name, headers_json, _, expected_rows = entry
        if name not in tables or not isinstance(expected_rows, int) or expected_rows < 1:
            raise ValueError(f"销量汇总工作表目录无效：{name}")
        headers = json.loads(headers_json)
        if not isinstance(headers, list) or not headers:
            raise ValueError(f"销量汇总工作表表头无效：{name}")
        quoted = '"' + name.replace('"', '""') + '"'
        data_rows = []
        row_types = []
        for number, row in enumerate(conn.execute(f"SELECT * FROM {quoted} ORDER BY _excel_row"), 2):
            if row[0] != number or len(row) != len(headers) + 2:
                raise ValueError(f"销量汇总数据不完整：{name}")
            include(row)
            types_raw = row[1]
            row_types.append(json.loads(types_raw) if types_raw else {})
            data_rows.append(tuple(row[2:]))
        if len(data_rows) + 1 != expected_rows:
            raise ValueError(f"销量汇总数据不完整：{name}")
        sheets.append(SummaryTable(name, headers, data_rows, row_types))
    if digest.hexdigest() != contents_sha256:
        raise ValueError("销量汇总数据与发布批次校验值不一致")
    return WorkbookView(sheets)
