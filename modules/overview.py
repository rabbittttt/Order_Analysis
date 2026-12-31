from __future__ import annotations

from calendar import monthrange
import logging
import math
import re
from datetime import date, datetime, timedelta, timezone

from core.components import kpi, section
from core.discovery import BRAND_ORDER
from core.excel import AGGREGATE_MARKERS, latest_detail_period, GRAIN_LABELS, WorkbookStore, _week_period, _source_date_range, compact_text, grain_from_sheet, is_aggregate_generation, parse_metric_sheet, sheet_subject, subject_parent, subject_type
from core.model_identity import aggregate_members
from core.models import Dashboard, SourceRef, Subject


COLORS = ["blue", "green", "orange", "purple"]
HISTORY_COLUMNS = ["周期", "大定", "环比", "留存大定", "环比", "交车锁单", "环比", "已交付", "环比"]
HISTORY_FORMATS = ["text", "number", "signed_percent", "number", "signed_percent", "number", "signed_percent", "number", "signed_percent"]
LOGGER = logging.getLogger(__name__)
MODEL_YEAR_PATTERN = re.compile(r"20\d{2}\s*款")


def _metric_value(metrics: dict, *names: str, default: float | None = 0) -> float | None:
    for name in names:
        if name in metrics:
            return metrics[name]
    return default


def _comparable_ranking_counts(current, previous):
    """Missing periods/metrics are unknown, unlike upstream-confirmed sparse zeros."""
    return all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0
               for v in (current, previous)) and previous > 0


def _ranking_value(series, metric, period):
    if isinstance(period, tuple):
        values = [_ranking_value(series, metric, day) for day in period]
        return sum(values) if values and all(v is not None for v in values) else None
    values = series.get(metric, {})
    aliases = ("留存大定", "净大定") if metric == "留存大定" else (metric,)
    if period in values:
        return _metric_value(values[period].get("metrics", {}), *aliases, default=None)
    # Only omitted daily columns inside a physical export mean zero. Do not
    # extend to a new date, bridge gaps between files, or infer missing metrics.
    try:
        day = date.fromisoformat(period)
    except (TypeError, ValueError):
        return None
    return 0 if any(start <= day <= end for start, end in series.get("_daily_coverage", {}).get(metric, [])) else None


def _daily_comparison_source(found, metrics, series):
    if not found:
        return None
    _, sheet = found
    rows = parse_metric_sheet(sheet, numeric_metrics_only=True, include_structures=False)
    ends = []
    for source, original in getattr(sheet, "_source_matches", [found]):
        span = _source_date_range(source)
        if not span:
            continue
        ends.append(span[1])
        labels = {original.cell(r, 1).value for r in range(2, original.max_row + 1)
                  if original.cell(r, 2).value == original.cell(r, 3).value == "数量"}
        for metric in metrics:
            if metric in labels or (metric == "留存大定" and "净大定" in labels):
                series.setdefault("_daily_coverage", {}).setdefault(metric, []).append(span)
    series.update(dict.fromkeys(metrics, rows))
    return max(ends, default=None)


_ROLLING_LENGTHS = {"day": 1, "week": 7, "month": 30}


def _rolling_days(period, grain, cutoff, today, *, allow_lag=False):
    """Two adjacent windows, ending on the last closed day of the selected period."""
    start = _calendar_start(period, grain)
    if not cutoff or not start or start > today:
        return (), ()
    # 周一或月初也可以用截至昨天的两个完整窗口。
    yesterday = today - timedelta(days=1)
    if not allow_lag and cutoff < min(start, yesterday):
        return (), ()
    length = _ROLLING_LENGTHS[grain]
    period_days = monthrange(start.year, start.month)[1] if grain == "month" else length
    end = min(cutoff, yesterday, start + timedelta(days=period_days - 1))
    days = tuple((end - timedelta(days=i)).isoformat() for i in reversed(range(2 * length)))
    return days[length:], days[:length]


def _rolling_comparison(series, metric, windows, length):
    current, previous = (_ranking_value(series, metric, days) for days in windows)
    result = {"status": "unavailable", "days": length}
    if current is None or previous is None:
        return result
    delta = current - previous
    return {**result, "status": "available", "current": current, "previous": previous,
            "delta": delta, "rate": delta / abs(previous) if previous else None,
            "direction": "up" if delta > 0 else "down" if delta < 0 else "flat"}


def _members(store, name):
    info = getattr(store, "report_subjects", {}).get(compact_text(name))
    return [row["name"] for row in info.members] if info else aggregate_members(name)


def _detail_model_names(store):
    return {
        subject_name
        for _, sheet_name in store.all_sheet_names()
        if "图表" not in sheet_name
        and (subject_name := sheet_subject(sheet_name))
        and subject_type(subject_name) == "generation"
        and not is_aggregate_generation(subject_name) and not _members(store, subject_name)
    }


