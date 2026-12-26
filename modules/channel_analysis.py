from __future__ import annotations

import json
import logging
import math
import re
from calendar import monthrange
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path
from tempfile import NamedTemporaryFile

from core.components import kpi, section
from core.excel import (WorkbookStore, _daily_period, _period_sort, _source_date_range, _week_period,
                        clean_text, compact_diagnostic_ranges, compact_text, display_period)
from core.model_identity import campaign_edition
from core.models import Dashboard, SourceRef, Subject


LOGGER = logging.getLogger(__name__)

# 旧批次的冻结基线。新配置仅在车型配置 → 车型资料 → 渠道门店数维护。
# 渠道名称原样对应 Excel 的“分类”列，不做别名归类。
# 显式设为 0 的渠道在看板中隐藏；未配置不等于 0，仍保留原始分类。
CHANNEL_STORE_COUNTS = {
    "问界": {"问界用户中心": 374, "鸿蒙智行用户中心": 28, "华为旗舰店": 11,
           "华为授权体验店": 131, "华为智能生活馆": 425},
    "智界": {"智界用户中心": 48, "鸿蒙智行用户中心": 334, "华为旗舰店": 11,
           "华为授权体验店": 129, "华为智能生活馆": 388},
    "尊界": {"鸿蒙智行用户中心": 157, "华为旗舰店": 7, "华为授权体验店": 3,
           "华为智能生活馆": 35, "尊界用户中心": 9, "智界用户中心": 1, "问界用户中心": 2},
    "尚界": {"尚界用户中心": 221, "鸿蒙智行用户中心": 259, "华为旗舰店": 13,
           "华为授权体验店": 153, "华为智能生活馆": 450},
    "享界": {"享界用户中心": 14, "鸿蒙智行用户中心": 344, "华为旗舰店": 11,
           "华为授权体验店": 100, "华为智能生活馆": 387},
}
# 兼容旧批次的主体覆盖。优先级：车型自身 > 父品牌覆盖 > 品牌配置。
# 集团各渠道按品牌生效配置相加（含品牌覆盖，共用门店也累加）；
# 不叠加车型覆盖，也不单独设置集团覆盖。
CHANNEL_STORE_COUNTS_BY_SUBJECT: dict[str, dict[str, int | float | None]] = {}

_FIELDS = {("门店类型", "数量"): "count", ("门店类型", "占比"): "share",
           ("门店类型", "贡献门店数"): "active_count",
           ("贡献订单门店数", "数量"): "active_count"}
_AGGREGATE = re.compile(r"总计|合计|汇总|累计|近\s*\d+\s*(?:天|日|周|月)")


def _number(value, *, rate=False, number_format="") -> float | None:
    """Unknown cells stay unknown; genuine numeric zero is never discarded."""
    if value is None or isinstance(value, bool):
        return None
    percent = False
    if isinstance(value, str):
        text = clean_text(value).replace(",", "").replace("，", "")
        percent = text.endswith(("%", "％"))
        if percent:
            if not rate:
                return None
            text = text[:-1].strip()
        if not re.fullmatch(r"\+?(?:\d+(?:\.\d*)?|\.\d+)", text):
            return None
        value = text
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(number) or number < 0:
        return None
    if rate:
        if percent or ("%" not in number_format and "％" not in number_format and number > 1.5):
            number /= 100
        if number > 1:
            return None
    return number


def _period_columns(sheet, grain):
    period_label = _daily_period if grain == "day" else display_period
    columns = {}
    for column in range(4, sheet.max_column + 1):
        cell = sheet.cell(1, column)
        period = period_label(cell.value, cell.number_format)
        if period and not _AGGREGATE.search(period):
            columns[column] = period
    return columns


