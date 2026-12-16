// Each board carries only its own daily counts. Both delivery modes use this comparison.
window.MixComparison = (() => {
  const stageNames = {small_order_mix: "小订", order_mix: "大定", lock_mix: "锁单"};
  const dayMs = 86400000;
  const iso = stamp => new Date(stamp).toISOString().slice(0, 10);
  const shift = (day, offset) => iso(Date.parse(day) + offset * dayMs);

  function periodEnd(period, grain) {
    if (grain === "day") return period;
    const match = /^(\d{2}|\d{4})(?:-?WK|[-/年])(\d{1,2})月?$/i.exec(period);
    if (!match) return null;
    const year = Number(match[1]) + (match[1].length === 2 ? 2000 : 0);
    const index = Number(match[2]);
    if (grain === "month") return iso(Date.UTC(year, index, 0));
    const jan4 = Date.UTC(year, 0, 4);
    return iso(jan4 + (index * 7 - (new Date(jan4).getUTCDay() || 7)) * dayMs);
  }

  const reported = (row, i) => Number.isFinite(row.counts[i]) || row.uncounted?.includes(i);

  function stageData(facts, dimension, end) {
    const group = facts?.dimensions.find(item => item.name === dimension);
    const dates = new Map(), rows = new Map();
    if (group) {
      facts.dates.forEach((day, i) => {
        if (day <= end && group.rows.some(row => Number.isFinite(row.counts[i]))) dates.set(day, i);
      });
      for (const row of group.rows) rows.set(row.label, row);
    }
    return {dates, rows, group, sources: facts?.sources || []};
  }

  function defaultPeriods(days, grain) {
    if (days.length < 2) return [];
    const end = days.at(-1);
    let run = 1;
    while (run < days.length && days.at(-1 - run) === shift(end, -run)) run++;
    const limit = grain === "month" ? 30 : grain === "week" ? 7 : 1;
    const length = Math.min(limit, Math.floor(run / 2));
    if (!length) return [days.at(-2), days.at(-2), end, end];
    return [shift(end, 1 - length * 2), shift(end, -length), shift(end, 1 - length), end];
  }

  function rangesFor(dates, selection) {
    if (dates.length < 2) return {error: "完整日期不足两天"};
    const [a, b, c, d] = selection;
    if (!a || !b || !c || !d || a > b || c > d || b >= c) return {error: "前后期日期缺失、倒置或重叠"};
    const ranges = [[a,b], [c,d]].map(([start, end]) => dates.filter(day => day >= start && day <= end));
    if (ranges.some((range, i) => range.length !== (Date.parse(selection[i*2+1]) - Date.parse(selection[i*2])) / dayMs + 1)) {
      return {error: "所选期间有缺日或未结束日期"};
    }
    return {ranges};
  }

  function sample(stage, row, days) {
    const indices = days.map(day => stage.dates.get(day));
    const sum = values => {
      if (!values || indices.some(i => !Number.isFinite(values[i]))) return null;
      return indices.reduce((total, i) => total + values[i], 0);
    };
    const count = sum(row?.counts);
    const bases = new Set(indices.map(i => stage.group.basis[i]));
    const basis = bases.size === 1 ? [...bases][0] : null;
    const base = basis ? sum(stage.group.bases) : null;
    const reason = count == null ? "缺少数量" : base == null ? "分母未确认" : base === 0 ? "分母为零" : "";
    return {count, base, basis, reason, share: reason ? null : count / base};
  }

  function compare(stage, ranges) {
    const days = ranges.flat(), options = [];
    for (const [label, row] of stage.rows) {
      if (!days.some(day => reported(row, stage.dates.get(day)))) continue;
      const [before, after] = ranges.map(range => sample(stage, row, range));
      const changed = before.basis && after.basis && before.basis !== after.basis;
      const delta = !changed && before.share != null && after.share != null
        ? 100 * (after.share - before.share) : null;
      options.push({label, before, after, delta, changed});
    }
    const magnitude = row => row.delta == null ? -1 : Math.abs(row.delta);
    options.sort((a, b) => magnitude(b) - magnitude(a) || a.label.localeCompare(b.label, "zh-CN"));
    const complete = stage.group?.exclusive && days.every(day => stage.group.complete[stage.dates.get(day)]);
    const drift = complete && options.length && options.every(row => row.delta != null)
      ? options.reduce((total, row) => total + Math.abs(row.delta), 0) / 2 : null;
    return {options, drift};
  }

  function bind({subjects, subject, moduleId, grain, period, getDashboard, jumpToSource, esc, fmt}) {
    const stageName = stageNames[moduleId];
    if (!stageName) return;
    const panel = document.querySelector('#page [data-section-kind="mix_comparison"]');
    if (!panel) return;
    const models = subjects.filter(item => item.type === "generation" && item.modules.includes(moduleId));
    if (!models.length) {
      panel.remove();
      return;
    }
    const host = panel.querySelector(".mix-compare");
    const asOf = periodEnd(period, grain);
    const percentage = value => Number.isFinite(value) ? (100 * value).toFixed(2) + "%" : "—";
    const points = value => {
      if (!Number.isFinite(value)) return "—";
      if (value === 0) return "0";
      const amount = Math.abs(value);
      return (value > 0 ? "+" : "−") + (amount < 0.005 ? "<0.005" : String(Number(amount.toFixed(2))));
    };
    const quantity = value => Number.isFinite(value) ? fmt(value) : "—";
    const sampleHtml = value => {
      if (value.reason && value.count == null && value.base == null) return `<small>${esc(value.reason)}</small>`;
      return `<b>${percentage(value.share)}</b><small>${quantity(value.count)} / ${quantity(value.base)}${value.reason ? " · " + esc(value.reason) : ""}</small>`;
    };

    mount();

    function mount() {
      host.innerHTML = `<div class="mix-controls">
        <label>代际<select data-model></select></label>
        <label>选配维度<select data-dimension></select></label>
        ${["前期", "后期"].map(name => `<div><span>${name}</span><div class="mix-dates">
          <input type="date" aria-label="${name}开始日期"><span>至</span><input type="date" aria-label="${name}结束日期">
        </div></div>`).join("")}
      </div>
      <div class="mix-output" aria-live="polite"></div>`;
      const model = host.querySelector("[data-model]");
      const dimension = host.querySelector("[data-dimension]");
      const dates = [...host.querySelectorAll('[type="date"]')];
      const output = host.querySelector(".mix-output");
      model.replaceChildren(...models.map(item => new Option(item.name, item.id)));
      const initial = models.find(item => item.id === subject.id) ||
        models.find(item => item.parent === subject.name || item.parent === subject.id) || models[0];
      model.value = initial.id;
      let revision = 0, facts, data, available = [];

      async function load() {
        const request = ++revision;
        const selected = models.find(item => item.id === model.value);
        const previous = dimension.value;
        dimension.disabled = true;
        dates.forEach(input => {input.disabled = true; input.value = "";});
        output.textContent = "正在读取选配明细…";
        try {
          const board = await getDashboard(selected.id, moduleId);
          if (request !== revision || !host.isConnected) return;
          facts = board?.views.day?.mix_facts;
          const names = new Set();
          for (const group of facts?.dimensions || []) {
            if (group.rows.some(row => facts.dates.some((day, i) => day <= asOf && reported(row, i)))) names.add(group.name);
          }
          dimension.replaceChildren(...[...names].map(name => new Option(name, name)));
          if (!names.size) {
            output.textContent = facts ? "截至所选周期暂无已结束的选配日数据" : "当前批次缺少" + stageName + "选配日数据";
            return;
          }
          dimension.value = names.has(previous) ? previous : names.has("版本") ? "版本" : [...names][0];
          dimension.disabled = false;
          resetDates();
        } catch (error) {
          if (request !== revision) return;
          output.innerHTML = '阶段明细读取失败 <button type="button" class="panel-source">重试</button>';
          output.querySelector("button").onclick = load;
        }
      }

      function resetDates() {
        data = stageData(facts, dimension.value, asOf);
        available = [...data.dates.keys()].sort();
        const defaults = defaultPeriods(available, grain);
        dates.forEach((input,i) => {
          input.min = available[0] || "";
          input.max = available.at(-1) || "";
          input.value = defaults[i] || "";
          input.disabled = !defaults.length;
        });
        render();
      }

      function render() {
        const selected = dates.map(input => input.value);
        const {ranges, error} = rangesFor(available, selected);
        if (error) {
          const span = available.length ? available[0] + " 至 " + available.at(-1) : "该期无有效日数量";
          output.innerHTML = `<div class="mix-status">${error} · ${esc(span)}</div>`;
          return;
        }
        const {options, drift} = compare(data, ranges);
        const bases = [...new Set(ranges.flat().map(day => data.group.basis[data.dates.get(day)]).filter(Boolean))];
        const basis = bases.join(" / ") || "未确认";
        const stat = drift == null ? "仅单项" : "结构漂移 " + Number(drift.toFixed(2)) + " 个百分点";
        const rows = options.map(({label, before, after, delta, changed}, index) => {
          const tone = delta > 0 ? "pos" : delta < 0 ? "neg" : "mix-muted";
          return `<tr><th scope="row"><button type="button" aria-expanded="false" data-option="${index}">${esc(label)}</button></th>
            <td>${sampleHtml(before)}</td><td>${sampleHtml(after)}</td>
            <td class="mix-delta ${tone}">${changed ? "口径不同" : points(delta)}</td></tr>`;
        });
        output.innerHTML = `<div class="mix-status"><span>分母 · ${esc(basis)}</span><span>${stat}</span></div>
          <div class="mix-table-scroll" tabindex="0"><table class="mix-table">
          <thead><tr><th scope="col">选项</th>
            <th scope="col">前期<small>数量 / 分母（单）</small></th>
            <th scope="col">后期<small>数量 / 分母（单）</small></th>
            <th scope="col">变化<small>百分点</small></th></tr></thead>
          <tbody>${rows.join("") || '<tr><td colspan="4">暂无可比选项</td></tr>'}</tbody></table></div>`;
        output.onclick = event => {
          const button = event.target.closest("[data-option]");
          if (!button) return;
          const row = button.closest("tr");
          const active = output.querySelector('[data-option][aria-expanded="true"]');
          if (active) {
            active.setAttribute("aria-expanded", "false");
            active.closest("tr").nextElementSibling.remove();
          }
          if (active === button) return;
          button.setAttribute("aria-expanded", "true");
          const detail = document.createElement("tr");
          detail.className = "mix-detail";
          const cell = detail.insertCell();
          cell.colSpan = 4;
          row.after(detail);
          showTrend(cell, options[Number(button.dataset.option)].label, ranges);
        };
      }

      function showTrend(cell, label, ranges) {
        const days = ranges.flatMap((range, i) => range.map(day => {
          const value = sample(data, data.rows.get(label), [day]);
          const width = value.share == null ? 0 : 100 * value.share;
          return `<tr><th scope="row">${i ? "后期" : "前期"} · ${day}</th>
            <td><div class="mix-daily"><i style="width:${width}%"></i>${sampleHtml(value)}</div></td></tr>`;
        }));
        cell.innerHTML = `<div class="mix-drill"><div class="mix-links"><strong>${esc(label)} · 逐日占比</strong></div>
          <div class="mix-days"><table><thead><tr><th>日期</th><th>${stageName}占比</th></tr></thead><tbody>${days.join("")}</tbody></table></div></div>`;
        data.sources.forEach((source, i) => {
          const link = document.createElement("button");
          link.type = "button";
          link.className = "panel-source";
          link.textContent = stageName + "底表" + (data.sources.length > 1 ? " " + (i+1) : "");
          link.title = source.file + " · " + source.sheet;
          link.onclick = () => jumpToSource(source);
          cell.querySelector(".mix-links").append(link);
        });
      }
      model.onchange = load;
      dimension.onchange = resetDates;
      for (const input of dates) input.onchange = render;
      load();
    }
  }
  return {bind, periodEnd, stageData, defaultPeriods, rangesFor, compare};
})();