def _group_model_series(store: WorkbookStore, grain: str, *, numeric_only=False) -> dict[str, dict[str, dict]]:
    """读取鸿蒙智行下各车型最新年款的同期留存大定、交车锁单序列。"""
    names = _detail_model_names(store)

    def sort_key(name: str) -> tuple[int, str]:
        brand = subject_parent(name, "generation")
        return (BRAND_ORDER.index(brand) if brand in BRAND_ORDER else len(BRAND_ORDER), name)

    candidates = {}
    latest_years: dict[str, int] = {}
    for name in sorted(names, key=sort_key):
        order_found = store.find_subject_sheet("大定选配比例", name, grain)
        lock_found = store.find_subject_sheet("锁单选配比例", name, grain)
        if not order_found or not lock_found:
            continue
        candidates[name] = (order_found[1], lock_found[1])
        match = MODEL_YEAR_PATTERN.search(name)
        if match:
            model_key = re.sub(r"\s+", "", MODEL_YEAR_PATTERN.sub("", name, count=1)).casefold()
            latest_years[model_key] = max(latest_years.get(model_key, 0), int(match.group()[:4]))
    series: dict[str, dict[str, dict]] = {}
    for name, (order_sheet, lock_sheet) in candidates.items():
        match = MODEL_YEAR_PATTERN.search(name)
        if match:
            model_key = re.sub(r"\s+", "", MODEL_YEAR_PATTERN.sub("", name, count=1)).casefold()
            if int(match.group()[:4]) < latest_years[model_key]:
                continue
        series[name] = {
            "留存大定": parse_metric_sheet(order_sheet, numeric_metrics_only=numeric_only, include_structures=not numeric_only),
            "交车锁单": parse_metric_sheet(lock_sheet, numeric_metrics_only=numeric_only, include_structures=not numeric_only),
        }
    if grain == "day":
        names_by_key = {compact_text(name): name for name in series}
        for keyword, metric in (("大定选配比例", "留存大定"), ("锁单选配比例", "交车锁单")):
            aliases = {"留存大定", "净大定"} if metric == "留存大定" else {metric}
            for item in store.find_all(keyword):
                span = _source_date_range(item)
                if not span:
                    continue
                for sheet in item.workbook.worksheets:
                    name = names_by_key.get(compact_text(sheet_subject(sheet.title)))
                    if not name or "图表" in sheet.title or grain_from_sheet(sheet.title) != "day":
                        continue
                    if any(str(sheet.cell(row, 1).value or "").strip() in aliases
                           and sheet.cell(row, 2).value == "数量" and sheet.cell(row, 3).value == "数量"
                           for row in range(2, sheet.max_row + 1)):
                        series[name].setdefault("_daily_coverage", {}).setdefault(metric, []).append(span)
    return series


def _change_rankings(
    model_series: dict[str, dict[str, dict]],
    period: str,
    previous_period: str | None,
    direction: str,
) -> dict[str, list[dict]]:
    """按环比涨跌幅生成留存大定、交车锁单两张车型榜。"""
    if previous_period is None:
        return {}
    rankings: dict[str, list[dict]] = {}
    for metric in ("留存大定", "交车锁单"):
        rows = []
        for name, series in model_series.items():
            current = _ranking_value(series, metric, period)
            previous = _ranking_value(series, metric, previous_period)
            if not _comparable_ranking_counts(current, previous):
                continue
            if direction == "rise":
                if current <= previous:
                    continue
                rate = (current - previous) / previous
            else:
                if current >= previous:
                    continue
                rate = (previous - current) / previous
            rows.append({"label": name, "rate": rate})
        rows.sort(key=lambda row: (-row["rate"], row["label"]))
        if rows:
            rankings[metric] = [
                {"rank": index, **row}
                for index, row in enumerate(rows[:10], start=1)
            ]
    return rankings


def _drop_rankings(
    model_series: dict[str, dict[str, dict]],
    period: str,
    previous_period: str | None,
) -> dict[str, list[dict]]:
    """按环比跌幅降序生成留存大定、交车锁单两张车型榜。"""
    return _change_rankings(model_series, period, previous_period, "drop")


def _rise_rankings_with_empty(model_series, period, previous_period):
    rankings = _rise_rankings(model_series, period, previous_period)
    for metric in ("留存大定", "交车锁单"):
        if metric in rankings:
            continue
        comparable = False
        for series in model_series.values():
            current = _ranking_value(series, metric, period)
            previous = _ranking_value(series, metric, previous_period)
            comparable |= _comparable_ranking_counts(current, previous)
        rankings[metric] = {"rows": [], "empty_reason": "本期暂无环比上涨车型" if comparable else "暂无可比数据：需要本期实绩及大于0的上期基数"}
    return rankings


def _rise_rankings(
    model_series: dict[str, dict[str, dict]],
    period: str,
    previous_period: str | None,
) -> dict[str, list[dict]]:
    """按环比涨幅降序生成留存大定、交车锁单两张车型榜。"""
    return _change_rankings(model_series, period, previous_period, "rise")


def _chart_metric(chart_data: dict | None, candidates: tuple[str, ...]) -> str | None:
    headline = str((chart_data or {}).get("headline") or "")
    return next((metric for metric in candidates if metric in headline), None)


def _chart_totals(chart_data: dict | None) -> dict[str, float]:
    if not chart_data:
        return {}
    return {
        str(period): total
        for period, total in zip(chart_data.get("periods", []), chart_data.get("totals", []))
        if isinstance(total, (int, float))
    }


def _aggregate_order_trend(store, members, grain, chart, order_data):
    if not _chart_metric(chart, ("留存大定", "净大定")):
        chart = None
    aggregate_counts = {p: _metric_value(row["metrics"], "留存大定", "净大定", default=None)
                        for p, row in order_data.items()}
    periods = chart["periods"] if chart else list(aggregate_counts)
    totals = chart["totals"] if chart else [aggregate_counts[p] for p in periods]
    children = []
    sources = []
    for name in members:
        found = store.find_subject_sheet("大定选配比例", name, grain)
        if found:
            counts = {p: _metric_value(row["metrics"], "留存大定", "净大定", default=None)
                      for p, row in parse_metric_sheet(found[1]).items()}
        else:
            found = store.find_chart_data("大定选配比例", name, grain)
            counts = _chart_totals(found[2]) if found and _chart_metric(found[2], ("留存大定", "净大定")) else {}
        if found:
            sources.append(SourceRef(found[0].path.name, found[1].title, name + "留存大定"))
        children.append(counts)
    series = [{"name": name, "values": []} for name in members]
    for p in periods:
        counts = [child.get(p) for child in children]
        total = sum(counts) if all(v is not None and v >= 0 for v in counts) else None
        for entry, count in zip(series, counts):
            entry["values"].append(count / total if total else None)
    return {**(chart or {}), "periods": periods, "totals": totals, "series": series,
            "image_key": None}, sources


