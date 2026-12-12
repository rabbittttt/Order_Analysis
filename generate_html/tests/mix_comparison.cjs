const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const context = {window: {}};
vm.runInNewContext(fs.readFileSync(path.resolve(__dirname, "../templates/mix_comparison.js"), "utf8"), context);
const {stageData, commonDates, rangesFor, compare, defaultPeriods, periodEnd} = context.window.MixComparison;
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
const data = stageData(facts, "版本", dates[3]);
const {ranges} = rangesFor(commonDates(data), dates);
const result = compare(data, ranges);
const max = result.options.find(v => v.label === "Max");
assert.deepEqual(Array.from(max.values, v => [v.before.count, v.before.base, v.after.count, v.after.base]),
  [[30,100,80,200],[20,50,15,50],[5,20,10,40]]);
assert.deepEqual(Array.from(max.values, v => Math.round(v.delta)), [10,-10,0]);
assert.equal(max.opposite, true);
assert.equal(max.same, false);
assert.deepEqual(Array.from(result.drift, Math.round), [10,10,0]);
assert.equal(compare([data[0],data[0],data[0]], ranges).options[0].same, true);
assert.equal(compare([data[0],data[0],data[2]], ranges).options[0].same, false);
assert.equal(periodEnd("26WK53","week"), "2027-01-03");
assert.equal(periodEnd("24-02","month"), "2024-02-29");
assert.equal(commonDates(stageData(facts, "版本", dates[1])).length, 2);
const partial = stageData([facts[0], facts[1], null], "版本", dates[3]);
assert.equal(compare(partial,ranges).options[0].values[2].delta, null);
assert.equal(compare(partial,ranges).options[0].opposite, true);
assert.equal(compare(partial,ranges).options[0].same, false);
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
const special = compare(stageData([renamed,zero,multi],"版本",dates[3]),ranges);
assert.equal(special.options.length,3);
assert.equal(special.options[0].label,"Pro");
assert.deepEqual([...special.drift], [null,null,null]);
const entry = special.options.find(v=>v.label==="Max");
assert.equal(entry.values[0].delta,null);
assert.equal(entry.values[1].before.share,null);
assert.equal(entry.values[1].after.share,0);
assert.ok(entry.values[2].delta>0);
multi.dimensions[0].basis[3]="另一口径";
assert.equal(compare(stageData([renamed,zero,multi],"版本",dates[3]),ranges).options[0].values[2].delta,null);
const incomplete = fact([50,50,60,60], [20,20,40,40]);
incomplete.dimensions[0].rows.push({label:"仅有占比",counts:[null,null,null,null],uncounted:[0,1]});
const observed = compare(stageData([incomplete,null,null],"版本",dates[3]),ranges);
assert.equal(observed.options.find(o => o.label === "仅有占比").values[0].before.reason, "缺少数量");
assert.equal(observed.drift[0], null);
assert.equal(compare(stageData([incomplete,null,null],"版本",dates[3]),[[dates[2]],[dates[3]]]).options.length, 2);
console.log("阶段对照算例、日期范围、缺失、改名、零值、分母及多选检查通过");
