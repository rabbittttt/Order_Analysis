// The workbench text and order chart links share the same report fragments.
window.OverviewBrief = (() => {
  const modes = {
    day: {title: "经营日报", label: "日报", prior: "前一天"},
    week: {title: "经营周报", label: "近7天", prior: "前7天"},
    month: {title: "经营月报", label: "近30天", prior: "前30天"}
  };
  const calendarModes = {
    week: {title: "经营周报", label: "完整周", prior: "上周"},
    month: {title: "经营月报", label: "完整月", prior: "上月"}
  };
  const reportMode = (grain, report) => (report.calendar_period ? calendarModes : modes)[grain];
  const span = (start, end) => start === end ? start : start + " 至 " + end;
  const decimal = value => Math.abs(value) > 0 && Math.abs(value) < 0.005
    ? "不足 0.01" : String(Number(Math.abs(value).toFixed(2)));
  const percent = ratio => decimal(ratio * 100) + "%";
  const direction = value => value > 0 ? "增加" : "减少";
  const fragment = (text, evidence, sources, chart) => ({text, evidence, sources, chart});

  function describe(row, prior) {
    const {metric, current, previous} = row;
    if (current == null) return metric + "数据不完整。";
    const amount = metric + " " + current + " 单";
    if (previous == null) return amount + "，" + prior + "数据不完整。";
    if (previous === 0) return current === 0 ? amount + "，与" + prior + "持平。" : metric + "从零增至 " + current + " 单。";
    const delta = current - previous;
    if (delta === 0) return amount + "，与" + prior + "持平，增幅 0%。";
    return amount + "，较" + prior + direction(delta) + " " + Math.abs(delta) + " 单，" +
      (delta > 0 ? "增长" : "下降") + " " + percent(delta / previous) + "。";
  }

  function paceText(pace, prior) {
    const parts = ["日均 " + decimal(pace.mean) + " 单"];
    if (pace.previous_mean != null) {
      const diff = pace.mean - pace.previous_mean;
      parts.push(diff === 0 ? "与" + prior + "日均持平" :
        "较" + prior + "日均" + direction(diff) + " " + decimal(diff) + " 单");
    }
    if (pace.peak_date) parts.push(pace.peak_date.slice(5) + " 达到峰值 " + pace.peak + " 单");
    return parts.join("，") + "。";
  }

  function compose(subject, mode, report, batch) {
    const {title: heading, label, prior} = reportMode(mode, report);
    const period = span(report.start, report.end), base = span(report.base_start, report.base_end);
    const dates = period + " 对比 " + base;
    const title = subject + heading + (mode === "day" ? "" : "（" + label + "）");
    const quantity = n => n == null ? "数据不完整" : n + " 单";
    const comparison = (row, metric, name, kind = "trend") => {
      const label = (name || subject) + " · " + metric;
      const evidence = label + "　" + period + "　" + quantity(row.current) +
        "　对比　" + base + "　" + quantity(row.previous);
      const bars = [[base, row.previous], [period, row.current]];
      return fragment(describe(row, prior), evidence, row.sources, {kind, name, metric, label, bars});
    };
    const groups = report.totals.map(row => {
      const main = comparison(row, row.metric);
      const lines = [[main]];
      if (row.pace) {
        const pace = paceText(row.pace, prior);
        const chart = {...main.chart, bars: [[base + " 日均", row.pace.previous_mean], [period + " 日均", row.pace.mean]]};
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
    return {dates, period, base, groups, shares, text};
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
        if (report.source_period) {
          if (date === report.source_period) node.classList.add("brief-current");
          else if (date === report.base_period) node.classList.add("brief-base");
          return;
        }
        if (date >= report.start && date <= report.end) node.classList.add("brief-current");
        else if (date >= report.base_start && date <= report.base_end)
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
    host.innerHTML = '<div class="brief-tools"><span></span>' +
      '<button type="button" class="panel-source brief-copy">复制正文</button></div>' +
      '<div class="brief-preview" aria-live="polite"></div>';
    document.querySelector("#page").replaceChildren(host);
    const copy = host.querySelector(".brief-copy");
    const caption = host.querySelector(".brief-tools>span");
    const preview = host.querySelector(".brief-preview");
    const current = () => host.isConnected && isCurrent();
    const report = reports[grain];
    // Do not show old rolling-month results as completed calendar months.
    if (typeof report?.calendar_period !== "boolean") {
      copy.disabled = true;
      preview.textContent = Object.keys(reports).length ? "当前订单批次尚未更新摘要" :
        grain === "day" ? "所选日期暂无完整日数据" : "所选周期暂无完整" + (grain === "week" ? "周" : "月") + "报数据";
      return;
    }
    const mode = reportMode(grain, report);
    const result = compose(subject, grain, report, batch);
    const heading = document.createElement("strong");
    heading.textContent = mode.label;
    caption.append(heading);
    for (const text of [result.period, "对比 " + result.base]) {
      const label = document.createElement("span");
      label.textContent = text;
      caption.append(label);
    }
    const source = report.source_period ? (grain === "week" ? "周表" : "月表") : "日表";
    caption.title = source + "汇总 · 历史重算 · 批次 " + batch;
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
            if (current()) openChart(grain, items.indexOf(item));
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
  // Both views resolve a link against the same immutable report, without sending business data to the portal.
  function chartItems(result) {
    return result.groups.flat(2).concat(result.shares.flat());
  }
  return {bind, compose, showChart, chartItems};
})();