def _calendar_start(label, grain):
    if grain == "week":
        week = _week_period(label)
        return week[1] if week else None
    try:
        if grain == "day":
            return date.fromisoformat(label)
        month = re.fullmatch(r"(\d{2}|\d{4})[-/年](\d{1,2})月?", label)
        if month:
            year = int(month[1])
            return date(year + (2000 if len(month[1]) == 2 else 0), int(month[2]), 1)
    except ValueError:
        pass
    return None


def _continuous_trend(chart, grain):
    if not chart or not chart.get("periods"):
        return chart
    periods = chart["periods"]
    dated = {day: i for i, label in enumerate(periods) if (day := _calendar_start(label, grain)) is not None}
    if not dated:
        return chart
    labels, indices = [], []
    day, last = min(dated), max(dated)
    month_format = "%Y-%m" if re.match(r"^\d{4}", periods[dated[day]]) else "%y-%m"
    while True:
        i = dated.get(day)
        indices.append(i)
        if i is not None:
            labels.append(periods[i])
        elif grain == "week":
            year, week, _ = day.isocalendar()
            labels.append(f"{year % 100:02d}WK{week:02d}")
        else:
            labels.append(day.strftime(month_format) if grain == "month" else day.isoformat())
        if day == last:
            break
        if grain == "month":
            day = date(day.year + (day.month == 12), day.month % 12 + 1, 1)
        else:
            day += timedelta(days=7 if grain == "week" else 1)

    def aligned(values):
        return [values[i] if i is not None and i < len(values) and values[i] is not None else 0 for i in indices]

    result = {**chart, "periods": labels, "totals": aligned(chart["totals"]),
              "series": [{**s, "values": aligned(s["values"])} for s in chart["series"]]}
    if result != chart:
        result["image_key"] = None
    return result


def _retained_counts(row, dimension, total):
    options = row["structures"].get(dimension, [])
    counts = {}
    for option in options:
        label, count = option["label"], option.get("count")
        if (not label or label in counts or option.get("ambiguous")
                or count is None or not math.isfinite(count) or count < 0
                or option.get("base_count") not in (None, total)):
            return None
        counts[label] = count
    return counts if counts and sum(counts.values()) == total else None


def _monthly_retained_rows(store, subject, sheet, rows, dimension):
    """Recover missing shares without changing cached data or the monthly KPI."""
    result = rows.copy()
    strict = daily = None
    for period, row in rows.items():
        total = _metric_value(row["metrics"], "留存大定", "净大定")
        options = row["structures"].get(dimension, [])
        month = _calendar_start(period, "month")
        if not month or total <= 0 or any(o["share"] > 0 for o in options):
            continue
        if strict is None:
            strict = parse_metric_sheet(sheet, strict_options=True)
        counts = _retained_counts(strict[period], dimension, total)
        if counts is None:
            if daily is None:
                found = store.find_subject_sheet("大定选配比例", subject.name, "day")
                daily = parse_metric_sheet(found[1], strict_options=True) if found else {}
            counts = {}
            for label, detail in daily.items():
                day = _calendar_start(label, "day")
                if not day or day.replace(day=1) != month:
                    continue
                value = _metric_value(detail["metrics"], "留存大定", "净大定", default=None)
                if value == 0:
                    continue
                parts = _retained_counts(detail, dimension, value)
                if not parts:
                    counts.clear()
                    break
                for name, count in parts.items():
                    counts[name] = counts.get(name, 0) + count
        if sum(counts.values()) != total:
            LOGGER.warning("%s %s 留存大定缺少%s占比，数量无法核对，月表维度=%s",
                           subject.name, period, dimension, list(strict[period]["structures"]))
            continue
        shares = [{"label": name, "share": count / total} for name, count in counts.items()]
        result[period] = {**row, "structures": {**row["structures"], dimension: shares}}
    return result


def _detail_trend(order_data, dimension, metrics):
    periods, totals, shares_by_option = [], [], {}
    for period, row in order_data.items():
        total = _metric_value(row["metrics"], *metrics, default=None)
        if any(marker in period for marker in AGGREGATE_MARKERS):
            continue
        periods.append(period)
        totals.append(total if total is not None and math.isfinite(total) else 0)
        for option in row["structures"].get(dimension, []):
            shares_by_option.setdefault(option["label"], {})[period] = option["share"]
    series = [{"name": name, "values": [shares.get(period, 0) for period in periods]}
              for name, shares in shares_by_option.items()]
    return {"periods": periods, "totals": totals, "series": series}


def _small_order_trend(store, subject, grain, dimension):
    """Keep only the existing gross-only trend, never substitute it for retained orders."""
    detail = store.find_subject_sheet("小订选配比例", subject.name, grain)
    if detail:
        item, sheet = detail
        rows = parse_metric_sheet(sheet)
        available = {key for row in rows.values() for key in row["metrics"]}
        if "小订" not in available or available.intersection(("留存小订", "净小订")):
            return None
        data = _detail_trend(rows, dimension, ("小订",))
    else:
        chart = store.find_chart_data("小订选配比例", subject.name, grain)
        if not chart or chart[2].get("metric") != "小订":
            return None
        item, sheet, data = chart
    if not data["periods"]:
        return None
    source = SourceRef(item.path.name, sheet.title, "小订趋势")
    return _continuous_trend(data, grain), source


