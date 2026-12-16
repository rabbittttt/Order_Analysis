const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const context = {window: {}};
vm.runInNewContext(fs.readFileSync(path.resolve(__dirname, "../templates/mix_comparison.js"), "utf8"), context);
const {stageData, rangesFor, compare, defaultPeriods, periodEnd} = context.window.MixComparison;
const dates = ["2026-01-01", "2026-01-02", "2026-01-03", "2026-01-04"];
function fact(bases, counts) {
  return {
    dates: dates.slice(0, bases.length),
    dimensions: [{
      name: "版本", exclusive: true, bases,
      basis: bases.map(() => "版本有效选配数"),
      complete: bases.map(() => true),
      rows: [
        {label: "Max", counts},
        {label: "Pro", counts: bases.map((n, i) => n - counts[i])}
      ]
    }]
  };
}

const facts = [
  fact([10,90,100,100], [10,20,40,40]),
  fact([25,25,20,30], [10,10,10,5]),
  fact([10,10,20,20], [2,3,4,6])
];
const {ranges} = rangesFor(dates, dates);
const reports = facts.map(f => compare(stageData(f, "版本", dates[3]), ranges));
const max = reports.map(result => result.options.find(v => v.label === "Max"));
assert.deepEqual(max.map(v => [v.before.count, v.before.base, v.after.count, v.after.base]),
  [[30,100,80,200],[20,50,15,50],[5,20,10,40]]);
assert.deepEqual(max.map(v => Math.round(v.delta)), [10,-10,0]);
assert.deepEqual(reports.map(result => Math.round(result.drift)), [10,10,0]);
assert.equal(periodEnd("26WK53","week"), "2027-01-03");
assert.equal(periodEnd("24-02","month"), "2024-02-29");
assert.equal(stageData(facts[0], "版本", dates[1]).dates.size, 2);
assert.equal(stageData(null, "版本", dates[3]).dates.size, 0);
const short = fact([10,10],[0,2]);
assert.equal(stageData(short, "版本", dates[3]).dates.size, 2);
assert.equal(stageData(facts[1], "版本", dates[3]).dates.size, 4);
const sparse = [dates[0], dates[2], dates[3]];
assert.ok(rangesFor(sparse,dates).error);
assert.ok(rangesFor(dates,[dates[0],dates[1],dates[1],dates[3]]).error);
assert.deepEqual([...defaultPeriods(sparse,"week")], [dates[2],dates[2],dates[3],dates[3]]);
const renamed = fact([100,100,100,100], [20,20,0,0]);
const group = renamed.dimensions[0];
group.rows[0].counts = [20,20,null,null];
group.rows.push({label:"Max 新版", counts:[null,null,0,0]});
group.rows[1].counts = [80,80,100,100];
const zero = fact([0,0,80,80],[0,0,0,0]);
const multi = fact([50,50,60,60],[0,0,10,10]);
multi.dimensions[0].exclusive = false;
const [oldNames, noBase, multiple] = [renamed, zero, multi].map(f =>
  compare(stageData(f, "版本", dates[3]), ranges));
assert.equal(oldNames.options.length, 3);
assert.equal(oldNames.options[0].label, "Pro");
assert.equal(oldNames.drift, null);
assert.equal(noBase.drift, null);
assert.equal(multiple.drift, null);
assert.equal(oldNames.options.find(v => v.label === "Max").delta, null);
const entry = noBase.options.find(v => v.label === "Max");
assert.equal(entry.before.share, null);
assert.equal(entry.after.share, 0);
assert.ok(multiple.options.find(v => v.label === "Max").delta > 0);
multi.dimensions[0].basis[3]="另一口径";
assert.equal(compare(stageData(multi,"版本",dates[3]),ranges).options[0].delta,null);
const incomplete = fact([50,50,60,60], [20,20,40,40]);
incomplete.dimensions[0].rows.push({label:"仅有占比",counts:[null,null,null,null],uncounted:[0,1]});
const observed = compare(stageData(incomplete,"版本",dates[3]),ranges);
assert.equal(observed.options.find(o => o.label === "仅有占比").before.reason, "缺少数量");
assert.equal(observed.drift, null);
assert.equal(compare(stageData(incomplete,"版本",dates[3]),[[dates[2]],[dates[3]]]).options.length, 2);
console.log("阶段对照算例、日期范围、缺失、改名、零值、分母及多选检查通过");
