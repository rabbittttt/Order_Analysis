// The workbench text and order chart links share the same report fragments.
window.OverviewBrief = (() => {
  const modes = {day: "日报", wtd: "本周同期", week: "周报", mtd: "本月同期", month: "月报"};
  const labels = {day: "经营日报", wtd: "经营周报（本周同期）", week: "经营周报",
    mtd: "经营月报（本月同期）", month: "经营月报"};
  const grainModes = {day: ["day"], week: ["wtd", "week"], month: ["mtd", "month"]};
  const span = (start, end) => start === end ? start : start + " 至 " + end;
  const decimal = value => Math.abs(value) > 0 && Math.abs(value) < 0.005
    ? "不足 0.01" : String(Number(Math.abs(value).toFixed(2)));
  const percent = ratio => decimal(ratio * 100) + "%";
  const direction = value => value > 0 ? "增加" : "减少";
  const fragment = (text, evidence, sources, chart) => ({text, evidence, sources, chart});

  function periods(report) {
    if (report.month_period) return [report.start.slice(0, 7), report.base_start?.slice(0, 7)];
    return [span(report.start, report.end), span(report.base_start, report.base_end)];
  }

  function describe(row, comparable) {
    const {metric, current, previous} = row;
    if (current == null) return metric + "本期数据不完整。";
    const amount = metric + " " + current + " 单";
    if (!comparable) return amount + "。";
    if (previous == null) return amount + "，基期数据不完整。";
    if (previous === 0) return current === 0 ? amount + "，与基期持平。" : metric + "从零增至 " + current + " 单。";
    const delta = current - previous;
    if (delta === 0) return amount + "，与基期持平，增幅 0%。";
    return amount + "，较基期" + direction(delta) + " " + Math.abs(delta) + " 单，" +
      (delta > 0 ? "增长" : "下降") + " " + percent(delta / previous) + "。";
  }

  function paceText(row, mode) {
    const pace = row.pace;
    if (!pace) return "";
    if (pace.prior_mean != null) {
      const diff = row.current - pace.prior_mean;
      const comparison = diff === 0 ? "当日与均值持平" :
        (diff > 0 ? "当日高出 " : "当日低于均值 ") + decimal(diff) + " 单";
      return "此前 7 天日均 " + decimal(pace.prior_mean) + " 单，" + comparison + "。";
    }
    const parts = ["日均 " + decimal(pace.mean) + " 单"];
    if (pace.previous_mean != null) {
      const diff = pace.mean - pace.previous_mean;
      const base = mode === "mtd" ? "上月同期" : "上月";
      parts.push(diff === 0 ? "与" + base + "日均持平" :
        "较" + base + "日均" + direction(diff) + " " + decimal(diff) + " 单");
    }
    if (pace.peak_date) parts.push(pace.peak_date.slice(5) + " 达到峰值 " + pace.peak + " 单");
    if (pace.higher_days != null) parts.push(pace.higher_days === 0 ? "各日均未超过上周同日" :
      (pace.days === pace.higher_days ? "每天均" : "有 " + pace.higher_days + " 天") + "高于上周同日");
    return parts.join("，") + "。";
  }

  function compose(subject, mode, report, batch) {
    const [period, base] = periods(report);
    const dates = "本期 " + period + (base ? "，基期 " + base : "");
    const title = report.month_period
      ? subject + "经营月报（" + (base ? "月表汇总" : "月表累计") + "）"
      : subject + labels[mode] + "（截至 " + report.end + "）";
    const quantity = n => n == null ? "数据不完整" : n + " 单";
    const comparison = (row, metric, name, kind = "trend") => {
      const label = (name || subject) + " · " + metric;
      const evidence = label + "　" + period + "　" + quantity(row.current) +
        (base ? "　对比　" + base + "　" + quantity(row.previous) : "");
      const bars = [[period, row.current]];
      if (base) bars.unshift([base, row.previous]);
      return fragment(describe(row, !!base), evidence, row.sources, {kind, name, metric, label, bars});
    };
    const groups = report.totals.map(row => {
      const main = comparison(row, row.metric);
      const lines = [[main]];
      const pace = paceText(row, mode);
      if (pace) {
        const chart = {...main.chart};
        if (row.pace.prior_mean != null) {
          chart.start = row.pace.start;
          chart.end = row.pace.end;
          chart.bars = [[span(chart.start, chart.end) + " 日均", row.pace.prior_mean], [period, row.current]];
        } else if (row.pace.previous_mean != null) {
          chart.bars = [[base + " 日均", row.pace.previous_mean], [period + " 日均", row.pace.mean]];
        }
        lines.push([fragment(pace, chart.label + " · " + pace, row.sources, chart)]);
      }
      if (row.models) {
        const {count, up, down} = row.models, flat = count - up - down;
        const breakdown = [[up, "增长"], [down, "下降"], [flat, "持平"]]
          .filter(([n]) => n).map(([n, action]) => n + " 款" + action);
        const text = count + " 款可比车型中，" + breakdown.join("，") + "。";
        lines.push([fragment(text, row.metric + " · " + dates, [], {
          kind: "models", label: subject + " · " + row.metric + "车型分布", unit: "款",
          bars: [["增长", up], ["下降", down], ["持平", flat]]
        })]);
      }
      // Old batches only carry the largest absolute changes, which cannot form a rate ranking.
      const changes = row.changes.filter(item => Number.isFinite(item.rate));
      if (changes.length) lines.push(changes.map((item, i) => {
        const part = comparison(item, row.metric, item.name);
        const change = (item.rate > 0 ? "增长 " : "下降 ") + percent(item.rate);
        part.text = (i === 0 ? row.metric + "方面，" : "") + item.name + " " + change +
          (i === changes.length - 1 ? "。" : "，");
        part.model = item.name;
        part.rate = item.rate;
        return part;
      }));
      if (row.related) lines.push([comparison(row.related, row.related.metric, null, "history")]);
      return lines;
    });
    const shares = report.shares.map(row => {
      const change = row.delta > 0 ? "上升" : "下降";
      const previous = row.previous / row.previous_base, current = row.current / row.current_base;
      const text = row.name + "交车锁单占比由 " + percent(previous) +
        " 变为 " + percent(current) + "，" + change + " " + decimal(row.delta) + " 个百分点。";
      const detail = row.name + "交车锁单 / 各分项锁单合计　" + base + "　" + row.previous + " / " +
        row.previous_base + " 单　→　" + period + "　" + row.current + " / " + row.current_base + " 单";
      return [fragment(text, detail, row.sources, {kind:"share", label:row.name + " · 交车锁单占比",
        member:row.name, unit:"%", bars:[[base, previous * 100], [period, current * 100]]})];
    });
    const text = [title, dates + "。批次 " + batch + "。", ...groups.map(lines =>
      lines.map(line => line.map(part => part.text).join("")).join(" ")), ...shares.map(([part]) => part.text)].join("\n");
    return {dates, groups, shares, text};
  }

  async function copyText(text, current) {
    if (navigator.clipboard?.writeText) {
      try { await navigator.clipboard.writeText(text); return true; }
      catch { /* Embedded and non-HTTPS pages may only support selection-based copy. */ }
    }
    if (!current()) return false;
    const field = document.createElement("textarea");
    field.value = text;
    field.readOnly = true;
    field.style.cssText = "position:fixed;top:0;left:-9999px";
    const active = document.activeElement;
    document.body.append(field);
    try {
      field.select();
      return document.execCommand("copy");
    } catch {
      return false;
    } finally {
      field.remove();
      active?.focus({preventScroll:true});
    }
  }

  function clearChart() {
    document.querySelector("#page .brief-comparison")?.remove();
    document.querySelectorAll("#page .brief-target, #page .brief-current, #page .brief-base")
      .forEach(node => node.classList.remove("brief-target", "brief-current", "brief-base"));
  }

  function showChart({item, report, panel, jump, back}) {
    clearChart();
    const {chart, evidence, sources} = item;
    const box = document.createElement("section");
    box.className = "brief-comparison";
    box.tabIndex = -1;
    box.setAttribute("aria-label", chart.label);
    const header = document.createElement("div");
    header.className = "brief-comparison-head";
    const name = document.createElement("strong");
    name.textContent = chart.label;
    const returnButton = document.createElement("button");
    returnButton.type = "button";
    returnButton.textContent = "返回摘要";
    returnButton.onclick = () => { clearChart(); back(); };
    header.append(name, returnButton);
    box.append(header);
    const max = Math.max(...chart.bars.map(([, value]) => value || 0), 1);
    for (const [label, value] of chart.bars) {
      const bar = document.createElement("div");
      bar.className = "brief-bar";
      const caption = document.createElement("span");
      caption.textContent = label;
      const track = document.createElement("div");
      const fill = document.createElement("i");
      fill.style.width = ((value || 0) / max * 100) + "%";
      track.append(fill);
      const amount = document.createElement("b");
      amount.textContent = value == null ? "数据不完整" : decimal(value) + (chart.unit || " 单");
      bar.append(caption, track, amount);
      box.append(bar);
    }
    if (chart.kind === "models" || chart.kind === "share") {
      const note = document.createElement("small");
      note.textContent = evidence;
      box.append(note);
    }
    if (sources.length) {
      const details = document.createElement("details");
      const summary = document.createElement("summary");
      summary.textContent = "来源底表";
      details.append(summary);
      for (const source of sources) {
        const link = document.createElement("button");
        link.type = "button";
        link.textContent = source.file + " · " + source.sheet;
        link.onclick = () => jump(source);
        details.append(link);
      }
      box.append(details);
    }
    if (panel) {
      panel.classList.add("brief-target");
      panel.querySelector(".panel-head").after(box);
      const mark = (node, date) => {
        if (report.month_period) {
          if (date === report.month_period) node.classList.add("brief-current");
          else if (date === report.base_period) node.classList.add("brief-base");
          return;
        }
        if (date >= report.start && date <= report.end) node.classList.add("brief-current");
        else if (date >= (chart.start || report.base_start) && date <= (chart.end || report.base_end))
          node.classList.add("brief-base");
      };
      panel.querySelectorAll("[data-trend-period]").forEach(node => mark(node, node.dataset.trendPeriod));
      panel.querySelectorAll("tbody tr").forEach(node => mark(node, node.cells[0]?.textContent));
      panel.querySelectorAll(".pie-legend-row").forEach(node => {
        if (node.querySelector("b")?.textContent === chart.member) node.classList.add("brief-current");
      });
    } else {
      box.classList.add("brief-standalone");
      document.querySelector("#page .sections").before(box);
    }
    box.focus({preventScroll:true});
    requestAnimationFrame(() => {
      if (!box.isConnected) return;
      const hits = panel?.querySelectorAll(".trend-period-hit.brief-current");
      const scroll = panel?.querySelector(".stacked-chart");
      if (scroll && hits.length) {
        const last = hits[hits.length - 1].getBoundingClientRect();
        scroll.scrollLeft += last.right - scroll.getBoundingClientRect().right + 32;
      }
      const row = panel?.querySelector("tr.brief-current,.pie-legend-row.brief-current");
      row?.scrollIntoView({block:"center", inline:"nearest", behavior:"instant"});
      (panel || box).scrollIntoView({block:"start", behavior:"instant"});
    });
  }

  function bind({reports, subject, grain, batch, isCurrent, openChart, toast}) {
    const host = document.createElement("section");
    host.className = "order-brief";
    host.setAttribute("aria-label", "经营摘要");
    host.innerHTML = `<div class="brief-tools"><span></span>
      <div class="brief-modes" role="group" aria-label="摘要周期"></div>
      <button type="button" class="panel-source brief-copy">复制正文</button></div>
      <div class="brief-preview" aria-live="polite"></div>`;
    document.querySelector("#page").replaceChildren(host);
    const tabs = host.querySelector(".brief-modes");
    const copy = host.querySelector(".brief-copy");
    const caption = host.querySelector(".brief-tools>span");
    const preview = host.querySelector(".brief-preview");
    const current = () => host.isConnected && isCurrent();
    const keys = (grainModes[grain] || []).filter(key => reports[key]);
    if (!keys.length) {
      tabs.hidden = true;
      copy.disabled = true;
      preview.textContent = grain !== "month" ? "截至所选周期缺少完整日数据"
        : Object.keys(reports).length ? "当前订单批次未生成月报" : "所选月份暂无可用订单数据";
      return;
    }
    let mode = keys[0];
    for (const key of keys) {
      const tab = document.createElement("button");
      tab.type = "button";
      tab.textContent = reports[key].month_period ? (key === "mtd" ? "月表累计" : "月表汇总") : modes[key];
      tab.dataset.briefMode = key;
      tab.onclick = () => {
        if (!current()) return;
        mode = key;
        render();
      };
      tabs.append(tab);
    }
    function render() {
      const report = reports[mode];
      const result = compose(subject, mode, report, batch);
      for (const tab of tabs.children) tab.setAttribute("aria-pressed", String(tab.dataset.briefMode === mode));
      caption.replaceChildren();
      const [period, base] = periods(report);
      for (const text of base ? ["本期 " + period, "基期 " + base] : ["本期 " + period]) {
        const label = document.createElement("span");
        label.textContent = text;
        caption.append(label);
      }
      caption.title = (report.month_period ? "月表" : "日表") + "汇总 · 历史重算 · 批次 " + batch;
      preview.replaceChildren();
      const items = chartItems(result);
      const group = (lines, className) => {
        const section = document.createElement("div");
        section.className = className;
        for (const line of lines) {
          const p = document.createElement("p");
          for (const item of line) {
            const part = document.createElement("button");
            part.type = "button";
            if (item.model) {
              p.className = "brief-models";
              const change = document.createElement("b");
              change.textContent = (item.rate > 0 ? "+" : "−") + percent(item.rate);
              change.className = item.rate > 0 ? "brief-up" : "brief-down";
              part.append(item.model + " ", change);
              part.setAttribute("aria-label", item.chart.metric + " · " + item.model + " " +
                (item.rate > 0 ? "增长 " : "下降 ") + percent(item.rate));
            } else part.textContent = item.text;
            part.title = item.evidence;
            part.dataset.briefChart = item.chart.kind;
            part.onclick = () => {
              if (current()) openChart(mode, items.indexOf(item));
            };
            p.append(part);
          }
          section.append(p);
        }
        preview.append(section);
      };
      result.groups.forEach(lines => group(lines, "brief-column"));
      if (result.shares.length) group(result.shares, "brief-shares");
      copy.onclick = async () => {
        const copied = await copyText(result.text, current);
        if (current()) toast(copied ? "已复制经营摘要" : "复制失败，可选中正文复制");
      };
    }
    render();
  }
  // Both views resolve a link against the same immutable report, without sending business data to the portal.
  function chartItems(result) {
    return result.groups.flat(2).concat(result.shares.flat());
  }
  return {bind, compose, showChart, chartItems};
})();