def _lock_trend(lock_data: dict, periods: list[str], subject: Subject, grain: str) -> dict:
    """Build the lock-order trend from the subject's own lock sheet."""
    labels: list[str] = []
    for period in periods:
        for row in lock_data[period].get("structures", {}).get("动力", []):
            label = str(row.get("label") or "")
            if label and label not in labels:
                labels.append(label)
    totals = [
        lock_data[period].get("metrics", {}).get("交车锁单", 0)
        for period in periods
    ]
    if labels:
        series = [
            {
                "name": label,
                "values": [
                    next(
                        (
                            row.get("share", 0)
                            for row in lock_data[period].get("structures", {}).get("动力", [])
                            if str(row.get("label") or "") == label
                        ),
                        0,
                    )
                    for period in periods
                ],
            }
            for label in labels
        ]
    else:
        series = [{"name": "交车锁单", "values": [1.0 if total else 0.0 for total in totals]}]
    return {
        "subject": subject.name,
        "headline": f"{subject.name}{GRAIN_LABELS[grain]}交车锁单",
        "periods": periods,
        "series": series,
        "totals": totals,
        "image_key": None,
    }


def _metrics_by_period(
    order_data: dict,
    lock_data: dict,
    periods: list[str],
) -> dict[str, dict]:
    """每个明细周期计算一次经营指标，供 KPI 和环比历史表共用。"""
    result = {}
    for period in periods:
        order_row = order_data[period]["metrics"]
        lock_row = lock_data[period]["metrics"]
        result[period] = {
            "大定": order_row.get("大定", 0),
            "留存大定": _metric_value(order_row, "留存大定", "净大定"),
            "交车锁单": lock_row.get("交车锁单", 0),
            "已交付": lock_row.get("已交付", 0),
        }
    return result


def _history_rows(metrics_by_period: dict[str, dict], comparisons=None) -> list[list]:
    """按当前主体的明细周期生成经营表现行。"""
    previous_values = {}
    rows = []
    for period, values in metrics_by_period.items():
        row = [period]
        for metric, value in values.items():
            previous = previous_values.get(metric)
            row.append(value)
            rate = comparisons[period][metric].get("rate") if comparisons is not None else (
                (value - previous) / abs(previous) if previous else None)
            row.append(rate if rate is not None else "—")
        rows.append(row)
        previous_values = values
    return rows


def _lock_child_names(store, subject, grain):
    names: set[str] = set()
    # Only lock-order workbooks define the child set for this chart. Discovering
    # generations from unrelated files made one missing lock sheet hide the
    # entire brand chart, even when every available lock source was complete.
    for item in store.find_all("锁单选配比例"):
        for sheet_name in item.workbook.sheetnames:
            if "图表" in sheet_name or grain_from_sheet(sheet_name) != grain:
                continue
            subj = sheet_subject(sheet_name)
            if not subj or is_aggregate_generation(subj) or _members(store, subj):
                continue
            if subject.type == "group" and subj in BRAND_ORDER:
                names.add(subj)
            elif subject.type == "brand" and subject_type(subj) == "generation" and subject_parent(subj, "generation") == subject.name:
                names.add(subj)
    if subject.type == "group":
        ordered = [name for name in BRAND_ORDER if name in names] + sorted(names - set(BRAND_ORDER))
    else:
        ordered = sorted(names)
    return ordered


def _child_lock_series(store, subject, grain):
    # Child membership and the underlying sheets are fixed for the whole grain.
    series = {}
    for name in _lock_child_names(store, subject, grain):
        found = store.find_subject_sheet("锁单选配比例", name, grain)
        series[name] = parse_metric_sheet(found[1]) if found else None
    return series


def _lock_share_rows(
    store: WorkbookStore,
    subject: Subject,
    grain: str,
    period: str,
    issues: list[tuple[str, str, tuple[str, ...]]] | None = None,
    display_total: float | None = None,
    *,
    child_series=None,
    lock_data=None,
) -> tuple[str, list[dict]] | tuple[None, None]:
    """按主体层级聚合交车锁单占比：集团->品牌，品牌->代际，代际->版本。"""
    if subject.type in ("group", "brand"):
        if child_series is None:
            child_series = _child_lock_series(store, subject, grain)
        rows = []
        missing_sources: list[str] = []
        for name, parsed in child_series.items():
            if parsed is None:
                missing_sources.append(name)
                continue
            # 锁单明细是稀疏周期表：某日/周/月没有卖出车辆时，该周期列可能完全不出现。
            # 只要主体Sheet存在，同期周期缺失就代表0，而不是数据缺失。
            count = parsed.get(period, {}).get("metrics", {}).get("交车锁单", 0)
            rows.append({"label": name, "share": 0.0, "count": count})
        if missing_sources:
            if issues is not None:
                issues.append(("child_source", period, tuple(missing_sources)))
            else:
                LOGGER.warning(
                    "[总览口径校验] 主体=%s | 粒度=%s | 周期=%s | 子主体缺少锁单Sheet=%s | "
                    "处理=不展示不完整的占比图，不用其他周期回退",
                    subject.name, grain, period, "、".join(missing_sources),
                )
            return None, None
        if not rows:
            return None, None
        total = sum(row["count"] for row in rows)
        if total <= 0:
            return None, None
        for row in rows:
            row["share"] = row["count"] / total
        if subject.type == "group" and display_total is not None and display_total >= 0:
            # Preserve the child-sheet brand mix while matching the channel chart total.
            # Largest-remainder allocation keeps integer counts and an exact total.
            target = int(round(display_total))
            exact_counts = [row["share"] * target for row in rows]
            display_counts = [int(value) for value in exact_counts]
            remainder = target - sum(display_counts)
            allocation_order = sorted(
                range(len(rows)),
                key=lambda index: (-(exact_counts[index] - display_counts[index]), index),
            )
            for index in allocation_order[:remainder]:
                display_counts[index] += 1
            for row, count in zip(rows, display_counts):
                row["count"] = count
        title = "各品牌交车锁单占比" if subject.type == "group" else "各代际交车锁单占比"
        return title, rows
    if lock_data is None:
        found = store.find_subject_sheet("锁单选配比例", subject.name, grain)
        if not found:
            return None, None
        lock_data = parse_metric_sheet(found[1])
    parsed = lock_data
    if period not in parsed:
        if issues is not None:
            issues.append(("version", period, ()))
        else:
            LOGGER.warning(
                "[总览口径校验] 主体=%s | 粒度=%s | 周期=%s | 缺少同期版本锁单结构 | "
                "处理=不展示占比图，不用其他周期回退",
                subject.name, grain, period,
            )
        return None, None
    version_rows = parsed[period].get("structures", {}).get("版本")
    if not version_rows:
        return None, None
    rows = [{"label": row["label"], "share": row["share"], "count": row.get("count")} for row in version_rows]
    return "各版本交车锁单占比", rows