def _channel_rows(sheet):
    metric = stat = ""
    for row in range(2, sheet.max_row + 1):
        metric = clean_text(sheet.cell(row, 1).value) or metric
        stat = clean_text(sheet.cell(row, 2).value) or stat
        channel = clean_text(sheet.cell(row, 3).value)
        field = _FIELDS.get((metric, stat))
        if not field or not channel or channel in {"数量", "总计", "合计", "汇总"}:
            continue
        yield row, channel, field, (2 if stat == "贡献门店数" else 1)


def _parse_channels(sheet, grain):
    columns = _period_columns(sheet, grain)
    periods = sorted(set(columns.values()), key=_period_sort)
    parsed = {period: {} for period in periods}
    # Weekly/monthly contributing-store counts are distinct counts, not sums of store-days.
    source_rows = [row for row in _channel_rows(sheet) if grain == "day" or row[2] != "active_count"]
    # Only the original 门店类型 block defines categories and their order.
    # Legacy contributing-store rows can fill matching names, never add aliases.
    channels = list(dict.fromkeys(channel for _, channel, field, priority in source_rows
                                  if field != "active_count" or priority == 2))
    priorities = {}
    # Merged sheets manufacture blank cells where a physical row/period never
    # existed. Only an actual new-format cell (including a blank) overrides the
    # legacy value; a newer export must not erase old-format historical periods.
    matches = getattr(sheet, "_source_matches", None)
    new_cells = None
    if matches and grain == "day":
        new_cells = set()
        for _, original in matches:
            source_periods = _period_columns(original, grain).values()
            for _, channel, field, priority in _channel_rows(original):
                if field == "active_count" and priority == 2:
                    new_cells.update((period, channel) for period in source_periods)
    for row, channel, field, priority in source_rows:
        if channel not in channels:
            continue
        for column, period in columns.items():
            key = period, channel, field
            if field == "active_count" and priority == 2 and new_cells is not None and (period, channel) not in new_cells:
                continue
            if priority < priorities.get(key, 0):
                continue
            priorities[key] = priority
            cell = sheet.cell(row, column)
            parsed[period].setdefault(channel, {})[field] = _number(
                cell.value, rate=field == "share", number_format=cell.number_format)
    return channels, parsed


def seed_channel_stores(data_dir):
    """Expose legacy values once for migration, outside the web and batch directories."""
    root = data_dir.resolve().parent
    if root.name != "orderiq":
        return
    path = root / "channel-stores-legacy.json"
    if path.exists():
        return
    root.mkdir(parents=True, exist_ok=True)
    baseline = {brand: dict(counts) for brand, counts in CHANNEL_STORE_COUNTS.items()}
    for name, overrides in CHANNEL_STORE_COUNTS_BY_SUBJECT.items():
        baseline.setdefault(name, {}).update(overrides)
    with NamedTemporaryFile(dir=root, delete=False, encoding="utf-8", mode="w") as stream:
        json.dump(baseline, stream, ensure_ascii=False)
    Path(stream.name).replace(path)


@lru_cache(maxsize=3)
def _published_stores(payload):
    edition = json.loads(payload)
    periods = edition.get("channelStorePeriods", {})
    if not isinstance(periods, dict) or (periods and "channelStores" not in edition):
        raise ValueError("已发布的渠道门店数分期无效，请在车型配置中核对")
    if "channelStores" not in edition:
        return [(date.min, None)]
    timeline = [(date.min, edition["channelStores"])]
    for key in sorted(periods):
        try:
            start = date.fromisoformat(key)
            if start.isoformat() != key:
                raise ValueError
        except ValueError:
            raise ValueError(f"渠道门店数生效日期无效：{key}") from None
        timeline.append((start, periods[key]))
    for _, stores in timeline:
        if not isinstance(stores, dict) or any(
            not subject.strip() or not isinstance(counts, dict)
            or any(not key.strip() or type(n) is not int or not 0 <= n <= 9007199254740991 for key, n in counts.items())
            for subject, counts in stores.items()
        ):
            raise ValueError("已发布的渠道门店数无效，请在车型配置中核对")
    return timeline


