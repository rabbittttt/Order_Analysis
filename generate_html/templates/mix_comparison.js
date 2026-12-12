// Each board carries only its own daily counts. Both delivery modes use this comparison.
window.MixComparison = (() => {
  const stages = [
    {id: "small_order_mix", name: "小订"},
    {id: "order_mix", name: "大定"},
    {id: "lock_mix", name: "锁单"}
  ];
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
    return stages.map((stage, n) => {
      const data = facts[n];
      const group = data?.dimensions.find(item => item.name === dimension);
      const dates = new Map();
      const rows = new Map();
      if (group) {
        data.dates.forEach((day, i) => {
          if (day <= end && group.rows.some(row => Number.isFinite(row.counts[i]))) dates.set(day, i);
        });
        for (const row of group.rows) rows.set(row.label, row);
      }
      const reason = !data ? "缺少阶段日表" : !group ? "缺少该维度" : !dates.size ? "该期无有效日数量" : "";
      return {...stage, dates, rows, group, reason, sources: data?.sources || []};
    });
  }

  function commonDates(data) {
    const active = data.filter(stage => !stage.reason);
    if (!active.length) return [];
    return [...active[0].dates.keys()].filter(day => active.every(s => s.dates.has(day))).sort();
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
    if (dates.length < 2) return {error: "共同完整日期不足两天"};
    const [a, b, c, d] = selection;
    if (!a || !b || !c || !d || a > b || c > d || b >= c) return {error: "前后期日期缺失、倒置或重叠"};
    const ranges = [[a,b], [c,d]].map(([start, end]) => dates.filter(day => day >= start && day <= end));
    if (ranges.some((range, i) => range.length !== (Date.parse(selection[i*2+1]) - Date.parse(selection[i*2])) / dayMs + 1)) {
      return {error: "所选期间有缺日或未结束日期，无法按共同区间比较"};
    }
    return {ranges};
  }

  function sample(stage, row, days) {
    if (stage.reason) return {reason: stage.reason};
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

  function compare(data, ranges) {
    const labels = new Set();
    const days = ranges.flat();
    for (const stage of data) {
      for (const [label, row] of stage.rows) {
        if (days.some(day => reported(row, stage.dates.get(day)))) labels.add(label);
      }
    }
    const options = [...labels].map(label => {
      const values = data.map(stage => {
        const [before, after] = ranges.map(range => sample(stage, stage.rows.get(label), range));
        let delta = null;
        const changed = before.basis && after.basis && before.basis !== after.basis;
        if (!changed && before.share != null && after.share != null) {
          delta = 100 * (after.share - before.share);
        }
        return {before, after, delta, changed};
      });
      const deltas = values.map(v => v.delta).filter(Number.isFinite);
      const opposite = deltas.some(d => d > 0) && deltas.some(d => d < 0);
      const same = deltas.length === 3 && (deltas.every(d => d > 0) || deltas.every(d => d < 0));
      return {label, values, opposite, same, magnitude: Math.max(-1, ...deltas.map(Math.abs))};
    }).sort((a,b) => b.magnitude - a.magnitude || a.label.localeCompare(b.label, "zh-CN"));

    const drift = data.map((stage, index) => {
      if (stage.reason || !stage.group.exclusive || !days.every(day => stage.group.complete[stage.dates.get(day)])) return null;
      // Options only present in other stages are outside this stage's distribution.
      const local = options.filter(o => stage.rows.has(o.label) &&
        days.some(day => reported(stage.rows.get(o.label), stage.dates.get(day))));
      if (!local.length || local.some(o => o.values[index].delta == null)) return null;
      return local.reduce((total, o) => total + Math.abs(o.values[index].delta), 0) / 2;
    });
    return {options, drift};
  }
  function bind({subjects, subject, moduleId, grain, period, getDashboard, jumpToSource, esc, fmt}) {
    if (!stages.some(s => s.id === moduleId)) return;
    const panel = document.querySelector('#page [data-section-kind="structure_cards"]');
    if (!panel) return;
    const models = subjects.filter(item => item.type === "generation" && stages.some(s => item.modules.includes(s.id)));
    if (!models.length) return;
    const heading = panel.querySelector(".panel-head");
    const meta = heading.querySelector("span");
    const caption = meta?.textContent;
    const original = panel.querySelector(".structure-grid");
    const source = heading.querySelector("[data-panel-source]");
    const button = document.createElement("button");
    button.type = "button";
    button.className = "panel-source mix-open";
    button.textContent = "阶段对照";
    button.setAttribute("aria-expanded", "false");
    const host = document.createElement("div");
    host.className = "mix-compare";
    host.hidden = true;
    original.after(host);
    if (source) source.before(button);
    else heading.append(button);
    button.onclick = () => {
      const opening = host.hidden;
      host.hidden = !opening;
      original.hidden = opening;
      if (source) source.hidden = opening;
      if (meta) meta.textContent = opening ? "各阶段独立汇总 · 历史重算" : caption;
      button.textContent = opening ? "返回全景" : "阶段对照";
      button.setAttribute("aria-expanded", String(opening));
      if (opening && !host.childElementCount) mount();
    };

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

    function mount() {
      host.innerHTML = `<div class="mix-controls">
        <label>代际<select data-model></select></label>
        <label>选配维度<select data-dimension></select></label>
        ${["前期", "后期"].map(name => `<div><span>${name}</span><div class="mix-dates">
          <input type="date" aria-label="${name}开始日期"><span>至</span><input type="date" aria-label="${name}结束日期">
        </div></div>`).join("")}
        <label class="mix-opposite"><input type="checkbox">只看方向相反</label>
      </div>
      <div class="mix-output" aria-live="polite"></div>`;
      const model = host.querySelector("[data-model]");
      const dimension = host.querySelector("[data-dimension]");
      const dates = [...host.querySelectorAll('[type="date"]')];
      const opposite = host.querySelector('[type="checkbox"]');
      const output = host.querySelector(".mix-output");
      model.replaceChildren(...models.map(item => new Option(item.name, item.id)));
      const initial = models.find(item => item.id === subject.id) ||
        models.find(item => item.parent === subject.name || item.parent === subject.id) || models[0];
      model.value = initial.id;
      let revision = 0, facts, data, common = [];

      async function load() {
        const request = ++revision;
        const selected = models.find(item => item.id === model.value);
        const previous = dimension.value;
        dimension.disabled = true;
        dates.forEach(input => {input.disabled = true; input.value = "";});
        opposite.disabled = true;
        output.textContent = "正在读取选配明细…";
        try {
          const boards = await Promise.all(stages.map(stage =>
            selected.modules.includes(stage.id) ? getDashboard(selected.id, stage.id) : null));
          if (request !== revision || !host.isConnected) return;
          facts = boards.map(board => board?.views.day?.mix_facts);
          const names = new Set();
          for (const fact of facts) {
            if (!fact) continue;
            for (const group of fact.dimensions) {
              if (group.rows.some(row => fact.dates.some((day, i) => day <= asOf && reported(row, i)))) names.add(group.name);
            }
          }
          dimension.replaceChildren(...[...names].map(name => new Option(name, name)));
          if (!names.size) {
            output.textContent = "截至所选周期暂无已结束的选配日数据";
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
        common = commonDates(data);
        const defaults = defaultPeriods(common, grain);
        dates.forEach((input,i) => {
          input.min = common[0] || "";
          input.max = common.at(-1) || "";
          input.value = defaults[i] || "";
          input.disabled = !defaults.length;
        });
        opposite.disabled = !defaults.length;
        render();
      }

      function render() {
        const selected = dates.map(input => input.value);
        const {ranges, error} = rangesFor(common, selected);
        if (error) {
          const periods = data.map(stage => {
            const days = [...stage.dates.keys()];
            return stage.name + " · " + (stage.reason || days[0] + " 至 " + days.at(-1));
          });
          output.innerHTML = `<div class="mix-status">${error}</div><div>${esc(periods.join("　"))}</div>`;
          return;
        }
        const {options, drift} = compare(data, ranges);
        const filtered = opposite.checked ? options.filter(option => option.opposite) : options;
        const headers = data.map((stage, i) => {
          const basis = [...new Set(ranges.flat().map(day => stage.group?.basis[stage.dates.get(day)]).filter(Boolean))];
          const note = stage.reason || (basis.length ? basis.join(" / ") : "分母未确认");
          const stat = drift[i] == null ? "仅单项" : "结构漂移 " + Number(drift[i].toFixed(2)) + " 个百分点";
          return `<th colspan="3" scope="colgroup">${stage.name} <small>${esc(note)}</small>
            ${stage.reason ? "" : `<span>${stat}</span>`}</th>`;
        });
        const rows = filtered.map((option, index) => {
          const direction = option.opposite ? "方向相反" : option.same ? (option.values[0].delta > 0 ? "三阶段同升" : "三阶段同降") : "";
          const cells = option.values.map((entry, i) => {
            if (data[i].reason) return '<td colspan="3" class="mix-muted">—</td>';
            const delta = entry.delta;
            const tone = delta > 0 ? "pos" : delta < 0 ? "neg" : "mix-muted";
            return `<td>${sampleHtml(entry.before)}</td><td>${sampleHtml(entry.after)}</td>
              <td class="mix-delta ${tone}">${entry.changed ? "口径不同" : points(delta)}</td>`;
          });
          return `<tr><th scope="row"><button type="button" aria-expanded="false" data-option="${index}">${esc(option.label)}</button>
            ${direction ? `<small>${direction}</small>` : ""}</th>${cells.join("")}</tr>`;
        });
        const interval = days => days.length === 1 ? days[0] : days[0] + " 至 " + days.at(-1);
        output.innerHTML = `<div class="mix-status">共同完整区间　<span>${interval(ranges[0])}</span>　→　<span>${interval(ranges[1])}</span></div>
          <div class="mix-table-scroll" tabindex="0"><table class="mix-table">
          <thead><tr><th rowspan="2" scope="col">选项<br><small>数量 / 分母（单）</small></th>${headers.join("")}</tr>
          <tr>${'<th>前期</th><th>后期</th><th>变化<br>百分点</th>'.repeat(3)}</tr></thead>
          <tbody>${rows.join("") || '<tr><td colspan="10">暂无符合条件的选项</td></tr>'}</tbody></table></div>`;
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
          cell.colSpan = 10;
          row.after(detail);
          showTrend(cell, filtered[Number(button.dataset.option)].label, ranges);
        };
      }

      function showTrend(cell, label, ranges) {
        const head = data.map(stage => `<th>${stage.name}</th>`).join("");
        const days = ranges.flatMap((range, i) => range.map(day => {
          const values = data.map(stage => {
            const value = sample(stage, stage.rows.get(label), [day]);
            const width = value.share == null ? 0 : 100 * value.share;
            return `<td><div class="mix-daily"><i style="width:${width}%"></i>${sampleHtml(value)}</div></td>`;
          });
          return `<tr><th scope="row">${i ? "后期" : "前期"} · ${day}</th>${values.join("")}</tr>`;
        }));
        cell.innerHTML = `<div class="mix-drill"><div class="mix-links"><strong>${esc(label)} · 逐日占比</strong></div>
          <div class="mix-days"><table><thead><tr><th>日期</th>${head}</tr></thead><tbody>${days.join("")}</tbody></table></div></div>`;
        for (const stage of data) {
          stage.sources.forEach((source, i) => {
            const link = document.createElement("button");
            link.type = "button";
            link.className = "panel-source";
            link.textContent = stage.name + "底表" + (stage.sources.length > 1 ? " " + (i+1) : "");
            link.title = source.file + " · " + source.sheet;
            link.onclick = () => jumpToSource(source);
            cell.querySelector(".mix-links").append(link);
          });
        }
      }
      model.onchange = load;
      dimension.onchange = resetDates;
      for (const input of [...dates, opposite]) input.onchange = render;
      load();
    }
  }
  return {bind, periodEnd, stageData, commonDates, defaultPeriods, rangesFor, compare};
})();
