from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone

from core.components import kpi, section, table
from core.excel import WorkbookStore, latest_detail_period, parse_metric_sheet
from core.models import Dashboard, SourceRef, Subject


def _battery_degree(label: str) -> int:
    """电池包选项按度数升序排序；无数字的排最后。"""
    match = re.search(r"\d+", label)
    return int(match.group()) if match else 10**9


def _battery_trend(parsed: dict, source: SourceRef) -> dict | None:
    history = [
        {row["label"]: row for row in data["structures"].get("电池包", [])}
        for data in parsed.values()
    ]
    labels = dict.fromkeys(label for period in history for label in period)
    series = []
    for label in sorted(labels, key=_battery_degree):
        values = [period.get(label, {}) for period in history]
        shares = [row.get("share") for row in values]
        counts = [row.get("count") for row in values]
        if any(value is not None for value in shares + counts):
            series.append({"name": label, "shares": shares, "counts": counts})
    if not series:
        return None
    return section("mix_combo_trend", "电池包度数 · 数量与占比",
                   {"periods": list(parsed), "series": series}, width="full", source=source)


def _visible_option(dimension: str, row: dict) -> bool:
    return "电池包" not in dimension or row["share"] != 0


# Only dimensions representing a single choice may contribute a distribution distance.
_SINGLE_CHOICE = {"动力", "版本", "外观", "外观颜色", "内饰", "内饰颜色", "轮毂", "电池包"}
_STAGE_BASES = {
    "small": ("净小订", "留存小订", "小订"),
    "order": ("净大定", "留存大定", "大定"),
    "lock": ("交车锁单", "锁单"),
}


def _option_base(kind, dimension, metrics, options):
    """Validate a denominator against the reported quantities and rounded shares."""
    # A merged sheet can contain options introduced only in another date range.
    options = [row for row in options if row.get("count") is not None or row.get("share") is not None]
    measured = [(row.get("count"), row.get("share")) for row in options if not row.get("ambiguous")]
    if not measured:
        return None, None, False

    def matches(base):
        # Counts may be rounded to units and published shares to 0.01 percentage point.
        return all((count is None or count <= base)
                   and (share is None or 0 <= share <= 1)
                   and (count is None or share is None or abs(count - base * share) <= .5 + base * .00005)
                   for count, share in measured)

    if any("base_count" in r for r in options):
        # Published denominators may differ from the KPI or the sum of versions.
        bases = {(r["base_count"], r["basis"]) for r in options}
        if len(bases) != 1:
            return None, None, False
        base, basis = next(iter(bases))
        if base is None or base <= 0:
            return None, basis, False
        complete = (dimension in _SINGLE_CHOICE and all(c is not None for c, _ in measured)
                    and sum(c for c, _ in measured) == base and matches(base))
        return base, basis, complete

    if (dimension in _SINGLE_CHOICE and len(measured) == len(options)
            and all(count is not None and share is not None for count, share in measured)):
        total = sum(count for count, _ in measured)
        share_sum = sum(share for _, share in measured)
        if total > 0 and abs(share_sum - 1) <= .00005 * len(measured) + 1e-9 and matches(total):
            return total, dimension + "有效选配数", True

    candidates = {}
    for name in (dimension, *_STAGE_BASES[kind]):
        base = metrics.get(name)
        if base is not None and matches(base):
            candidates.setdefault(base, name)
    if len(candidates) == 1:
        base, name = next(iter(candidates.items()))
        return base, name, False
    return None, None, False


def _daily_mix_facts(kind, sheet, sources):
    data = parse_metric_sheet(sheet, strict_options=True)
    today = datetime.now(timezone(timedelta(hours=8))).date()
    dates = []
    for label, record in data.items():
        try:
            day = date.fromisoformat(label)
        except ValueError:
            continue
        if day < today and (any(value is not None for value in record["metrics"].values())
                            or any(row.get("count") is not None or row.get("share") is not None
                                   for rows in record["structures"].values() for row in rows)):
            dates.append(label)
    dates.sort()
    dimensions = {}
    for index, day in enumerate(dates):
        metrics = data[day]["metrics"]
        for name, rows in data[day]["structures"].items():
            options = [row for row in rows if row["label"] not in {"合计", "总计", "汇总", "累计"}]
            if not options:
                continue
            if name not in dimensions:
                dimensions[name] = {"name": name, "exclusive": name in _SINGLE_CHOICE, "rows": {},
                                    "bases": [None] * len(dates), "basis": [None] * len(dates),
                                    "complete": [False] * len(dates)}
            dim = dimensions[name]
            base, basis, complete = _option_base(kind, name, metrics, options)
            dim["bases"][index], dim["basis"][index], dim["complete"][index] = base, basis, complete
            for option in options:
                label = option["label"]
                if label not in dim["rows"]:
                    dim["rows"][label] = {"label": label, "counts": [None] * len(dates)}
                row = dim["rows"][label]
                if not option.get("ambiguous"):
                    row["counts"][index] = option.get("count")
                if row["counts"][index] is None and option.get("share") is not None:
                    # Preserve the published name without reconstructing a count from the percentage.
                    row.setdefault("uncounted", []).append(index)
    for dim in dimensions.values():
        dim["rows"] = list(dim["rows"].values())
    return {"dates": dates, "sources": [{**source.to_dict(), "physical_source": True} for source in sources],
            "dimensions": list(dimensions.values())}