def _store_counts(subject, published=None):
    brands = CHANNEL_STORE_COUNTS if published is None else published
    overrides = CHANNEL_STORE_COUNTS_BY_SUBJECT if published is None else published
    if subject.type == "group":
        counts = {}
        brand_keys = list(CHANNEL_STORE_COUNTS)
        if published is not None:
            for key in published:
                if re.fullmatch(r"[\u4e00-\u9fff]{1,3}界", compact_text(key)) and key not in brand_keys:
                    brand_keys.append(key)
        for brand in brand_keys:
            for name, value in _store_counts(Subject(brand, brand, "brand"), published).items():
                number = _number(value)
                previous = counts.get(name, 0)
                counts[name] = previous + number if previous is not None and number is not None else None
        return counts
    brand = subject.parent if subject.type == "generation" else subject.name if subject.type == "brand" else None
    counts = dict(next((value for key, value in brands.items()
                        if brand and compact_text(key) == compact_text(brand)), {}))
    subjects = ([subject.parent] if subject.type == "generation" and subject.parent else []) + [subject.name]
    for name in subjects:
        override = next((value for key, value in overrides.items()
                         if compact_text(key) == compact_text(name)), {})
        counts.update(override)
    return counts


def _period_bounds(grain, period, cutoff):
    """Calendar days included in a report column. A rolling daily sheet is not a start date."""
    if grain == "day":
        day = date.fromisoformat(period)
        return day, day
    if grain == "week":
        week = _week_period(period)
        if not week:
            raise ValueError(period)
        first, last = week[1:3]
    else:
        match = re.fullmatch(r"(\d{2}|\d{4})[-/.年](\d{1,2})月?(?:[-/.]\d{1,2})?", period)
        if not match:
            raise ValueError(period)
        year = int(match[1]) + (2000 if len(match[1]) == 2 else 0)
        month = int(match[2])
        first = date(year, month, 1)
        last = date(year, month, monthrange(year, month)[1])
    if cutoff and first <= cutoff < last:
        last = cutoff
    return first, last


def _store_basis(timeline, grain, period, cutoff):
    """Weight snapshots by covered calendar days. Missing counts cannot be treated as zero."""
    if len(timeline) == 1:
        return timeline[0][1]
    try:
        first, last = _period_bounds(grain, period, cutoff)
    except ValueError:
        LOGGER.warning("无法识别渠道分析周期 %s，门店数及相关比率留空", period)
        return {}
    parts = []
    end = last.toordinal() + 1
    for start, counts in reversed(timeline):
        if start > last:
            continue
        begin = max(start, first).toordinal()
        parts.append((end - begin, counts))
        end = begin
        if start <= first:
            break
    if len(parts) == 1:
        return parts[0][1]
    days = (last - first).days + 1
    means = {}
    for channel in dict.fromkeys(name for _, counts in parts for name in counts):
        values = [(duration, _number(counts.get(channel))) for duration, counts in parts]
        if any(n is None for _, n in values):
            means[channel] = None
        else:
            means[channel] = math.fsum(duration * n for duration, n in values) / days
    return means


def _delta(current, previous):
    return current - previous if current is not None and previous is not None else None


def _complete_sum(rows, field):
    values = [row[field] for row in rows]
    return sum(values) if values and all(value is not None for value in values) else None


def _daily_window(daily, grain, period, cutoff):
    """Only use a complete ISO week or month through the report cutoff, including zero days."""
    if not daily:
        return []
    try:
        first, last = _period_bounds(grain, period, cutoff)
        return [daily[(first + timedelta(days=i)).isoformat()] for i in range((last - first).days + 1)]
    except (KeyError, ValueError):
        return []


