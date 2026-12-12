// Pure text and clickable evidence use the same fragments for both delivery modes.
window.OverviewBrief = (() => {
  const modes = {day: "日报", week: "周报", wtd: "本周同期"};
  const labels = {day: "经营日报", week: "经营周报", wtd: "经营周报（本周同期）"};
  const span = (start, end) => start === end ? start : start + " 至 " + end;
  const decimal = value => Math.abs(value) > 0 && Math.abs(value) < 0.005
    ? "不足 0.01" : String(Number(Math.abs(value).toFixed(2)));
  const percent = ratio => decimal(ratio * 100) + "%";
  const direction = value => value > 0 ? "增加" : "减少";
  const fragment = (text, evidence, sources) => ({text, evidence, sources});

  function describe(row) {
    const {metric, current, previous} = row;
    if (current == null) return metric + "本期数据不完整。";
    const amount = metric + " " + current + " 单";
    if (previous == null) return amount + "，基期数据不完整。";
    if (previous === 0) return current === 0 ? amount + "，与基期持平。" : metric + "从零增至 " + current + " 单。";
    const delta = current - previous;
    if (delta === 0) return amount + "，与基期持平，增幅 0%。";
    return amount + "，较基期" + direction(delta) + " " + Math.abs(delta) + " 单，" +
      (delta > 0 ? "增长" : "下降") + " " + percent(delta / previous) + "。";
  }

  function compose(subject, mode, report, batch) {
    const period = span(report.start, report.end), base = span(report.base_start, report.base_end);
    const refs = report.totals.flatMap(row => row.sources);
    const dates = "本期 " + period + "，基期 " + base;
    const lines = [
      [fragment(subject + labels[mode] + "（截至 " + report.end + "）", dates, refs)],
      [fragment(dates + "。批次 " + batch + "。", "日表汇总 · " + subject + " · " + dates, refs)]
    ];
    const quantity = n => n == null ? "数据不完整" : n + " 单";
    const evidence = (name, row) => name + "　" + period + "　" + quantity(row.current) +
      "　对比　" + base + "　" + quantity(row.previous);
    for (const row of report.totals) {
      lines.push([fragment(describe(row), evidence(row.metric, row), row.sources)]);
    }
    for (const row of report.totals) {
      if (!row.changes.length) continue;
      lines.push(row.changes.map((item, i) => {
        const delta = item.previous === 0 ? "从零增至 " + item.current :
          direction(item.delta) + " " + Math.abs(item.delta);
        const text = (i === 0 ? row.metric + "方面，" : "") + item.name + " " + delta +
          " 单" + (i === row.changes.length - 1 ? "。" : "，");
        return fragment(text, evidence(item.name + " · " + row.metric, item), item.sources);
      }));
    }
    for (const row of report.shares) {
      const change = row.delta > 0 ? "上升" : "下降";
      const text = row.name + "交车锁单占比由 " + percent(row.previous / row.previous_base) +
        " 变为 " + percent(row.current / row.current_base) + "，" + change + " " + decimal(row.delta) + " 个百分点。";
      const detail = row.name + "交车锁单 / 各分项锁单合计　" + base + "　" + row.previous + " / " +
        row.previous_base + " 单　→　" + period + "　" + row.current + " / " + row.current_base + " 单";
      lines.push([fragment(text, detail, row.sources)]);
    }
    return {lines, text: lines.map(line => line.map(item => item.text).join("")).join("\n")};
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

  let preference;
  function bind({reports, subject, grain, batch, isCurrent, jump, toast}) {
    const target = document.querySelector('#page [data-section-kind="history_table"] .panel-body');
    if (!target || !reports) return;
    const host = document.createElement("section");
    host.className = "order-brief";
    host.setAttribute("aria-label", "经营摘要");
    host.innerHTML = `<div class="brief-tools"><h3>经营摘要</h3><span>日表汇总 · 历史重算</span>
      <div class="brief-modes" role="group" aria-label="摘要周期"></div>
      <button type="button" class="panel-source brief-copy">复制正文</button></div>
      <div class="brief-preview" aria-live="polite"></div><div class="brief-proof" hidden></div>`;
    target.prepend(host);
    const tabs = host.querySelector(".brief-modes");
    const copy = host.querySelector(".brief-copy");
    const preview = host.querySelector(".brief-preview");
    const proof = host.querySelector(".brief-proof");
    const current = () => host.isConnected && isCurrent();
    const keys = Object.keys(modes).filter(key => reports[key]);
    if (!keys.length) {
      copy.disabled = true;
      preview.textContent = "截至所选周期缺少完整日数据";
      return;
    }
    const preferred = preference?.grain === grain ? preference.mode : (grain === "day" ? "day" : "week");
    let mode = keys.includes(preferred) ? preferred : keys[0];
    for (const key of keys) {
      const tab = document.createElement("button");
      tab.type = "button";
      tab.textContent = modes[key];
      tab.dataset.briefMode = key;
      tab.onclick = () => {
        if (!current()) return;
        mode = key;
        preference = {grain, mode};
        render();
      };
      tabs.append(tab);
    }
    function trace(button, item) {
      const opened = button.getAttribute("aria-expanded") === "true";
      preview.querySelector('[aria-expanded="true"]')?.setAttribute("aria-expanded", "false");
      proof.hidden = opened;
      if (opened) return;
      button.setAttribute("aria-expanded", "true");
      const caption = document.createElement("div");
      caption.textContent = item.evidence;
      proof.replaceChildren(caption);
      for (const source of item.sources) {
        const link = document.createElement("button");
        link.type = "button";
        link.className = "panel-source";
        link.textContent = source.note + " · 底表";
        link.title = source.file + " · " + source.sheet;
        link.onclick = () => { if (current()) jump(source); };
        proof.append(link);
      }
      proof.scrollIntoView({block:"nearest"});
    }
    function render() {
      const result = compose(subject, mode, reports[mode], batch);
      for (const tab of tabs.children) tab.setAttribute("aria-pressed", String(tab.dataset.briefMode === mode));
      proof.hidden = true;
      proof.replaceChildren();
      preview.replaceChildren();
      for (const line of result.lines) {
        const p = document.createElement("p");
        for (const item of line) {
          const part = document.createElement("button");
          part.type = "button";
          part.textContent = item.text;
          part.title = item.evidence;
          part.setAttribute("aria-expanded", "false");
          part.onclick = () => { if (current()) trace(part, item); };
          p.append(part);
        }
        preview.append(p);
      }
      copy.onclick = async () => {
        if (!current()) return;
        const copied = await copyText(result.text, current);
        if (current()) toast(copied ? "已复制经营摘要" : "复制失败，可选中正文复制");
      };
    }
    render();
  }
  return {bind, compose};
})();