class MixModule:
    def __init__(self, kind: str):
        self.kind = kind
        settings = {
            "order": ("order_mix", "大定选配", "大定选配比例", "大定", "留存大定"),
            "lock": ("lock_mix", "锁单选配", "锁单选配比例", "交车锁单", "已交付"),
            "small": ("small_order_mix", "小订选配", "小订选配比例", "小订", "留存小订"),
        }
        self.id, self.label, self.keyword, self.primary, self.secondary = settings[kind]

    def build(self, store: WorkbookStore, subject: Subject) -> Dashboard | None:
        grains_data: dict[str, dict] = {}
        daily_facts = None
        sources: list[SourceRef] = []
        for grain in ("day", "week", "month"):
            found = store.find_subject_sheet(self.keyword, subject.name, grain)
            if not found:
                continue
            item, sheet = found
            parsed = parse_metric_sheet(sheet)
            periods = list(parsed)
            if not periods:
                continue
            data_source = SourceRef(item.path.name, sheet.title, self.label)
            grains_data[grain] = {
                "parsed": parsed,
                "periods": periods,
                "source": data_source,
            }
            if grain == "day" and subject.type == "generation":
                daily_facts = _daily_mix_facts(self.kind, sheet, store.expand_sources([data_source]))
            sources.append(data_source)
        if not grains_data:
            return None

        views = {}
        for grain, gd in grains_data.items():
            parsed = gd["parsed"]
            periods = gd["periods"]
            data_source = gd["source"]
            battery = _battery_trend(parsed, data_source)
            pages = {}
            previous = None
            for period in periods:
                data = parsed[period]
                structures = []
                all_rows = []
                for name, rows in data["structures"].items():
                    previous_rows = (previous or {}).get("structures", {}).get(name, [])
                    prev_map = {row["label"]: row["share"] for row in previous_rows}
                    ordered_rows = (
                        sorted(rows, key=lambda entry: _battery_degree(entry["label"]))
                        if "电池包" in name
                        else sorted(rows, key=lambda entry: entry["share"], reverse=True)
                    )
                    structures.append({"name": name, "rows": ordered_rows})
                    for row in ordered_rows:
                        current_share = row["share"]
                        prior_share = prev_map.get(row["label"], current_share)
                        all_rows.append({**row, "structure": name, "previous": prior_share,
                                         "change": current_share - prior_share})
                leaders = []
                for group in structures:
                    if not group["rows"]:
                        continue
                    leader = dict(max(group["rows"], key=lambda row: row["share"]))
                    leader["structure"] = group["name"]
                    leaders.append(leader)
                leading_share = max((row["share"] for row in leaders), default=0)
                dimension_count = len(structures)
                option_count = sum(len(group["rows"]) for group in structures)
                focused_dimensions = sum(1 for row in leaders if row["share"] >= 0.5)
                max_change = max((abs(row["change"]) for row in all_rows), default=0)
                leader_bars = [
                    {"label": f'{row["structure"]} · {row["label"]}', "share": row["share"], "count": row.get("count")}
                    for row in leaders if _visible_option(row["structure"], row)
                ]
                visible_rows = (row for row in all_rows if _visible_option(row["structure"], row))
                change_rows = [
                    [row["structure"], row["label"], row["share"], row["previous"], row["change"], row.get("count")]
                    for row in sorted(visible_rows, key=lambda row: abs(row["change"]), reverse=True)[:18]
                ]
                visible_structures = []
                for group in structures:
                    # Keep comparison fields in the ranking only. Trends use the same three fields for every period.
                    rows = [
                        {"label": row["label"], "share": row["share"], "count": row.get("count")}
                        for row in group["rows"] if _visible_option(group["name"], row)
                    ]
                    if rows or "电池包" not in group["name"]:
                        visible_structures.append({**group, "rows": rows})
                sections = [
                    section("structure_cards", "选配结构全景", visible_structures, "选配占比 / 环比变化", source=data_source),
                    section("bars", "各维度首选配置", {"color": "blue", "rows": leader_bars}, "每个选配维度 TOP1", "half", data_source),
                    section("table", "选配偏好变化排行", table(
                        ["选配维度", "配置", "本期占比", "上期占比", "变化", "选配数"],
                        change_rows,
                        formats=["text", "text", "percent", "percent", "signed_percent", "number"],
                    ), "按选配占比变化绝对值排序", "half", data_source),
                ]
                if battery:
                    sections.insert(0, battery)
                pages[period] = {
                    "kpis": [
                        kpi("活跃选配项", option_count, "项", f"覆盖 {dimension_count} 个选配维度", "green"),
                        kpi("领先配置占比", leading_share * 100, "%", "跨维度最高", "orange"),
                        kpi("高集中维度", focused_dimensions, "个", "TOP1占比≥50%", "purple"),
                        kpi("最大结构变化", max_change * 100, "个百分点", "较上周期", "coral"),
                    ],
                    "sections": sections,
                }
                previous = data
            # The parser creates every period from the same sheet rows, including empty cells.
            # Keep this order once per sheet, independent of rankings and hidden zero shares.
            source_order = [
                [name, [row["label"] for row in rows]]
                for name, rows in parsed[periods[0]]["structures"].items()
            ]
            views[grain] = {"periods": periods, "default_period": latest_detail_period(periods),
                            "pages": pages, "structure_order": source_order}
        if daily_facts:
            views["day"]["mix_facts"] = daily_facts
        return Dashboard(self.id, subject.id, views, sources) if views else None


class OrderMixModule(MixModule):
    def __init__(self):
        super().__init__("order")


class LockMixModule(MixModule):
    def __init__(self):
        super().__init__("lock")


class SmallOrderMixModule(MixModule):
    def __init__(self):
        super().__init__("small")