def _apply_daily_metrics(row, days):
    """The period order count is the capacity fallback. Distinct store counts never are."""
    if not days:
        return
    orders = _complete_sum(days, "count")
    if orders is not None:
        row["daily_order_sum"] = orders
        row["productivity"] = orders / row["store_count"] if row["store_count"] else None

    active = _complete_sum(days, "active_count")
    if active is None:
        return
    row["active_count"] = active / len(days)
    stores = _complete_sum(days, "store_count")
    if not stores or not row["store_count"]:
        return
    # A closed day with zero sales counts as a calendar day. An impossible daily count
    # cannot be hidden by other days or channels with spare capacity.
    if any(day["active_rate"] is None and not day["store_count"] == day["active_count"] == 0 for day in days):
        return
    row["active_store_days"] = active
    row["store_days"] = stores
    row["active_rate"] = active / stores


def _totals(rows, configured, *, daily):
    count = _complete_sum(rows, "count")
    active = _complete_sum(rows, "active_count") if daily else None
    denominators = [_number(value) for value in configured.values()]
    total = sum(denominators) if denominators and all(value is not None for value in denominators) else None
    # Include every configured channel in the denominator, even if its source
    # row is absent. An unconfigured channel with activity leaves coverage unknown.
    for row in rows:
        no_activity = row["active_count"] == 0 or (not daily and row["active_count"] is None)
        if row["store_count"] is None and (row["count"] != 0 or not no_activity):
            total = None
            break
    inconsistent = daily and any(row["active_count"] is not None and row["store_count"] is not None
                                 and row["active_count"] > row["store_count"] for row in rows)
    return {"count": count, "active_count": active, "store_count": total,
            "active_rate": active / total if active is not None and total and not inconsistent else None,
            "productivity": count / total if count is not None and total else None}