def _period_range_text(periods: list[str], ordered_periods: list[str]) -> str:
    """按页面周期顺序把连续异常压缩为范围，避免逐周期刷日志。"""
    selected = set(periods)
    ranges: list[list[str]] = []
    current: list[str] = []
    for period in ordered_periods:
        if period in selected:
            current.append(period)
        elif current:
            ranges.append(current)
            current = []
    if current:
        ranges.append(current)
    labels = [
        group[0] if len(group) == 1 else f"{group[0]}–{group[-1]}（{len(group)}期）"
        for group in ranges
    ]
    return "、".join(labels)


def _log_lock_share_issues(
    subject: Subject,
    grain: str,
    ordered_periods: list[str],
    issues: list[tuple[str, str, tuple[str, ...]]],
) -> None:
    if not issues:
        return
    details: list[str] = []
    missing_source_periods: dict[str, list[str]] = {}
    version_periods: list[str] = []
    for kind, period, detail in issues:
        if kind == "child_source":
            for name in detail:
                missing_source_periods.setdefault(name, []).append(period)
        elif kind == "version":
            version_periods.append(period)
    if missing_source_periods:
        rendered = "、".join(
            f"{name}（{_period_range_text(periods, ordered_periods)}）"
            for name, periods in missing_source_periods.items()
        )
        details.append(f"子主体缺少锁单Sheet={rendered}")
    if version_periods:
        details.append(f"缺少同期版本结构={_period_range_text(version_periods, ordered_periods)}")
    if details:
        LOGGER.warning(
            "[总览口径校验] 主体=%s | 粒度=%s | 异常=%s | "
            "处理=仅隐藏异常周期占比图；稀疏周期按0处理，不用其他周期回退",
            subject.name, grain, "；".join(details),
        )


_BRIEF_METRICS = {"留存大定": "大定", "交车锁单": "已交付"}
_BRIEF_SHEETS = {"留存大定": "大定选配比例", "大定": "大定选配比例",
                 "交车锁单": "锁单选配比例", "已交付": "锁单选配比例"}


def _brief_pace(days, values, previous):
    if values is None or len(days) == 1:
        return None
    peak = max(values)
    result = {"mean": sum(values) / len(values), "days": len(values)}
    if values.count(peak) == 1:
        result.update(peak=peak, peak_date=days[values.index(peak)])
    if previous is not None:
        result["previous_mean"] = sum(previous) / len(previous)
    return result


def _brief_report(window, series, models, children, sources, *, aggregated=False):
    days, base = window
    # Period sheets are keyed by the first day of the full week or month.
    current_keys, previous_keys = ((days[0],), (base[0],)) if aggregated else window

    def samples(data, metric, keys):
        # A different subject's longer history cannot establish missing days.
        if not keys or not all(key in data.get(metric, {}) for key in keys):
            return None
        values = [_ranking_value(data, metric, key) for key in keys]
        if not all(isinstance(v, (float, int)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0
                   for v in values):
            return None
        return values

    def pair(data, metric):
        return {key: sum(values) if (values := samples(data, metric, keys)) is not None else None
                for key, keys in (("current", current_keys), ("previous", previous_keys))}

    totals = []
    for metric, related in _BRIEF_METRICS.items():
        values = samples(series, metric, current_keys)
        previous = samples(series, metric, previous_keys)
        total = {"metric": metric, "current": sum(values) if values is not None else None,
                 "previous": sum(previous) if previous is not None else None, "sources": sources["subject"][metric],
                 "pace": None if aggregated else _brief_pace(current_keys, values, previous)}
        counts = pair(series, related)
        if counts["current"] is not None:
            total["related"] = {"metric": related, **counts, "sources": sources["subject"][related]}
        comparable = {}
        if total["current"] is not None and total["previous"] is not None:
            for name, model in models.items():
                counts = pair(model, metric)
                if None in counts.values() or not any(counts.values()):
                    continue
                match = MODEL_YEAR_PATTERN.search(name)
                key = compact_text(MODEL_YEAR_PATTERN.sub("", name, count=1)).casefold() if match else name
                year = int(match.group()[:4]) if match else 0
                if key not in comparable or year > comparable[key][0]:
                    comparable[key] = year, {"name": name, **counts, "delta": counts["current"] - counts["previous"],
                                             "sources": sources["models"][name][metric]}
        # Zero-base launches count towards the distribution but have no growth rate.
        rows = [row for _, row in comparable.values()]
        ranked = [{**row, "rate": row["delta"] / row["previous"]} for row in rows
                  if _comparable_ranking_counts(row["current"], row["previous"]) and row["delta"]]
        ranked.sort(key=lambda row: (-abs(row["rate"]), row["name"]))
        total["changes"] = ([row for row in ranked if row["rate"] > 0][:2] +
                            [row for row in ranked if row["rate"] < 0][:2])
        if comparable:
            total["models"] = {"count": len(rows), "up": sum(row["delta"] > 0 for row in rows),
                               "down": sum(row["delta"] < 0 for row in rows)}
        totals.append(total)

    # Same denominator as the overview donut, before redistributing display counts.
    # Compute shares from the two sums, never from an average of daily percentages.
    shares = []
    if children and all(totals[1][key] is not None for key in ("current", "previous")):
        rows = [{"name": name, **pair(series, "交车锁单")} for name, series in children.items()]
        if all(row[key] is not None for row in rows for key in ("current", "previous")):
            current = sum(row["current"] for row in rows)
            previous = sum(row["previous"] for row in rows)
            if current and previous:
                for row in rows:
                    delta = row["current"] / current - row["previous"] / previous
                    if delta:
                        shares.append({**row, "current_base": current, "previous_base": previous,
                                       "delta": delta * 100, "sources": sources["children"]})
                shares.sort(key=lambda item: -abs(item["delta"]))
    return {"start": days[0], "end": days[-1], "base_start": base[0], "base_end": base[-1],
            "totals": totals, "shares": shares[:2]}


def _brief_inputs(store, subject, grain, series, rolling_models):
    children = _lock_child_names(store, subject, grain) if subject.type in ("group", "brand") else []
    if subject.type in ("group", "brand"):
        # Each metric can have different available detail sheets. Resolve the latest
        # comparable year inside the report window, never from a future launch.
        models = {name: rolling_models.get(name, {}) for name in sorted(_detail_model_names(store))
                  if not aggregate_members(name) and
                  (subject.type == "group" or subject_parent(name, "generation") == subject.name)}
    else:
        models = {name: {} for name in _members(store, subject.name)}

    def read(name, metric, series):
        found = store.find_subject_sheet(_BRIEF_SHEETS[metric], name, grain)
        if not found:
            return []
        if grain != "day":
            rows = parse_metric_sheet(found[1], numeric_metrics_only=True, include_structures=False)
            series[metric] = {start.isoformat(): row for label, row in rows.items()
                              if (start := _calendar_start(label, grain))}
        elif metric not in series:
            _daily_comparison_source(found, (metric,), series)
        ref = SourceRef(found[0].path.name, found[1].title, name + " · " + metric)
        return [{**s.to_dict(), "physical_source": True} for s in store.expand_sources([ref])]

    # A legacy project-code total mixed with its members makes the chart base ambiguous.
    if any(aggregate_members(name) for name in children):
        children = []
    child_series = {name: models.get(name, {}) for name in children}
    sources = {
        "subject": {m: read(subject.name, m, series) for m in _BRIEF_SHEETS},
        "models": {name: {m: read(name, m, series) for m in _BRIEF_METRICS} for name, series in models.items()},
        "children": [ref for name, series in child_series.items() for ref in read(name, "交车锁单", series)],
    }
    return series, models, child_series, sources


def _calendar_window(start, grain):
    """Return the selected calendar period and its immediate predecessor."""
    previous_end = start - timedelta(days=1)
    if grain == "week":
        previous_start = start - timedelta(days=7)
        end = start + timedelta(days=6)
    else:
        previous_start = previous_end.replace(day=1)
        end = start.replace(day=monthrange(start.year, start.month)[1])

    def dates(first, last):
        return tuple((first + timedelta(days=i)).isoformat() for i in range((last - first).days + 1))

    return dates(start, end), dates(previous_start, previous_end)


def _current_metrics(report):
    return {row["metric"] for row in report["totals"] if row["current"] is not None}


def _paired_metrics(report):
    return {row["metric"] for row in report["totals"] if row["current"] is not None and row["previous"] is not None}


def _overview_briefings(store, subject, daily, cutoff, today, grains, rolling_models):
    # File coverage spans all subjects. Limit rolling windows to this subject.
    daily_cutoff = cutoff
    for metric in _BRIEF_METRICS:
        last = max((day for label in daily.get(metric, {}) if (day := _calendar_start(label, "day"))), default=None)
        if not last or not daily_cutoff:
            daily_cutoff = None
            break
        daily_cutoff = min(daily_cutoff, last)
    daily_inputs = _brief_inputs(store, subject, "day", daily, rolling_models)
    result = {}
    for grain, data in grains.items():
        periods = data["brief_periods"]
        labels = {_calendar_start(p, grain): p for p in periods}
        period_inputs = None
        for start, period in labels.items():
            if not start or start > today:
                continue
            # Classification depends on today's calendar, not the last export.
            historical = (grain == "week" and start < today - timedelta(days=today.weekday())
                          or grain == "month" and start < today.replace(day=1))
            window = (_calendar_window(start, grain) if historical else
                      _rolling_days(period, grain, daily_cutoff, today, allow_lag=True))
            if not window[0]:
                continue
            report = _brief_report(window, *daily_inputs)
            if historical and len(_paired_metrics(report)) < len(_BRIEF_METRICS):
                # A latest export cut off mid-period cannot prove a full total.
                closed = not cutoff or cutoff.isoformat() >= window[0][-1]
                if closed:
                    if period_inputs is None:
                        period_inputs = _brief_inputs(store, subject, grain, {}, {})
                    candidate = _brief_report(window, *period_inputs, aggregated=True)
                    # Keep both sides on one source and preserve known quantities.
                    current, available = _current_metrics(report), _current_metrics(candidate)
                    if available > current or (available == current and _paired_metrics(candidate) > _paired_metrics(report)):
                        report = candidate
                        report["source_period"] = period
                        report["base_period"] = labels.get(date.fromisoformat(window[1][0]))
            if _current_metrics(report):
                report["calendar_period"] = historical
                result[grain, period] = {grain: report}
    return result


class OverviewModule:
    id = "overview"
    label = "订单总览"

    def build(self, store: WorkbookStore, subject: Subject) -> Dashboard | None:
        members = _members(store, subject.name)
        power_breakdown = subject.type in ("group", "brand")
        dimension = "动力" if power_breakdown else "版本"
        daily_series = {}
        cutoff = None
        grains_data: dict[str, dict] = {}
        sources: list[SourceRef] = []
        for grain in ("day", "week", "month"):
            order_found = store.find_subject_sheet("大定选配比例", subject.name, grain)
            lock_found = store.find_subject_sheet("锁单选配比例", subject.name, grain)
            if grain == "day":
                ends = [_daily_comparison_source(order_found, ("大定", "留存大定"), daily_series),
                        _daily_comparison_source(lock_found, ("交车锁单", "已交付"), daily_series)]
                cutoff = min(ends) if all(ends) else None
            order_chart = None if order_found else store.find_chart_data("大定选配比例", subject.name, grain)
            lock_chart = None if lock_found else store.find_chart_data("锁单选配比例", subject.name, grain)
            small = _small_order_trend(store, subject, grain, dimension)
            if not any((order_found, lock_found, order_chart, lock_chart, small)):
                continue
            order_item, order_sheet = order_found or (None, None)
            lock_item, lock_sheet = lock_found or (None, None)
            order_data = parse_metric_sheet(order_sheet) if order_found else {}
            lock_data = parse_metric_sheet(lock_sheet) if lock_found else {}
            periods = [
                period
                for period in order_data
                if period in lock_data and not any(marker in str(period) for marker in AGGREGATE_MARKERS)
            ]
            order_chart_data = None
            if order_chart:
                order_chart_data = dict(order_chart[2])
                order_chart_data["headline"] = str(order_chart_data.get("headline") or "").replace("净大定", "留存大定")
            trend_data = order_chart_data
            if members:
                trend_data, member_sources = _aggregate_order_trend(store, members, grain, order_chart_data, order_data)
                sources.extend(member_sources)
            elif not order_chart:
                trend_rows = (_monthly_retained_rows(store, subject, order_sheet, order_data, dimension)
                              if grain == "month" and order_found else order_data)
                trend_data = _detail_trend(trend_rows, dimension, ("留存大定", "净大定"))
            elif power_breakdown:
                # Legacy chart blocks have series names but no dimension field.
                power_names = {"增程", "纯电", "增程式", "纯电动", "混动", "插混", "插电混动", "燃油"}
                if not all(compact_text(s["name"]) in power_names for s in trend_data["series"]):
                    trend_data = {**trend_data, "series": [], "image_key": None}
            order_source = SourceRef(order_item.path.name, order_sheet.title, "大定与留存大定") if order_found else None
            lock_source = SourceRef(lock_item.path.name, lock_sheet.title, "交车锁单与已交付") if lock_found else None
            order_chart_source = SourceRef(order_chart[0].path.name, order_chart[1].title, "留存大定趋势") if order_chart else order_source
            lock_chart_source = SourceRef(lock_chart[0].path.name, lock_chart[1].title, "交车锁单趋势") if lock_chart else lock_source
            lock_chart_data = lock_chart[2] if lock_chart else _lock_trend(lock_data, list(lock_data), subject, grain)
            trend_data = _continuous_trend(trend_data, grain)
            lock_trend = _continuous_trend(lock_chart_data, grain)
            trend_sections = []
            trend_prefix = subject.name + {"day": "日度", "week": "周度", "month": "月度"}[grain]
            if order_chart_source:
                meta = "分代际留存大定占比" if members else ("图表Sheet" if order_chart else "车型明细Sheet")
                trend_sections.append(section("stacked_trend", trend_prefix + "留存大定趋势",
                                             trend_data, meta, "half", order_chart_source))
            if lock_chart_source:
                trend_sections.append(section("stacked_trend", trend_prefix + "交车锁单趋势",
                                             lock_trend, "图表Sheet" if lock_chart else "车型明细Sheet", "half", lock_chart_source))
            view_periods = periods or sorted(set(trend_data["periods"]) | set(lock_trend["periods"]))
            brief_periods = view_periods
            if small:
                small_data, small_source = small
                sources.append(small_source)
                trend_sections.append(section(
                    "stacked_trend", trend_prefix + small_source.note,
                    small_data, "图表Sheet" if "图表" in small_source.sheet else "车型明细Sheet",
                    "half" if len(trend_sections) == 1 else "full", small_source,
                ))
                # A short reservation window must not move the order/lock default period.
                if not view_periods:
                    view_periods = small_data["periods"]
            if not view_periods:
                continue
            grains_data[grain] = {
                "periods": view_periods,
                "brief_periods": brief_periods,
                "metrics_by_period": _metrics_by_period(order_data, lock_data, periods),
                "lock": lock_data,
                "trend_sections": trend_sections,
                "order_source": order_source,
                "lock_source": lock_source,
            }
            sources.extend(s for s in (order_source, lock_source) if s)
            if order_chart:
                sources.append(SourceRef(order_chart[0].path.name, order_chart[1].title, "留存大定趋势"))
            if lock_chart:
                sources.append(SourceRef(lock_chart[0].path.name, lock_chart[1].title, "交车锁单趋势"))
        if not grains_data:
            return None

        # KPI 与经营指标趋势按两张主体明细 Sheet 的共同周期计算。
        # “汇总代际”只在子主体型板块过滤，不参与集团/品牌 KPI 与趋势的计算。
        today = datetime.now(timezone(timedelta(hours=8))).date()
        for grain, gd in grains_data.items():
            if grain == "day":
                continue
            length = _ROLLING_LENGTHS[grain]
            windows = {p: _rolling_days(p, grain, cutoff, today) for p in gd["periods"]}
            gd["windows"] = windows
            gd["comparisons"] = {p: {m: _rolling_comparison(daily_series, m, windows[p], length)
                                      for m in metrics} for p, metrics in gd["metrics_by_period"].items()}
        history_options = {
            grain: {
                "columns": [("近7天环比" if grain == "week" else "近30天环比") if c == "环比" and grain != "day" else c for c in HISTORY_COLUMNS],
                "formats": HISTORY_FORMATS,
                "rows": _history_rows(gd["metrics_by_period"], gd.get("comparisons")),
            }
            for grain, gd in grains_data.items()
        }

        views = {}
        rolling_models = _group_model_series(store, "day", numeric_only=True) if subject.type == "group" else {}
        briefs = _overview_briefings(store, subject, daily_series, cutoff, today, grains_data, rolling_models)
        for grain, gd in grains_data.items():
            periods = gd["periods"]
            lock_data = gd["lock"]
            model_series = (_group_model_series(store, "day") if grain == "day" and subject.type == "group" else rolling_models)
            pages = {}
            lock_share_issues: list[tuple[str, str, tuple[str, ...]]] = []
            child_series = (_child_lock_series(store, subject, grain)
                            if subject.type in ("group", "brand") and gd["metrics_by_period"] else None)
            for period_index, period in enumerate(periods):
                if period not in gd["metrics_by_period"]:
                    pages[period] = {"kpis": [], "sections": list(gd["trend_sections"])}
                    if (grain, period) in briefs:
                        pages[period]["briefs"] = briefs[grain, period]
                    continue
                lock = lock_data[period]
                values = gd["metrics_by_period"][period].items()
                channels = lock["structures"].get("门店类型", [])
                channel_counts = [row.get("count") for row in channels]
                channel_total = (
                    sum(float(count) for count in channel_counts)
                    if channel_counts and all(isinstance(count, (int, float)) for count in channel_counts)
                    else None
                )
                share_title, share_rows = _lock_share_rows(
                    store,
                    subject,
                    grain,
                    period,
                    lock_share_issues,
                    channel_total,
                    child_series=child_series,
                    lock_data=lock_data,
                )
                pages[period] = {
                    "briefs": briefs.get((grain, period), {}),
                    "kpis": [
                        *[kpi(label, value, "单", period, COLORS[index]) for index, (label, value) in enumerate(values)],
                    ],
                    "sections": [
                        *gd["trend_sections"],
                        section("bars", "门店渠道订单量", {"color": "green", "rows": channels}, "交车锁单数量", "half", gd["lock_source"]),
                        section("history_table", "经营指标趋势", {"granularities": history_options, "default": grain}, "全部明细周期 · 环比涨跌幅", "full", gd["order_source"]),
                    ],
                }
                if grain != "day":
                    for card in pages[period]["kpis"]:
                        card["comparison"] = gd["comparisons"][period][card["label"]]
                after_trends = len(gd["trend_sections"])
                if share_title and share_rows:
                    pages[period]["sections"].insert(after_trends, section(
                        "donut", share_title, {"color": "blue", "rows": share_rows}, "交车锁单口径", "half", gd["lock_source"],
                    ))
                if model_series and not any(marker in str(period) for marker in AGGREGATE_MARKERS):
                    previous_period = next(
                        (
                            periods[i] for i in range(period_index - 1, -1, -1)
                            if not any(marker in str(periods[i]) for marker in AGGREGATE_MARKERS)
                        ),
                        None,
                    )
                    current_period = period
                    ranking_label = "较上一日"
                    if grain != "day":
                        current_period, previous_period = gd["windows"][period]
                        length = 7 if grain == "week" else 30
                        ranking_label = f"近{length}天较前{length}天"
                    rise_rankings = _rise_rankings_with_empty(model_series, current_period, previous_period)
                    drop_rankings = _drop_rankings(model_series, current_period, previous_period)
                    if drop_rankings:
                        pages[period]["sections"].insert(after_trends, section(
                            "drop_rank_cards",
                            "车型留存大定与交车锁单跌幅排行",
                            drop_rankings,
                            f"{ranking_label} · 仅展示环比下降车型",
                            "full",
                            gd["lock_source"],
                        ))
                    if rise_rankings:
                        pages[period]["sections"].insert(after_trends, section(
                            "rise_rank_cards",
                            "车型留存大定与交车锁单涨幅排行",
                            rise_rankings,
                            f"{ranking_label} · 仅展示环比上升车型",
                            "full",
                            gd["lock_source"],
                        ))
            _log_lock_share_issues(subject, grain, periods, lock_share_issues)
            views[grain] = {"periods": periods, "default_period": latest_detail_period(periods), "pages": pages}
        return Dashboard(self.id, subject.id, views, sources) if views else None