class ChannelAnalysisModule:
    id = "channel_analysis"
    label = "渠道分析"

    def build(self, store: WorkbookStore, subject: Subject) -> Dashboard | None:
        views, sources = {}, []
        inconsistencies = {}
        edition = campaign_edition(store.input_dir)
        published = _published_stores(edition.payload) if edition is not None else [(date.min, None)]
        timeline = [(start, _store_counts(subject, stores)) for start, stores in published]
        cutoff = daily_source = None
        daily = {}
        for grain in ("day", "week", "month"):
            found = store.find_subject_sheet("大定选配比例", subject.name, grain)
            if not found:
                continue
            item, sheet = found
            channels, parsed = _parse_channels(sheet, grain)
            if not channels or not any(value is not None for period in parsed.values()
                                       for row in period.values() for value in row.values()):
                continue
            is_day = grain == "day"
            source = SourceRef(item.path.name, sheet.title, "门店类型（数量 / 占比 / 贡献门店数，兼容原贡献订单门店数）"
                               if is_day else "门店类型（数量 / 占比）")
            sources.append(source)
            periods = list(parsed)
            # A later populated column closes earlier periods even if by天 ends sooner.
            latest = next((p for p in reversed(periods) if any(
                row.get("count") is not None or row.get("active_count") is not None
                for row in parsed[p].values())), None)
            if is_day:
                daily_source = source
                if latest:
                    try:
                        cutoff = date.fromisoformat(latest)
                    except ValueError:
                        pass
            else:
                # A subject may have stopped selling before the workbook's actual cutoff.
                sources_found = getattr(sheet, "_source_matches", None) or [(item, sheet)]
                for source_item, _ in sources_found:
                    bounds = _source_date_range(source_item)
                    if bounds and (cutoff is None or bounds[1] > cutoff):
                        cutoff = bounds[1]
            history, previous = [], {}
            for period, values in parsed.items():
                through = cutoff if period == latest else None
                configured = _store_basis(timeline, grain, period, through)
                window = _daily_window(daily, grain, period, through) if not is_day else []
                rows = []
                for channel in channels:
                    original = values.get(channel, {})
                    count, share, active = (original.get(field) for field in ("count", "share", "active_count"))
                    total = _number(configured.get(channel))
                    denominator = total if total is not None and total > 0 else None
                    inconsistent = active is not None and total is not None and active > total
                    if inconsistent:
                        issue = inconsistencies.setdefault(channel, {"periods": {}, "sources": [], "examples": [], "count": 0})
                        issue["count"] += 1
                        issue["periods"].setdefault(grain, []).append(period)
                        if source not in issue["sources"]:
                            issue["sources"].append(source)
                        if len(issue["examples"]) < 3:
                            issue["examples"].append(
                                f"{period}: 留存大定={count}, 出单门店={active}, 总门店={total}")
                    row = {"channel": channel, "count": count, "share": share, "store_count": total,
                           "active_count": active,
                           "active_rate": active / denominator if active is not None and denominator and not inconsistent else None,
                           "productivity": count / denominator if count is not None and denominator else None}
                    if window and all(channel in items for items, _ in window):
                        _apply_daily_metrics(row, [items[channel] for items, _ in window])
                    prior = previous.get(channel, {})
                    for field in ("count", "share", "active_rate", "productivity"):
                        row[f"previous_{field}"] = prior.get(field)
                        row[f"{field}_change"] = _delta(row[field], prior.get(field))
                    rows.append(row)
                totals = _totals(rows, configured, daily=is_day)
                previous = {row["channel"]: row for row in rows}
                if is_day:
                    daily[period] = (previous, totals)
                elif window and all(items.keys() == previous.keys() for items, _ in window):
                    _apply_daily_metrics(totals, [day for _, day in window])
                history.append({"period": period, "rows": rows, "totals": totals})

            pages = {}
            basis = "当日门店数" if is_day else "日均门店数"
            active_label = "出单门店数" if is_day else "日均出单门店数"
            rate_label = "出单率" if is_day else "日均出单率"
            rate_note = "出单门店数 / 当日门店数" if is_day else "逐日出单门店数之和 / 逐日门店数之和"
            for entry in history:
                period, rows = entry["period"], entry["rows"]
                totals = entry["totals"]
                count, active, rate, productivity = (totals[key] for key in ("count", "active_count", "active_rate", "productivity"))
                capacity_source = daily_source if "daily_order_sum" in totals else source
                orders_label = "逐日留存大定之和" if "daily_order_sum" in totals else "留存大定"
                pages[period] = {
                    "kpis": [
                        kpi("渠道留存大定", count, "单", "门店类型原始数量合计", "blue"),
                        kpi(active_label, active, "家", "当日贡献订单门店" if is_day else "逐日出单门店数之和 / 天数", "green"),
                        kpi(rate_label, rate * 100 if rate is not None else None, "%", rate_note, "purple"),
                        kpi("单店产能", productivity, "单/店", f"{orders_label} / {basis}", "orange"),
                    ],
                    "sections": [section("channel_panel", title,
                                         {"metric": metric, "period": period, "rows": rows, "history": history,
                                          "totals": totals, "store_basis": basis, "daily_average": not is_day},
                                         meta, source=panel_source)
                                 for metric, title, meta, panel_source in (
                                     ("sales", "各渠道留存大定及占比", "直接读取门店类型原始数量和占比", source),
                                     ("stores", "贡献订单门店" if is_day else "日均出单门店", rate_note, daily_source),
                                     ("capacity", "单店产能", f"{orders_label} / 该渠道{basis}", capacity_source))],
                }
            views[grain] = {"periods": periods, "default_period": periods[-1], "pages": pages}
        grain_labels = {"day": "日", "week": "周", "month": "月"}
        for channel, issue in inconsistencies.items():
            periods = "；".join(f"{grain_labels[grain]}="
                               f"{compact_diagnostic_ranges(values)}（{len(values)}项）"
                               for grain, values in issue["periods"].items())
            locations = "；".join(f"{source.file} / Sheet={source.sheet}" for source in issue["sources"])
            LOGGER.warning("[渠道门店数据不一致] 主体=%s | 渠道=%s | 共%d项 | 全部周期=%s | 来源=%s | 示例=%s | 处理=相关出单比例留空",
                           subject.name, channel, issue["count"], periods, locations, "；".join(issue["examples"]))
        return Dashboard(self.id, subject.id, views, sources) if views else None
