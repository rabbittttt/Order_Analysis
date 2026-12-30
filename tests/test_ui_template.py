from __future__ import annotations

import os
import re
import shutil
import subprocess
import unittest
from pathlib import Path

from core.config import load_config


ROOT = Path(__file__).resolve().parents[1]


class DashboardTemplateTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node unavailable")
    def test_panel_copy_cleanup_retains_dates_scope_and_missing_data_meanings(self):
        script = (ROOT / "templates/dashboard.js").read_text(encoding="utf-8")
        helper = script[script.index("  function renderPanelMeta("):script.index("  function renderSections(")]
        checks = r"""
const assert=require('node:assert/strict');
const esc=value=>String(value).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
const render=new Function('esc',HELPER+';return renderPanelMeta;')(esc);
assert.equal(render('车型明细Sheet'),'');
assert.equal(render('图表Sheet · 月度变化'),'');
assert.equal(render('选配数量与占比趋势'),'');
assert.equal(render('颜色越深，主销SKU集中度越高'),'');
for(const value of ['直接读取门店类型原始数量和占比','逐日出单门店数之和 / 逐日门店数之和','逐日留存大定之和 / 该渠道日均门店数']){assert.equal(render(value),'<span>'+value+'</span>');assert.equal(render(value,'channel_panel'),'');}
assert.equal(render('新的渠道统计口径','channel_panel'),'<span>新的渠道统计口径</span>');
assert.equal(render('首销开启 2026-12-01 10:00 · 识别高峰时段与大定波动'),'<span>首销开启 2026-12-01 10:00</span>');
assert.equal(render('小订开启 2026-12-01 · 识别高峰时段与退订波动'),'<span>小订开启 2026-12-01</span>');
for(const value of ['各二级代际独立展示；总体留存率按数量加权','交车锁单口径','SKU数量（单周占比≤5%）','— 表示数据缺失或分母为0','不同代际分档不同','首销开启 2026-12-01 · 仅对应第2期','新增口径说明'])assert.equal(render(value),'<span>'+value+'</span>');
assert.equal(render('范围 <3 & >0'),'<span>范围 &lt;3 &amp; &gt;0</span>');
assert.equal(render(null),'');assert.equal(render('   '),'');
"""
        subprocess.run([shutil.which("node"), "-"], input=("const HELPER=" + repr(helper) + ";\n" + checks).encode("utf-8"),
                       cwd=ROOT, check=True, capture_output=True)

    @unittest.skipUnless(os.environ.get("ORDER_DASHBOARD_BROWSER_TESTS") == "1", "Opt-in browser layout regression")
    def test_embedded_header_stays_at_121_with_all_vehicle_shortcuts(self):
        import json
        import sys
        from tempfile import TemporaryDirectory
        from urllib.parse import urlparse
        from core.web_shell import b64gzip, render_dynamic_shell, write_static_shell
        from playwright.sync_api import sync_playwright

        names = ["问界 M5", "问界 M6", "问界 M7", "问界 M8", "问界 M9&M9U Ultimate", "智界 R7", "智界 S7", "享界 S9", "尊界 S800", "尚界 H5"]
        subjects = [{"id": "m" + str(index), "name": name + " 2026款", "type": "generation", "parent": name[:2], "has_lock_orders": True, "modules": ["overview", "raw"]} for index, name in enumerate(names)]
        catalog = {"dataset_id": "header-fixture", "meta": {"generated_at": "2026-12-01T12:00:00"}, "subjects": subjects,
                   "config": {"module_order": ["overview", "raw"], "module_labels": {"overview": "订单总览", "raw": "底表中心"}, "grain_labels": {"week": "周"}}, "raw_files": []}
        board = {"views": {"week": {"periods": ["26WK48"], "default_period": "26WK48", "pages": {"26WK48": {"kpis": [{"label": "大定", "value": 100, "unit": "单"}], "sections": []}}}}, "sources": []}
        blocks = {subject["id"] + "|overview": b64gzip(json.dumps(board)) for subject in subjects}
        artifacts = os.environ.get("ORDER_DASHBOARD_BROWSER_ARTIFACTS")
        if artifacts:
            Path(artifacts).mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="order-header-") as temporary, sync_playwright() as playwright:
            output = Path(temporary)
            runtime = output / "dynamic"
            render_dynamic_shell(ROOT / "templates", runtime)
            static = output / "static.html"
            write_static_shell(catalog, {}, blocks, ROOT / "templates", static)
            browser = playwright.chromium.launch(headless=True, channel="msedge" if sys.platform == "win32" else None)
            results = []
            try:
                for mode in ("dynamic", "static"):
                    for width in (2048, 1440, 768, 701, 700, 650, 390, 245):
                        with self.subTest(mode=mode, width=width):
                            context = browser.new_context(viewport={"width": width, "height": 844}, has_touch=width <= 390, reduced_motion="reduce")
                            def route(request_route):
                                path = urlparse(request_route.request.url).path
                                if path == "/":
                                    body = '<style>html,body{margin:0;height:100%}iframe{display:block;width:100%;height:100vh;border:0}</style><div id="frame-container"><iframe data-app="orderiq" src="/' + mode + '/?subject=m0&grain=week"></iframe></div>'
                                    return request_route.fulfill(content_type="text/html", body=body)
                                if "/api/" in path:
                                    resource = path.rsplit("/", 1)[-1]
                                    value = {"catalog": catalog, "dashboard": board, "annotations": {"entries": []}, "sync": {"dataset_id": "header-fixture", "phase": "idle"}}.get(resource, {})
                                    return request_route.fulfill(content_type="application/json", body=json.dumps(value))
                                asset = runtime / path.removeprefix("/dynamic/") if "/assets/" in path else (runtime / "index.html" if path.startswith("/dynamic/") else static)
                                content_type = "text/html" if asset.suffix == ".html" else {".js": "application/javascript", ".css": "text/css", ".png": "image/png"}[asset.suffix]
                                request_route.fulfill(content_type=content_type, body=asset.read_bytes())
                            context.route("**/*", route)
                            page = context.new_page()
                            errors = []
                            page.on("pageerror", lambda error: errors.append(str(error)))
                            page.goto("http://order-header.test/")
                            frame = page.frames[1]
                            frame.wait_for_function("document.querySelectorAll('[data-quick-generation]').length===10 && document.querySelector('#page').textContent.includes('100')")
                            def geometry():
                                return frame.evaluate("""() => ({top:document.querySelector('.topbar').getBoundingClientRect().height,bottom:document.querySelector('.module-bar').getBoundingClientRect().bottom,brandX:document.querySelector(".brand h1").getBoundingClientRect().x,brandY:document.querySelector(".brand h1").getBoundingClientRect().y,brandHeight:document.querySelector(".brand h1").getBoundingClientRect().height,brandRight:document.querySelector(".brand").getBoundingClientRect().right,fontSize:getComputedStyle(document.querySelector(".brand h1")).fontSize,fontWeight:getComputedStyle(document.querySelector(".brand h1")).fontWeight,lineHeight:getComputedStyle(document.querySelector(".brand h1")).lineHeight,fontFamily:getComputedStyle(document.querySelector(".brand h1")).fontFamily,quickFits:document.querySelector(".quick-generation-filter").scrollWidth<=document.querySelector(".quick-generation-filter").clientWidth,lastQuickRight:document.querySelector(".quick-generation-list").lastElementChild.getBoundingClientRect().right,quickRight:document.querySelector(".quick-generation-filter").getBoundingClientRect().right,labelGap:document.querySelector(".quick-generation-list").firstElementChild.getBoundingClientRect().left-document.querySelector(".quick-generation-filter>span").getBoundingClientRect().right,toolsFit:document.querySelector(".topbar-end").scrollWidth<=document.querySelector(".topbar-end").clientWidth,filtersRight:document.querySelector(".filters").getBoundingClientRect().right,toolsRight:document.querySelector(".topbar-end").getBoundingClientRect().right,brandBottom:document.querySelector(".brand").getBoundingClientRect().bottom,filtersBottom:document.querySelector(".topbar-end").getBoundingClientRect().bottom,quickTop:document.querySelector(".quick-generation-filter").getBoundingClientRect().top,quickBottom:document.querySelector(".quick-generation-filter").getBoundingClientRect().bottom,quickLeft:document.querySelector(".quick-generation-filter").getBoundingClientRect().left,quickWidth:document.querySelector(".quick-generation-filter").getBoundingClientRect().width,width:document.documentElement.clientWidth,scrollWidth:document.documentElement.scrollWidth,rows:new Set([...document.querySelectorAll('[data-quick-generation]')].map(button=>button.getBoundingClientRect().top)).size})""")
                            measured = geometry()
                            self.assertEqual(measured["top"], 64)
                            self.assertEqual(measured["bottom"], 121)
                            self.assertEqual(measured["rows"], 1)
                            inset = 12 if width <= 700 else 24
                            self.assertEqual(measured["brandX"], inset)
                            self.assertAlmostEqual(measured["brandY"] + measured["brandHeight"] / 2, 32, delta=.1)
                            self.assertEqual(measured["fontSize"], "19px")
                            self.assertEqual(measured["fontWeight"], "700")
                            self.assertAlmostEqual(float(measured["lineHeight"].removesuffix("px")), 21.85, delta=.02)
                            self.assertIn('"Noto Sans SC"', measured["fontFamily"])
                            self.assertLess(measured["brandRight"], measured["quickLeft"])
                            # Touch controls plus a 24px shortcut row cannot stack inside 64px.
                            # Phones share one scrollport. Wider screens keep two independent strips.
                            compact = width <= 640
                            toolbar = ".topbar-tools" if compact else ".topbar-end"
                            shortcuts = ".topbar-tools" if compact else ".quick-generation-filter"
                            for selector in ("#subjectSelect", "#grainSelect", "#periodSelect"):
                                rect = frame.locator(selector).bounding_box()
                                self.assertEqual(rect["height"], 44 if compact else 36)
                            if compact:
                                self.assertLess(measured["toolsRight"], measured["quickLeft"])
                                self.assertGreater(measured["filtersBottom"], measured["quickTop"])
                                self.assertEqual(frame.locator(toolbar).evaluate("el=>el.getBoundingClientRect().right"), width - inset)
                                self.assertEqual(frame.locator(toolbar).evaluate("el=>el.scrollLeft"), 0)
                                self.assertAlmostEqual(frame.locator("#subjectSelect").bounding_box()["x"], frame.locator(toolbar).bounding_box()["x"], delta=.5)
                            else:
                                self.assertLessEqual(measured["filtersBottom"], measured["quickTop"])
                                self.assertEqual(measured["quickRight"], width - inset)
                            self.assertLessEqual(measured["quickBottom"], 64)
                            self.assertAlmostEqual(measured["labelGap"], 4, delta=.5)
                            if measured["quickFits"]:
                                self.assertAlmostEqual(measured["lastQuickRight"], measured["quickRight"], delta=.5)
                            self.assertTrue(frame.locator(".brand-mark").evaluate("image => image.complete && image.naturalWidth>0 && getComputedStyle(image).display==='none'"))
                            frame.locator(".topbar").evaluate("node => node.classList.add('quick-generation-wrapped')")
                            self.assertEqual(geometry()["brandY"], measured["brandY"])
                            self.assertEqual(geometry()["quickLeft"], measured["quickLeft"])
                            frame.locator(".topbar").evaluate("node => node.classList.remove('quick-generation-wrapped')")
                            self.assertLessEqual(measured["scrollWidth"], width)
                            if measured["toolsFit"] and not compact:
                                self.assertAlmostEqual(measured["filtersRight"], measured["toolsRight"], delta=.5)
                            if artifacts:
                                Path(artifacts).mkdir(parents=True, exist_ok=True)
                                page.screenshot(path=str(Path(artifacts) / f"{mode}-{width}-initial.png"))
                            for selector in ("#subjectSelect", "#grainSelect button:not(:disabled)", "#periodSelect"):
                                frame.locator(selector).first.focus()
                                self.assertTrue(frame.evaluate("""strip => {const a=document.activeElement.getBoundingClientRect(),b=document.querySelector(strip).getBoundingClientRect();return a.left>=b.left-.5 && a.right<=b.right+.5 && a.top>=0 && a.bottom<=64}""", toolbar), selector)
                            buttons = frame.locator("[data-quick-generation]")
                            buttons.first.focus()
                            for index in range(len(names)):
                                focused = frame.evaluate("""selector => {const button=document.activeElement,strip=document.querySelector(selector),a=button.getBoundingClientRect(),b=strip.getBoundingClientRect();return {id:button.dataset.quickGeneration,visible:a.left>=b.left-.5 && a.right<=b.right+.5 && a.top>=0 && a.bottom<=64,height:a.height}}""", shortcuts)
                                self.assertTrue(focused["visible"], focused)
                                self.assertEqual(focused["height"], 24)
                                if index + 1 < len(names):
                                    page.keyboard.press("Tab")
                            for index in range(len(names)):
                                button = buttons.nth(index)
                                subject_id = button.get_attribute("data-quick-generation")
                                button.focus()
                                button.press("Enter")
                                frame.wait_for_function("id => document.querySelector('#subjectSelect').value===id && document.querySelector('[data-quick-generation=\"'+id+'\"]').getAttribute('aria-pressed')==='true'", arg=subject_id)
                                self.assertEqual(geometry()["bottom"], 121)
                            if width <= 390:
                                buttons.first.focus()
                                buttons.first.tap()
                                self.assertEqual(frame.locator("#subjectSelect").input_value(), buttons.first.get_attribute("data-quick-generation"))
                            frame.locator(shortcuts).evaluate("node => node.scrollLeft=node.scrollWidth")
                            self.assertAlmostEqual(geometry()["lastQuickRight"], width - inset, delta=.5)
                            self.assertEqual(geometry()["bottom"], 121)
                            self.assertFalse(errors, errors)
                            results.append({"mode": mode, **measured})
                            if artifacts:
                                Path(artifacts).mkdir(parents=True, exist_ok=True)
                                page.screenshot(path=str(Path(artifacts) / f"{mode}-{width}.png"))
                            context.close()
            finally:
                browser.close()
            if artifacts:
                (Path(artifacts) / "header-layout.json").write_text(json.dumps(results, indent=2), encoding="utf-8")

    @unittest.skipUnless(shutil.which("node"), "Node unavailable")
    def test_category_identity_and_directional_ranking_colors(self):
        script = (ROOT / "templates/dashboard.js").read_text(encoding="utf-8")
        palette = script[script.index("  const displayText ="):script.index("  const moduleIcons")]
        channels = script[script.index("  const channelLineColor="):script.index("  const channelColor=")]
        donut = script[script.index("  function renderPieChart("):script.index("  function renderStructureCards(")]
        ranks = script[script.index("  function renderRankCards("):script.index("  function renderRights(")]
        checks = r"""
const assert=require('node:assert/strict');
const activeChannels=['华为授权体验店','鸿蒙智行用户中心','华为旗舰店','华为智能生活馆','问界用户中心','智界用户中心','享界用户中心','综合店','尊界体验中心','尚界用户中心'];
assert.equal(new Set(activeChannels.map(channelLineColor)).size,activeChannels.length);
assert.equal(channelLineColor('其他渠道'),otherColor);
assert.equal(channelLineColor('华为授权体验店'),colors.blue);
const newNames=Array.from({length:20},(_,i)=>'新增分类'+i);
assert(new Set(newNames.map(channelLineColor)).size>8);
const names=['华为授权体验店','鸿蒙智行用户中心','某新渠道','其他渠道'];
const forward=categoryScale(names.slice(0,2)),reverse=categoryScale(names.slice(0,2));
const byName=new Map(names.map(name=>[name,forward(name)]));
for(const name of [...names].reverse())assert.equal(reverse(name),byName.get(name));
assert.equal(forward('其他渠道'),otherColor);
assert.equal(new Set(Object.values(colors)).size,8);
const donut=renderPieChart({rows:names.map(label=>({label,count:10}))},forward);
for(const name of names){
  assert(donut.includes('stroke="'+forward(name)+'"'));
  assert(donut.includes('background:'+forward(name)+'"></i><b title="'+name+'"'));
}
const cards={订单:[{rank:1,label:'某车型',rate:.125}]};
assert(renderRankCards(cards,'rise').includes('+12.5%'));
assert(renderRankCards(cards,'drop').includes('−12.5%'));
const topCards={问界:Array.from({length:7},(_,index)=>({rank:index+1,label:'选配'+(index+1)}))};
const topFive=renderRankCards(topCards,'',5);
assert(topFive.includes('问界 · TOP5'));
assert.equal((topFive.match(/<li>/g)||[]).length,5);
assert(!topFive.includes('选配6'));
assert(renderRankCards({问界:topCards.问界.slice(0,3)},'',5).includes('问界 · TOP3'));
"""
        subprocess.run([shutil.which("node"), "-e", palette + channels + donut + ranks + checks], check=True, capture_output=True)

    @unittest.skipUnless(shutil.which("node"), "Node unavailable")
    def test_structure_trends_keep_option_identity_periods_and_counts(self):
        script = (ROOT / "templates/dashboard.js").read_text(encoding="utf-8")
        palette = script[script.index("  const displayText ="):script.index("  const moduleIcons")]
        colors = script[script.index("  const mixColorScales"):script.index("  let moduleLabels")]
        series = script[script.index("  function structureTrends("):script.index("  function renderFunnel(")]
        totals = script[script.index("  function mixPeriodTotals("):script.index("  function renderMixLabels(")]
        checks = r"""
const assert=require('node:assert/strict'),channelKnown=Number.isFinite;
global.window={};
require('./templates/trend_annotations.js');
require('./templates/mix_comparison.js');
const versions=[
  [{label:'A',share:.7,count:7},{label:'B',share:.3,count:3}],
  [{label:'B',share:.8,count:16},{label:'A',share:.2,count:4}],
  [{label:'B',share:.7,count:7},{label:'C',share:.3,count:null}],
  [{label:'C',share:0,count:0}],
  [{label:'未来新增',share:1,count:12}]
];
const periods=['26WK51','26WK52','26WK53','27WK01','27WK02'];
const pages=Object.fromEntries(periods.map((p,i)=>[p,{sections:[{kind:'structure_cards',data:[
 {name:'版本',rows:versions[i]},{name:'电池包',rows:[{label:'80度',share:1,count:10}]}
]}]}]));
const battery={periods:periods.slice(1),series:[
  {name:'80度',shares:[1,0,null,.5],counts:[20,0,null,6]},
  {name:'100度',shares:[0,1,null,.5],counts:[0,10,null,6]}
]};
const trends=structureTrends({periods,pages},'27WK01',battery);
assert.deepEqual(trends.map(row=>row.dimension),['版本','电池包']);
const ordered=structureTrends({periods,pages,structure_order:[['电池包',[]],['版本',['B','A','C']]]},'27WK01',battery);
assert.deepEqual(ordered.map(row=>row.dimension),['电池包','版本']);
assert.deepEqual(ordered[1].series.map(row=>row.name),['B','A','C']);
assert.deepEqual(ordered[1].series[0].shares,[.3,.8,.7,null]);
assert.deepEqual(trends[1].periods,periods.slice(0,4));
assert.deepEqual(trends[1].series[0].shares,[null,1,0,null]);
assert.deepEqual(trends[1].series[0].counts,[null,20,0,null]);
assert.deepEqual(mixPeriodTotals(trends[1].periods,trends[1].series),[null,20,10,null]);
const group=trends[0];
assert.deepEqual(group.periods,periods.slice(0,4));
assert.deepEqual(group.series.map(row=>row.name),['A','B','C']);
assert.deepEqual(group.series[0].counts,[7,4,null,null]);
assert.deepEqual(group.series[1].shares,[.3,.8,.7,null]);
assert.deepEqual(mixPeriodTotals(group.periods,group.series),[10,20,null,0]);
assert.deepEqual(structureTrends({periods,pages},'26WK51')[1].series[0].counts,[10]);
// An omitted date is zero orders. A missing count on a reported date stays unknown.
const days=['2024-02-28','2024-03-01','2024-03-03'];
const dayPages=Object.fromEntries(days.map((d,i)=>[d,pages[periods[i]]]));
const dayBattery={periods:days,series:[{name:'80度',counts:[7,null,9],shares:[1,1,1]}]};
const daily=structureTrends({periods:days,pages:dayPages},days[1],dayBattery,'day');
assert.deepEqual(daily[0].periods,['2024-02-28','2024-02-29','2024-03-01']);
assert.deepEqual(daily[0].series[0].shares,[.7,null,.2]);
assert.deepEqual(mixPeriodTotals(daily[0].periods,daily[0].series),[10,0,20]);
assert.deepEqual(daily[1].series[0].shares,[1,null,1]);
assert.deepEqual(mixPeriodTotals(daily[1].periods,daily[1].series),[7,0,null]);
assert.equal(days.length,3);
assert.deepEqual(Object.keys(dayPages),days);
assert.deepEqual(mixTrendPeriods(['26WK52','27WK02'],'week'),['26WK52','26WK53','27WK01','27WK02']);
assert.deepEqual(mixTrendPeriods(['25WK52','26WK01'],'week'),['25WK52','26WK01']);
assert.deepEqual(mixTrendPeriods(['25-12','26-03'],'month'),['25-12','26-01','26-02','26-03']);
assert.deepEqual(mixTrendPeriods(['2024-01','2024-03'],'month'),['2024-01','2024-02','2024-03']);
const assigned=optionColor('A','版本');
assert.notEqual(assigned,optionColor('B','版本'));
assert.equal(assigned,optionColor('A','版本'));
assert.equal(optionColor('80度','电池包'),stackedTrendPalette[0]);
assert.equal(optionColor('80 kWh','电池包'),optionColor('80度','电池包'));
"""
        subprocess.run([shutil.which("node"), "-"], input=(palette + colors + series + totals + checks).encode("utf-8"), cwd=ROOT,
                       check=True, capture_output=True)

    def test_trend_annotations_use_compact_markers_with_complete_details(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('Node unavailable')
        script = (ROOT / 'templates/trend_annotations.js').read_text(encoding='utf-8')
        dashboard = (ROOT / 'templates/dashboard.js').read_text(encoding='utf-8')
        self.assertIn("...(subject()?.stage_annotations||[]).map(note=>({...note,source:'stage'}))", dashboard)
        checks = r'''
const assert=require('assert'),render=window.TrendAnnotations.render;
const notes=[
  {date:'2026-11-10',text:'政策调整和上市节奏需要完整说明'.repeat(5)},
  {date:'2026-11-10',text:'同日第二条完整事件'},
  {date:'2026-11-11',text:'WWWWWWW <img src=x onerror="alert(1)"> & "报价"'},
  {date:'2026-11-17',text:'下一期短批注'}
],original=JSON.stringify(notes);
const decode=text=>text.replace(/&quot;|&#39;|&lt;|&gt;|&amp;/g,value=>({'&quot;':'"','&#39;':"'",'&lt;':'<','&gt;':'>','&amp;':'&'}[value]));
const attribute=(markup,name)=>Number(markup.match(new RegExp(name+'="([\\d.]+)"'))[1]);
const escapeForTest=text=>text.replace(/[&<>"']/g,char=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
const periods={day:['2026-11-10','2026-11-11','2026-11-17'],week:['26WK46','2026WK46','26WK47'],month:['2026-11']};
for(const width of [120,320,768]){
  for(const grain of ['day','week','month']){
    const anchorYs=periods[grain].map((_,index)=>34+index*20);
    const result=render(notes,periods[grain],grain,{left:16,step:(width-32)/periods[grain].length,width,anchorYs});
    const groups=[...result.markup.matchAll(/<g class="trend-annotation"[\s\S]*?<\/g>/g)].map(match=>match[0]);
    const rectangles=[];
    for(const group of groups){
      const key=group.match(/data-annotation-period="([^"]+)"/)[1];
      const expected=notes.filter(note=>window.TrendAnnotations.dateKey(note.date,grain)===key).map(note=>note.date+' '+note.text).join('\n');
      const aria=decode(group.match(/aria-label="([^"]*)"/)[1]);
      const title=decode(group.match(/<title>([\s\S]*?)<\/title>/)[1]);
      assert.equal(aria,expected,'Full details remain available to assistive technology');
      assert.equal(title,expected,'Full details remain available in the native tooltip');
      const label=decode(group.match(/<text[^>]*>([\s\S]*?)<\/text>/)[1]);
      assert(label.length>0&&label.length<expected.length,'Visible marker stays compact');
      const rect=group.match(/<rect class="trend-annotation-box"([^>]*)>/)[1];
      const x=attribute(rect,'x'),y=attribute(rect,'y'),w=attribute(rect,'width'),h=attribute(rect,'height');
      assert(x>=4&&x+w<=width-4+1e-8,'Boxes stay inside the chart');
      assert(y>=4&&h<=20,'Markers use a fixed compact height');
      const indices={day:[0,1,2],week:[0,2],month:[0]};
      const index=indices[grain][rectangles.length];
      assert(Math.abs(anchorYs[index]-y-h-10)<1e-8,'Each marker stays ten pixels above its own bar');
      assert(Math.abs(x+w/2-(16+(index+.5)*(width-32)/periods[grain].length))<1e-8,'Marker stays centered on its period');
      rectangles.push({x,y,w,h});
    }
    assert.equal(groups.length,grain==='day'?3:grain==='week'?2:1,'Same period is grouped once');
    for(let i=0;i<rectangles.length;i++)for(let j=i+1;j<rectangles.length;j++){
      const a=rectangles[i],b=rectangles[j];
      assert(a.x+a.w+6<=b.x+1e-8||b.x+b.w+6<=a.x+1e-8,'Adjacent markers keep a horizontal gap');
    }
    assert(!result.markup.includes('<img'),'No injected markup');
  }
}
const visible = (text,step,source) => {
  const periods=['2026-09-10','2026-09-11'];
  const events=periods.map(date=>({date,text,source}));
  const result=render(events,periods,'day',{left:20,step,width:400});
  return decode(result.markup.match(/<text[^>]*>(.*?)<\/text>/)[1]);
};
assert.equal(visible('教师节关单',100),'教师节关单');
assert.equal(visible('教师节关单',52),'节关单');
assert.equal(visible('教师节关单',40),'关单');
assert.equal(visible('限时权益调整',40),'调整');
assert.equal(visible('假期中秋关单',40),'关单');
for(const [name,short] of [['小订开始','小订'],['大定开始','大定'],['首销结束','首销']]){
  const full='车型 '+name;
  assert.equal(visible(full,100,'stage'),full,'Stage labels retain the full name when it fits');
  assert.equal(visible(full,66,'stage'),name,'Stage labels prefer the complete milestone');
  assert.equal(visible(full,40,'stage'),short,'Narrow stage labels retain the phase identity');
  assert.equal(visible(full,28,'stage'),'·','Stage labels do not show an ambiguous one-character suffix');
  assert.equal(visible(full,40),name.slice(-2),'Manual labels keep taking the suffix even for milestone text');
}
for(const [full,name,step,event] of [
  ['问界 M5 2025款 小订开始','M5 2025',106,'小订开始'],
  ['问界 M7 2024款 Ultra版 大定开始','M7 2024',106,'大定开始'],
  ['问界 M9 Ultimate 2026款 大定开始','M9 2026',106,'大定开始'],
  ['智界 Z7T 2026款 首销结束','Z7T 2026',116,'首销结束'],
  ['问界 M9&M9U 2026款 第2阶段 小订开始','M9&M9U 2026',140,'小订开始']
]){
  assert.equal(visible(full,200,'stage'),name+' '+event,'Automatic model labels omit brand, model-year suffix and version details');
  assert.equal(visible(full,step,'stage'),name+' '+event.slice(0,2),'Keep model and year with a two-character milestone when the full milestone does not fit');
  assert.equal(visible(full,40,'stage'),event.slice(0,2),'Narrow markers retain the milestone identity');
  const note=Object.freeze({date:'2026-09-10',text:full,source:'stage'});
  const details=render([note],['2026-09-10'],'day',{left:20,step:200,width:400}).markup;
  assert(details.includes('aria-label="2026-09-10 '+escapeForTest(full)+'"'),'Automatic labels preserve every original detail in the accessible tooltip');
  assert(details.includes('<title>2026-09-10 '+escapeForTest(full)+'</title>'),'Native tooltip preserves brand, version and stage details');
}
assert.equal(visible('问界 M5 2025款',200),'问界 M5 2025款','Manual model text is not reformatted');
const stageCount=render([{date:'2026-09-10',text:'车型 小订开始',source:'stage'},{date:'2026-09-10',text:'手动活动说明'}],['2026-09-10'],'day',{left:20,step:100,width:400});
assert(stageCount.markup.includes('>2条</text>'),'Mixed-source events retain the event count');
assert(stageCount.markup.includes('2026-09-10 车型 小订开始\n2026-09-10 手动活动说明'),'Counted events retain all full details');
assert.equal(JSON.stringify(notes),original,'Rendering preserves source annotations');
assert.deepEqual(render(notes,[], 'day',{left:16,step:42,width:320}),{height:0,markup:''});
'''
        result = subprocess.run([node, '-e', 'const window={};\n' + script + checks],
                                text=True, encoding='utf-8', capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_reused_number_formatter_preserves_existing_display(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('Node unavailable')
        script = (ROOT / 'templates/dashboard.js').read_text(encoding='utf-8')
        formatter = script[script.index('  const displayText ='):script.index('  const colors =')]
        checks = r'''
const assert=require('assert');
const values=[0,-0,NaN,Infinity,-Infinity,1.05,-1.05,1234567.89,Number.MAX_VALUE,Number.MIN_VALUE];
for(let i=-1000;i<=1000;i++)values.push(i/13);
for(const value of values)assert.strictEqual(fmt(value),value.toLocaleString('zh-CN',{maximumFractionDigits:1}));
assert.strictEqual(fmt('<净大定>'),'&lt;留存大定&gt;');
assert.strictEqual(escapeHtml('<净大定>'),'&lt;净大定&gt;');
assert.strictEqual(fmt(null),'');
'''
        subprocess.run([node, '-e', formatter + checks], check=True, capture_output=True)

    def test_sku_unknown_values_are_distinct_from_real_zero(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node unavailable")
        script = (ROOT / "templates/dashboard.js").read_text(encoding="utf-8")
        runtime = script[script.index("  const displayText ="):script.index("  const RHYTHM_LAYOUT=")]
        runtime += script[script.index("  function renderSkuHeatmap("):script.index("  function renderComboMatrix(")]
        runtime += script[script.index("  function renderComboMatrix("):script.index("  function renderColumns(")]
        runtime += script[script.index("  function renderColumns("):script.index("  function renderCancelCards(")]
        checks = r'''
const assert=require('assert'),values=[null,0,.25,NaN,Infinity,undefined],original=[...values],periods=values.map((_,index)=>'W'+index);
const data={groups:[{name:'外饰组合',periods,rows:[{rank:'TOP1',label:'黑色',values}]}]},matrix=renderComboMatrix(data);
const cells=[...matrix.matchAll(/<div class="combo-matrix-cell"([^>]*)>(.*?)<\/div>/g)];
assert.equal(cells.length,values.length);
assert.deepEqual(cells.map(cell=>cell[2].replace(/<[^>]*>/g,'')),['—','0.0%','25.0%','—','—','—']);
for(const index of [0,3,4,5])assert(!cells[index][1].includes('background'),'unknown ratio must not receive a numeric heat color');
assert(cells[1][1].includes('background'),'real zero remains a known heatmap value');
const heat=renderSkuHeatmap({periods,rows:[{label:'TOP1',values}]});
assert.equal((heat.match(/>—<\/div>/g)||[]).length,4);assert(heat.includes('>0.0%</div>'));
const tailRows=[{label:'未知',value:null},{label:'真实零',value:0},{label:'已知',value:5},{label:'非有限',value:Infinity}],tail=renderTailDistribution(tailRows);
assert.deepEqual([...tail.matchAll(/class="column-data-label"[^>]*>([^<]*)<\/b>/g)].map(match=>match[1]),['—','0','5','—']);
const positiveHeight=html=>[...html.matchAll(/height:([\d.]+)%/g)].map(match=>Number(match[1])).filter(height=>height>0);
assert.deepEqual(positiveHeight(tail),positiveHeight(renderTailDistribution([{label:'已知',value:5}])),'unknown counts must not alter the numeric scale');
assert.deepEqual(values,original);assert.equal(tailRows[0].value,null);assert.equal(tailRows[1].value,0);
assert(!matrix.includes('NaN')&&!matrix.includes('Infinity')&&!tail.includes('NaN')&&!tail.includes('Infinity'));
'''
        subprocess.run([node, "-e", runtime + checks], check=True, capture_output=True)

    @staticmethod
    def rhythm_runtime():
        script = (ROOT / "templates/dashboard.js").read_text(encoding="utf-8")
        helpers = script[script.index("  const displayText ="):script.index("  function avoidLabelY(")]
        adapters = script[script.index("  function renderLaunch(data){"):script.index("  function renderColumns(rows,color){")]
        return helpers + adapters

    def test_launch_chart_keeps_blank_gaps_and_real_zero(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('Node unavailable')
        data = "{periods:['D1','D2','D3','D4'],metrics:{'当日小订转大定数量':[20,null,40,0],'当日直接大定数量':[60,null,160,0],'累计小订转大定数量':[999,999,999,999],'累计直接大定数量':[9999,9999,9999,9999],'累计小订转化率':[.1,null,.2,0]}}"
        result = subprocess.run([node, '-e', self.rhythm_runtime() + 'process.stdout.write(renderLaunch(' + data + '));'],
                                text=True, encoding='utf-8', capture_output=True, check=True)
        self.assertEqual(result.stdout.count('<circle'), 3)
        self.assertEqual(result.stdout.count('<rect data-rhythm-bar='), 6)
        self.assertIn('>0</text>', result.stdout)
        self.assertIn('尚未更新或不完整', result.stdout)
        self.assertIn('D3 · 当日直接大定 160 · 当日小订转大 40 · 来源合计 200', result.stdout)
        self.assertIn('累计小转大率（累计小转大÷总小订）', result.stdout)
        self.assertIn('>20.0%</text>', result.stdout)
        self.assertNotIn('>999</text>', result.stdout)
        self.assertNotIn('>9999</text>', result.stdout)
        path = re.search(r'<path[^>]*\bd="([^"]*)"', result.stdout)[1]
        self.assertEqual(path.count('M'), 2)
        self.assertEqual(path.count('L'), 1)
        self.assertNotIn('NaN', result.stdout)

    def test_launch_sources_only_use_current_period_and_do_not_fill_unknown_with_zero(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('Node unavailable')
        checks = r'''
const assert=require('assert');
const metrics={'当日大定数量':[100,50,30],'当日小订转大数量':[40,null,10]},original=JSON.stringify(metrics);
const html=renderLaunch({periods:['D1','D2','D3'],metrics});
assert(html.includes('D1 · 当日直接大定 60 · 当日小订转大 40 · 来源合计 100'));
assert(html.includes('D3 · 当日直接大定 20 · 当日小订转大 10 · 来源合计 30'));
assert.equal((html.match(/<rect data-rhythm-bar=/g)||[]).length,4);
assert.equal((html.match(/<title>[^<]*尚未更新或不完整/g)||[]).length,1);
assert.equal(JSON.stringify(metrics),original,'display renderer must not change metrics');
for(const missing of [{'累计直接大定数量':[100],'累计小订转大数量':[40]}, {'当日大定数量':[100]}]){
 const unavailable=renderLaunch({periods:['D1'],metrics:missing});
 assert(!unavailable.includes('<rect data-rhythm-bar='));assert(unavailable.includes('尚未更新或不完整'));
}
const dated=renderLaunch({periods:['D1','D2'],dates:['2026/8/3','26-08-04'],metrics:{'当日小订转大数量':[10,10],'当日直接大定数量':[30,20]} });
assert(dated.includes('>08-03</tspan>'));assert(dated.includes('>08-04</tspan>'));
const week=renderLaunch({periods:['W1','W2','W3'],dates:['25WK12','25WK13','25WK14'],metrics,grain:'week'});
assert(week.includes('当周直接大定'));assert(!week.includes('当日'));assert(!week.includes('累计直接大定</span>'));
assert(week.includes('>25WK12</tspan>'));assert(week.includes('>W1</tspan>'),'weekly axis should retain both Wn and the source week label');
const rates=renderLaunch({periods:['D1','D2'],metrics:{'当日小订转大数量':[10,10],'当日直接大定数量':[30,20],'累计小订转化率':[.1,.2],'累计直接大定占比':[.75,50/70],'累计直接大定进度':[.6,1]}});
assert(rates.includes('>20.0%</text>'));assert(rates.includes('71.4%'));assert(!rates.includes('>100.0%</text>'));assert(!rates.includes('累计直接大定进度\t'));
const targets=[...rates.matchAll(/class="rhythm-day-hit"[^>]*aria-label="([^"]*)"/g)].map(match=>match[1]);
assert.deepEqual(targets[1].split('\n'),['D2','来源合计\t30','当日小订转大\t10','当日直接大定\t20']);
assert.deepEqual(targets[3].split('\n'),['D2','累计小转大率\t20.0%','累计直接大定占比\t71.4%']);
assert(rates.includes('D2 · 当日直接大定 20 · 当日小订转大 10 · 来源合计 30'));
'''
        subprocess.run([node, '-'], input=(self.rhythm_runtime() + checks).encode('utf-8'), check=True, capture_output=True)

    def test_legacy_launch_matrix_reuses_only_matching_date_rows(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('Node unavailable')
        script = (ROOT / 'templates/dashboard.js').read_text(encoding='utf-8')
        self.assertIn("state.module==='launch_rhythm'?injectLaunchDateRows", script)
        helper = script[script.index('  function injectLaunchDateRows('):script.index('  function renderSections(')]
        checks = r'''
const assert=require('assert');
const source={file:'首销期订单节奏.xlsx',sheet:'问界 M5 2026款by天'};
const launch={kind:'launch_composite',source,data:{periods:['D1','D2','D3'],dates:['2026-08-01','',null],grain:'day'}};
const legacy={kind:'matrix',title:'首销期完整指标',source,data:{columns:['首销指标','D1','D2','D3'],rows:[['当日大定数量',10,20,30]]}};
const original=JSON.stringify(legacy);
const dated=injectLaunchDateRows([launch,legacy])[1];
assert.deepEqual(dated.data.rows,[['日期','2026-08-01','',null],['当日大定数量',10,20,30]]);
assert.equal(JSON.stringify(legacy),original,'legacy payload must not be mutated');
const current={...legacy,data:{...legacy.data,rows:[['日期','2026-08-01','',null],...legacy.data.rows]}};
assert.equal(injectLaunchDateRows([launch,current])[1].data.rows.length,2,'existing date rows must not duplicate');
const phase2Source={file:'首销期订单节奏.xlsx',sheet:'问界 M5 2026款by天第2期'};
const phase2={...launch,source:phase2Source,data:{periods:['D1','D2','D3'],dates:['2026-09-01','',null],grain:'day'}};
const phase2Matrix={...legacy,source:phase2Source};
assert.deepEqual(injectLaunchDateRows([launch,phase2,phase2Matrix])[2].data.rows[0],['日期','2026-09-01','',null],'exact source match selects the right phase');
const weekly={...legacy,title:'第1期 · 完整指标',source:undefined,data:{columns:['首销指标','W1','W2'],rows:[['当周大定数量',1,2]]}};
const weeklyLaunch={kind:'launch_composite',source:{file:'首销期订单节奏.xlsx',sheet:'week'},data:{periods:['W1','W2'],dates:['26WK31',''],grain:'week'}};
assert.deepEqual(injectLaunchDateRows([weeklyLaunch,weekly])[1].data.rows[0],['周期','26WK31','']);
const differentSource={...legacy,source:{file:'other.xlsx',sheet:'other'}};
assert.equal(injectLaunchDateRows([launch,differentSource])[1].data.rows.length,1,'known source differences must not fall back to period order');
const ambiguous={...legacy,source:{file:'other.xlsx',sheet:'other'}};
const second={...launch,source:{file:'another.xlsx',sheet:'another'}};
assert.equal(injectLaunchDateRows([launch,second,ambiguous])[2].data.rows.length,1,'ambiguous period matches must stay unchanged');
const wrong={...legacy,data:{...legacy.data,columns:['首销指标','D1','D4']}};
assert.equal(injectLaunchDateRows([launch,wrong])[1].data.rows.length,1,'misaligned periods must stay unchanged');
const unrelated={...legacy,title:'其他完整指标'};
assert.equal(injectLaunchDateRows([launch,unrelated])[1].data.rows.length,1,'unrelated matrices must stay unchanged');
'''
        subprocess.run([node, '-e', helper + checks], check=True, capture_output=True)

    def test_rhythm_charts_use_shared_compact_presentation(self):
        script = (ROOT / "templates/dashboard.js").read_text(encoding="utf-8")
        css = (ROOT / "templates/dashboard.css").read_text(encoding="utf-8")
        adapters = script[script.index('  function renderLaunch(data){'):script.index('  function renderColumns(rows,color){')]
        self.assertEqual(adapters.count('return renderRhythmChart('), 5)
        self.assertNotIn('<svg', adapters)
        self.assertNotIn('<rect', adapters)
        self.assertNotIn('hourlyPlotHeight', script)
        self.assertNotIn('rhythmLineLabelY', script)
        self.assertIn('bindRhythmCharts();', script)
        self.assertIn('rhythmObserver?.disconnect()', script)
        self.assertNotIn('.hourly-bars', css)
        self.assertNotIn('.hourly-chart', css)
        self.assertNotIn('.rhythm-hourly-chart', css)
        self.assertNotIn('.launch-chart', css)
        self.assertNotIn('rhythm-label-background', script + css)
        self.assertNotIn('rhythm-grid-line', script + css)
        self.assertEqual(css.count('.rhythm-chart {'), 1)
        self.assertIn('height:var(--rhythm-frame-height)', css)
        self.assertIn('overflow-x:auto', css)

    @unittest.skipUnless(shutil.which('node'), 'Node.js required')
    def test_daily_cancellation_uses_published_totals_and_separate_hover_values(self):
        checks = r'''
const assert=require('node:assert/strict');
const row={period:'2026-12-01',daily:3,big_daily:null,total_daily:10,small_rate:0,big_rate:null};
const html=renderDailyCancel([row]);
assert(html.includes('data-total="10"'));
assert(html.includes('data-rhythm-bar="total" data-value="10"'));
assert(!html.includes('data-rhythm-bar="small"'));
assert(!html.includes('data-rhythm-bar="big"'));
assert(html.includes('退订合计\t10\n当日小订退\t3\n当日大定退\t—'));
assert(!html.includes('退订合计 13'));
const conflict=renderDailyCancel([{...row,big_daily:9}]);
assert(conflict.includes('data-total="10"')&&!conflict.includes('data-rhythm-bar="big"'));
const zero=renderDailyCancel([{...row,total_daily:0}]);
assert(zero.includes('data-total="0"')&&!zero.includes('data-total="3"'));
const unknown=renderDailyCancel([{...row,total_daily:null}]);
assert(unknown.includes('data-total=""')&&unknown.includes('退订合计 —'));
const split=renderDailyCancel([{...row,big_daily:7}]);
assert(split.includes('data-total="10"')&&split.includes('data-rhythm-bar="small" data-value="3"'));
assert(split.includes('data-rhythm-bar="big" data-value="7"')&&!split.includes('data-rhythm-bar="total"'));
'''
        subprocess.run(['node', '-'], input=(self.rhythm_runtime() + checks).encode('utf-8'), check=True)

    def test_rhythm_geometry_is_fixed_pixel_and_labels_cannot_drift(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('Node unavailable')
        checks = r'''
const assert=require('assert');
for(const count of [1,14,24,100])for(const width of [320,768,1440]){
 const g=rhythmGeometry(count,width);assert.equal(g.barWidth,28);assert.equal(g.height,224);assert.equal(g.frameHeight,240);
 assert.equal(g.plotHeight,160);assert.equal(g.step,40);assert.equal(g.left,g.right);
 assert.equal(g.width,60+count*40,'wide screens must not stretch the column gaps');
}
const point={x:100,y:100},geometry=rhythmGeometry(2,500),occupied=[],points=[point],original=JSON.stringify([occupied,points]);
const placed=rhythmLineLabel(point,'40.0%',occupied,points,[],geometry);
assert(placed&&Math.abs(placed.y-point.y)<=24);assert.equal(JSON.stringify([occupied,points]),original);
const completed={x:100,y:geometry.top};
assert(rhythmLineLabel(completed,'100.0%',[],[completed],[],geometry),'100% endpoint needs space above the plot');
assert.equal(rhythmLineLabel(point,'40.0%',[{left:0,right:500,top:0,bottom:260}],points,[],geometry),null,'hide instead of moving away from its point');
const close=renderDailyCancel(Array.from({length:14},(_,i)=>({period:'D'+(i+1),daily:10,big_daily:10,small_rate:.06,big_rate:.02})));
const labelled=[...close.matchAll(/data-rhythm-label="line"[^>]*data-series="([^"]+)"/g)].map(match=>match[1]);
assert.equal(labelled.filter(key=>key==='small_rate').length,14);assert.equal(labelled.filter(key=>key==='big_rate').length,14,'nearby curves must retain every label');
const scenarios=[[0,0],[1,1],[.5,.5],[.06,.02],[.00001,.0001],[null,0],['0','0.7'],[undefined,''],['invalid',null]];
for(const values of scenarios){
 const rows=Array.from({length:100},(_,i)=>({period:'D'+(i+1),daily:i%3?10:0,big_daily:i%2?10:0,small_rate:values[0],big_rate:values[1]})),before=JSON.stringify(rows),html=renderDailyCancel(rows);
 const known=values.filter(value=>value!=null&&value!==''&&Number.isFinite(Number(value))).length,nonzero=values.filter(value=>value!=null&&value!==''&&Number.isFinite(Number(value))&&Number(value)!==0).length;
 assert.equal((html.match(/data-rhythm-point=/g)||[]).length,100*known);
 assert.equal((html.match(/data-rhythm-label="line"/g)||[]).length,100*nonzero,'only exact-zero rates omit labels; rounded nonzero rates retain labels');
 assert.equal(JSON.stringify(rows),before,'display must not modify source values');
}
const missing=renderDailyCancel([{period:'D1',daily:1,big_daily:2,small_rate:null,big_rate:0},{period:'D2',daily:1,big_daily:2,small_rate:.1,big_rate:null},{period:'D3',daily:1,big_daily:2,small_rate:null,big_rate:1}]);
assert(missing.includes('小订退率 — · 大定退率 0.0%'));
assert.equal((missing.match(/data-rhythm-label="line"/g)||[]).length,2);
assert.equal((missing.match(/>0.0%<\/text>/g)||[]).length,0);
const rounded=renderDailyCancel([{period:'D1',daily:1,big_daily:2,small_rate:.00001,big_rate:0}]);
assert.equal((rounded.match(/>0.0%<\/text>/g)||[]).length,1,'a nonzero value rounded to 0.0% must stay visible');
const other=renderSmallOrderRhythm([{period:'D1',orders:10,retained:0,cancel:10,retention_rate:0}]);
assert.equal((other.match(/data-rhythm-label="line"/g)||[]).length,1,'other rhythm charts retain their zero labels');
'''
        subprocess.run([node, '-'], input=(self.rhythm_runtime() + checks).encode('utf-8'), check=True, capture_output=True)

    def test_rhythm_line_labels_keep_series_colors_over_bars(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('Node unavailable')
        checks = r'''
const assert=require('assert');
const spec={title:'color',rows:[{label:'D1',total:100,values:{bar:100},rates:{rate:.5}}],maxValue:120,series:[{key:'bar',label:'bar',color:'#1677FF'}],lines:[{key:'rate',label:'rate',color:'#00B578',textColor:'#102238',digits:1}]};
const html=renderRhythmSvg(spec,320),lineLabel=html.match(/<text class="rhythm-value-label rhythm-line-label"[^>]*>/)?.[0];
assert(lineLabel,'line percentage label should render');
assert(lineLabel.includes('data-series="rate"'));
assert(lineLabel.includes('fill:#00B578'),'line label must use its series color');
assert(!lineLabel.includes('fill:#102238'),'bar overlap must not neutralize line label color');
'''
        subprocess.run([node, '-'], input=(self.rhythm_runtime() + checks).encode('utf-8'), check=True, capture_output=True)

    def test_rhythm_preserves_every_total_before_allocating_rate_labels(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('Node unavailable')
        checks = r'''
const assert=require('assert');
const rows=Array.from({length:24},(_,i)=>({label:'2026-10-'+String(i+1).padStart(2,'0'),total:i===0?null:i*35,values:{orders:i*35},rates:{rate:i/24}}));
const spec={title:'test',rows,maxValue:chartMax(rows.map(row=>row.total)),series:[{key:'orders',label:'orders',color:'#1677ff'}],lines:[{key:'rate',label:'rate',color:'#0070c0'}]},before=JSON.stringify(spec);
for(const width of [320,768,1440,1920]){
 const html=renderRhythmSvg(spec,width),labels=[...html.matchAll(/data-rhythm-label="total" data-index="(\d+)"[^>]*>([^<]*)<\/text>/g)];
 assert.equal(labels.length,24,'every column has its total, even beside a rate curve');
 labels.forEach((match,index)=>{assert.equal(Number(match[1]),index);assert.equal(match[2],index===0?'—':fmt(index*35));});
 assert(!html.includes('rhythm-label-background')&&!html.includes('rhythm-grid-line'));
}
const smallDays=renderSmallOrderRhythm(['2026-10-01','2026-10-03'].map(period=>({period,stage_start:'2026-10-01',orders:5,retained:5,cancel:0})));
assert(smallDays.includes('<title>2026-10-01 · D1</title>'));
assert.match(smallDays,/>10-01<\/tspan>[^<]*<tspan[^>]*>D1<\/tspan>/);
assert.match(smallDays,/>10-03<\/tspan>[^<]*<tspan[^>]*>D3<\/tspan>/);
const launchDays=renderLaunch({grain:'day',periods:['D4'],dates:['2026-10-09'],metrics:{'当日大定数量':[3],'当日小订转大数量':[1],'累计小订转化率':[.5]}});
assert.equal((launchDays.match(/>10-09<\/tspan>[^<]*<tspan[^>]*>D4<\/tspan>/g)||[]).length,2);
assert.equal(JSON.stringify(spec),before);
assert.equal(rhythmAxisText('D1'),'D1');assert.equal(rhythmAxisText('23时'),'23时');
const larger=rhythmLabelBox('12345',50,50,10),smaller=rhythmLabelBox('12345',50,50,9);
assert(smaller.right-smaller.left<larger.right-larger.left,'collision measurement must honor the smaller font');
'''
        subprocess.run([node, '-'], input=(self.rhythm_runtime() + checks).encode('utf-8'), check=True, capture_output=True)

    def test_rhythm_labels_avoid_points_and_keep_hourly_tooltip_values(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node unavailable")
        checks = r'''
const assert=require('assert');
const smallRows=[{period:'D1',hour:'0',count:1,cancel:0},{period:'D1',hour:'19',count:10000,cancel:1},{period:'D2',hour:'0',count:2,cancel:1}],before=JSON.stringify(smallRows);
const smallHtml=renderHourlyChart(smallRows,'总计');
const hourTargets=html=>[...html.matchAll(/<rect[^>]+tabindex="0"[^>]+aria-label="([^"]+)"/g)].map(match=>match[1].split('\n'));
const smallHours=hourTargets(smallHtml);
assert.equal(smallHours.length,24);
assert(smallHours[19][0].includes('19时')&&smallHours[19][0].includes('总计'));
assert.deepEqual(smallHours[19].slice(1).map(line=>line.split('\t')[1]),['10,000','9,999','1']);
assert.equal((smallHtml.match(/data-rhythm-row=/g)||[]).length,24);
assert(smallHtml.includes('小订留存 9,999')&&smallHtml.includes('退订 1 · 总计 10,000'));
assert(smallHtml.includes('退订 1 · 总计 3'));
assert(!renderHourlyChart(smallRows,'D1').includes('总计 3</title>'));
assert.equal(JSON.stringify(smallRows),before);
const launchHtml=renderLaunchHourlyChart([{period:'D1',hour:'19',orders:10000,small:9999,direct:1}],'D1');
const launchHours=hourTargets(launchHtml);
assert.equal(launchHours.length,24);
assert(launchHours[19][0].includes('19时')&&launchHours[19][0].includes('D1'));
assert.deepEqual(launchHours[19].slice(1).map(line=>line.split('\t')[1]),['10,000','9,999','1']);
assert.equal((launchHtml.match(/data-rhythm-row=/g)||[]).length,24);
assert(launchHtml.includes('小订转大 9,999')&&launchHtml.includes('直接大定 1 · 总计 10,000'));
assert(!/data-rhythm-label="segment"[^>]*>1<\/text>/.test(launchHtml),'too-small segment cannot force a label outside the bar');
'''
        subprocess.run([node, "-"], input=(self.rhythm_runtime() + checks).encode("utf-8"), check=True, capture_output=True)

    def test_day_period_selector_uses_chronological_order(self):
        script = (ROOT / "templates" / "dashboard.js").read_text(encoding="utf-8")
        sorter = script[script.index("function sortPeriods"):script.index("async function renderFilters")]
        self.assertIn("return pa-pb;", sorter)
        self.assertNotIn("return pb-pa;", sorter)

    def test_runtime_logs_use_a_flat_timestamped_generate_html_file(self):
        main = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn('log_dir = output_dir / "log"', main)
        self.assertIn('log_dir.mkdir(parents=True, exist_ok=True)', main)
        self.assertIn('strftime("%Y%m%d_%H%M%S")', main)
        self.assertIn('f"generate_html_{timestamp}.log"', main)
        self.assertNotIn('output_dir / "generation.log"', main)
        self.assertNotIn('write_text("\\n".join(warnings)', main)
        self.assertIn('legacy_warning_file.unlink()', main)

    def test_raw_table_supports_freezing_first_row_and_title_columns(self):
        script = (ROOT / "templates" / "dashboard.js").read_text(encoding="utf-8")
        css = (ROOT / "templates" / "dashboard.css").read_text(encoding="utf-8")
        self.assertIn("rawFreezeRow:true,rawFreezeColumn:false,rawFreezeFirstColumn:true", script)
        self.assertIn('aria-label="锁窗格"', script)
        self.assertIn('id="rawFreezeRow"', script)
        self.assertIn('id="rawFreezeColumn"', script)
        self.assertIn('id="rawFreezeFirstColumn"', script)
        self.assertIn("锁定标题列", script)
        self.assertIn('classList.toggle("freeze-row",state.rawFreezeRow)', script)
        self.assertIn('classList.toggle("freeze-column",state.rawFreezeColumn||state.rawFreezeFirstColumn)', script)
        self.assertIn("function rawCellIsData(value)", script)
        self.assertIn("function rawTitleColumnCount(rows)", script)
        self.assertIn("function applyRawFrozenColumns(rows)", script)
        self.assertIn('data-raw-col="${col}"', script)
        self.assertIn("applyRawFrozenColumns(filtered)", script)
        self.assertIn(".raw-table.freeze-row .data-table th", css)
        self.assertIn(".raw-table.freeze-column .data-table .raw-frozen-column", css)
        self.assertIn(".raw-table.freeze-row.freeze-column .data-table th.raw-frozen-column", css)
        node = shutil.which("node")
        if not node:
            self.skipTest("Node unavailable")
        runtime = script[script.index("  function rawCellIsData"):script.index("  function renderRawTable")]
        checks = r'''
const assert=require('assert'),state={rawFreezeColumn:true,rawFreezeFirstColumn:false},frames=[];
const classes=()=>({values:new Set(),add(...names){names.forEach(name=>this.values.add(name))},remove(...names){names.forEach(name=>this.values.delete(name))},toggle(name,on){on?this.values.add(name):this.values.delete(name)}});
const cells=Array.from({length:4},(_,col)=>({col,classList:classes(),style:{removeProperty(name){delete this[name]}},getBoundingClientRect(){return {width:100}}}));
const root={isConnected:true,classList:classes(),querySelectorAll(selector){return selector.startsWith('[data-raw-col=')?cells.filter(cell=>cell.col===Number(selector.match(/"(\d+)"/)[1])):cells.filter(cell=>cell.classList.values.has('raw-frozen-column'))}};
const $=()=>root,requestAnimationFrame=callback=>frames.push(callback),flush=()=>{while(frames.length)frames.shift()()},frozen=()=>cells.filter(cell=>cell.classList.values.has('raw-frozen-column')).map(cell=>cell.col);
const rows=[['品牌','车型','数量','占比'],['问界','M9',12,.5]],before=JSON.stringify(rows);
applyRawFrozenColumns(rows);flush();assert.deepEqual(frozen(),[0,1],'title mode preserves multiple title columns');
state.rawFreezeColumn=false;state.rawFreezeFirstColumn=true;applyRawFrozenColumns(rows);flush();assert.deepEqual(frozen(),[0]);
applyRawFrozenColumns([['编号','名称'],[1,'门店']]);flush();assert.deepEqual(frozen(),[0],'first column freezes even when numeric');
state.rawFreezeColumn=true;state.rawFreezeFirstColumn=false;applyRawFrozenColumns(rows);
state.rawFreezeColumn=false;state.rawFreezeFirstColumn=true;applyRawFrozenColumns(rows);flush();assert.deepEqual(frozen(),[0],'stale animation frame must not restore title columns');
applyRawFrozenColumns(rows);state.rawFreezeFirstColumn=false;applyRawFrozenColumns(rows);flush();assert.deepEqual(frozen(),[],'turning off before paint stays off');
state.rawFreezeFirstColumn=true;applyRawFrozenColumns([]);flush();assert.deepEqual(frozen(),[],'empty tables are safe');
assert.equal(JSON.stringify(rows),before,'freezing does not modify cell values');
'''
        subprocess.run([node, "-e", runtime + checks], check=True, capture_output=True)



    def test_filters_are_the_last_control_group_in_the_topbar(self):
        template = (ROOT / "templates" / "dashboard.html").read_text(encoding="utf-8")
        script = (ROOT / "templates" / "dashboard.js").read_text(encoding="utf-8")
        css = (ROOT / "templates" / "dashboard.css").read_text(encoding="utf-8")
        topbar = template.split('<header class="topbar">', 1)[1].split("</header>", 1)[0]
        self.assertIn('class="topbar-main"', topbar)
        self.assertIn('<section class="filters" id="filters"', topbar)
        self.assertLess(topbar.index('class="top-actions"'), topbar.index('id="filters"'))
        self.assertIn('id="quickGenerationList"', topbar)
        self.assertGreater(topbar.index('id="quickGenerations"'), topbar.index('</section>'))
        self.assertIn("latestQuickGenerations", script)
        self.assertIn("syncTopbarQuickLayout", script)
        self.assertIn("quick-generation-wrapped", script)
        self.assertIn("generationShortName", script)
        self.assertIn('data-quick-generation', script)
        self.assertIn("replace(/\\s+Ultimate\\b/ig,'U')", script)
        self.assertIn("replace(/\\s+典藏大观\\b/g,'大观')", script)
        self.assertIn("const generationAggregate=name=>", script)
        self.assertIn("const candidates=DATA.subjects.filter(item=>item.type==='generation')", script)
        self.assertIn("yearLabel=year?` ${String(year).slice(-2)}`:''", script)
        self.assertIn(".quick-generation-list", css)
        self.assertIn(".topbar.quick-generation-wrapped>.quick-generation-filter", css)
        self.assertIn("flex-wrap:wrap", css)
        self.assertNotIn("overflow-x:auto", css[css.index(".quick-generation-list"):css.index(".quick-generation-button")])
        module_bar = template.split('<aside class="module-bar">', 1)[1].split("</aside>", 1)[0]
        self.assertNotIn('id="filters"', module_bar)

    def test_topbar_shows_generation_time_and_filter_controls(self):
        template = (ROOT / "templates" / "dashboard.html").read_text(encoding="utf-8")
        script = (ROOT / "templates" / "dashboard.js").read_text(encoding="utf-8")
        topbar = template.split('<header class="topbar">', 1)[1].split("</header>", 1)[0]
        self.assertIn('id="syncStatus"', topbar)
        self.assertIn('select id="subjectSelect" aria-label="分析主体"', topbar)
        self.assertIn('id="grainSelect"', topbar)
        self.assertIn('select id="periodSelect" aria-label="分析周期"', topbar)
        self.assertIn("生成时间 ${String(generatedAt).replace('T',' ')}", script)
        self.assertIn('id="syncStatus" role="status" aria-live="polite" hidden', topbar)

    @unittest.skipUnless(shutil.which("node"), "Node.js is required for quick-generation filtering")
    def test_quick_generations_hide_special_and_outdated_variants(self):
        result = subprocess.run(
            ["node", str(ROOT / "tests" / "quick_generations.cjs")],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_raw_center_keeps_static_time_filter_placeholders(self):
        script = (ROOT / "templates" / "dashboard.js").read_text(encoding="utf-8")
        css = (ROOT / "templates" / "dashboard.css").read_text(encoding="utf-8")
        self.assertIn('$("#grainSelect").closest(".filter-group").style.display=""', script)
        self.assertNotIn('$("#grainSelect").closest("label")', script)
        self.assertIn('if(state.module==="raw"){', script)
        self.assertIn("Object.entries(DATA.config.grain_labels)", script)
        self.assertIn("按所选表格范围", script)
        self.assertIn('period.disabled=true', script)
        self.assertIn('$("#periodSelect").disabled=false', script)
        self.assertIn(".topbar .filters select:disabled", css)
        self.assertIn("cursor:not-allowed", css)

    def test_navigation_is_a_single_left_sidebar(self):
        template = (ROOT / "templates" / "dashboard.html").read_text(encoding="utf-8")
        css = (ROOT / "templates" / "dashboard.css").read_text(encoding="utf-8")
        script = (ROOT / "templates" / "dashboard.js").read_text(encoding="utf-8")
        self.assertIn('<div class="app-shell">', template)
        self.assertIn('<aside class="module-bar">', template)
        self.assertIn("grid-template-columns:minmax(0,1fr)", css)
        self.assertIn("flex-flow:row nowrap", css)
        self.assertIn('.module-bar[data-scroll-left="true"]::before', css)
        self.assertIn('.module-bar[data-scroll-right="true"]::after', css)
        self.assertIn("function syncModuleNavOverflow()", script)

    def test_brand_logo_is_embedded_as_an_accessible_decorative_image(self):
        template = (ROOT / "templates" / "dashboard.html").read_text(encoding="utf-8")
        self.assertIn('class="brand-mark" src="__BRAND_LOGO__" alt="" aria-hidden="true"', template)
        self.assertTrue((ROOT / "templates" / "brand-logo.png").exists())

    def test_config_supports_either_chart_source_and_requested_module_order(self):
        config = load_config(ROOT / "config.json")
        self.assertIn(config["chart_render_mode"], {"original", "generated"})
        self.assertEqual(config["chart_render_mode"], "generated")
        self.assertLess(
            config["module_order"].index("cancellation"),
            config["module_order"].index("launch_rhythm"),
        )
        self.assertEqual(
            config["module_order"].index("channel_analysis"),
            config["module_order"].index("launch_rhythm") + 1,
        )
        self.assertEqual(config["module_labels"]["conversion"], "订单转化")
        from modules.conversion import ConversionModule
        self.assertEqual(ConversionModule.label, "订单转化")

    def test_generated_chart_renderers_include_visible_data_labels(self):
        script = (ROOT / "templates" / "dashboard.js").read_text(encoding="utf-8")
        self.assertIn('class="rhythm-value-label rhythm-', script)
        self.assertIn('data-rhythm-label', script)
        self.assertIn("segment-data-labels", script)
        self.assertIn("column-data-label", script)
        self.assertIn("data-rhythm-bar", script)
        self.assertIn("data-launch-hourly-select", script)
        self.assertIn("renderLaunchHourlyChart", script)
        self.assertIn('<span>分时口径</span><select data-hourly-select', script)
        self.assertIn('<span>分时口径</span><select data-launch-hourly-select', script)
        self.assertIn('["总计",...days]', script)
        self.assertIn('replace(/[ T]00:00:00$/, "")', script)

    def test_pie_charts_show_direct_percentage_labels(self):
        script = (ROOT / "templates" / "dashboard.js").read_text(encoding="utf-8")
        css = (ROOT / "templates" / "dashboard.css").read_text(encoding="utf-8")
        renderer = script[script.index("function renderPieChart"):script.index("function renderStructureCards")]
        self.assertIn("const sliceLabels=source.map", renderer)
        self.assertIn('class="pie-slice-label"', renderer)
        self.assertIn("percent.toFixed(1)", renderer)
        self.assertIn(".pie-slice-label", css)
        self.assertIn("dominant-baseline:middle", css)
        self.assertIn("donut:renderPieChart", script)
        self.assertIn('aria-label="占比圆环图"', renderer)

    def test_chart_labels_use_css_without_inline_fill(self):
        css = (ROOT / "templates" / "dashboard.css").read_text(encoding="utf-8")
        script = (ROOT / "templates" / "dashboard.js").read_text(encoding="utf-8")
        label = re.search(r"\.chart-data-label\s*\{([^}]*)\}", css, re.S)
        on_color = re.search(r"\.chart-data-label\.on-color\s*\{([^}]*)\}", css, re.S)
        total = re.search(r"\.chart-data-label\.total-label\s*\{([^}]*)\}", css, re.S)
        self.assertIsNotNone(label)
        self.assertIsNotNone(on_color)
        self.assertIsNotNone(total)
        self.assertIn("stroke:none", label.group(1))
        self.assertNotIn("paint-order", label.group(1))
        self.assertNotRegex(script, r'class="chart-data-label[^\n>]*"[^>]*\sfill=')

    def test_chart_labels_have_headroom_and_collision_avoidance(self):
        css = (ROOT / "templates" / "dashboard.css").read_text(encoding="utf-8")
        script = (ROOT / "templates" / "dashboard.js").read_text(encoding="utf-8")
        self.assertIn("const LABEL_SCALE_HEADROOM=1.18", script)
        self.assertIn("function avoidLabelY", script)
        self.assertIn("maxValue:chartMax(data.map(row=>row.count))", script)
        self.assertIn("maxValue:chartMax(data.map(row=>row.orders))", script)
        self.assertIn("lineLabelMaxOffset:24", script)
        self.assertIn("rhythmLabelClear(box,occupied,points,segments)", script)
        self.assertIn("color:var(--ink-2)", css)

    def test_stacked_trend_uses_requested_palette_in_series_order(self):
        script = (ROOT / "templates" / "dashboard.js").read_text(encoding="utf-8")
        palette = '["#FFF2CC","#E2F0D9","#C8E8E8","#A8D8EA","#A0C1E8","#DCC5ED","#F0C8C8","#F8D8B0"]'
        self.assertIn(f"const stackedTrendPalette={palette}", script)
        self.assertIn("seriesFill=index=>stackedTrendPalette[index%stackedTrendPalette.length]", script)
        self.assertNotRegex(script, r"seriesFill=.*增程")
        self.assertNotRegex(script, r"seriesFill=.*纯电")

    def test_stacked_trend_places_series_from_top_to_bottom(self):
        script = (ROOT / "templates" / "dashboard.js").read_text(encoding="utf-8")
        self.assertIn("const rates=series.map(item=>Math.max(0,Number(item.values[index]||0)))", script)
        self.assertIn("let y=bottom-stackHeight", script)
        self.assertIn("segmentY=y;y+=height", script)
        self.assertIn('y="${segmentY}"', script)

    def test_stacked_trend_uses_plain_segment_labels_and_no_line_markers(self):
        script = (ROOT / "templates" / "dashboard.js").read_text(encoding="utf-8")
        css = (ROOT / "templates" / "dashboard.css").read_text(encoding="utf-8")
        renderer = script[script.index("function renderStackedTrend"):script.index("function renderTable")]
        self.assertIn('class="chart-data-label stack-segment-label"', renderer)
        self.assertIn('(rate*100).toFixed(0)', renderer)
        self.assertNotIn('(rate*100).toFixed(1)', renderer)
        self.assertIn("const stackedBarWidth=step=>Math.min(42,step*.58)", script)
        self.assertIn("barW=stackedBarWidth(step)", renderer)
        self.assertNotIn("<circle", renderer)
        segment_label = re.search(r"\.chart-data-label\.stack-segment-label\s*\{([^}]*)\}", css, re.S)
        self.assertIsNotNone(segment_label)

    def test_overview_stacked_trends_default_to_latest_period(self):
        script = (ROOT / "templates" / "dashboard.js").read_text(encoding="utf-8")
        self.assertIn("function alignOverviewChartScrollbars()", script)
        self.assertIn('if(state.module!=="overview")return;', script)
        self.assertIn('document.querySelectorAll("#page .stacked-chart")', script)
        self.assertIn("chart.scrollLeft=Math.max(0,chart.scrollWidth-chart.clientWidth)", script)
        self.assertIn("requestAnimationFrame(align)", script)
        self.assertIn("alignOverviewChartScrollbars();", script)

    def test_svg_stacked_bars_use_square_corners(self):
        script = (ROOT / "templates" / "dashboard.js").read_text(encoding="utf-8")
        renderers = [
            ("function renderRhythmSvg", "function renderRhythmChart"),
            ("function renderStackedTrend", "function renderTable"),
            ("function renderLaunch", "function renderSmallOrderRhythm"),
            ("function renderSmallOrderRhythm", "function renderTrend"),
            ("function renderDailyCancel", "function renderHourlyChart"),
        ]
        for start, end in renderers:
            renderer = script[script.index(start):script.index(end)]
            self.assertNotRegex(renderer, r"<rect[^>]*\brx=", msg=f"rounded corner in {start}")




























    def test_history_tables_follow_the_top_grain_without_local_selector(self):
        script = (ROOT / "templates" / "dashboard.js").read_text(encoding="utf-8")
        self.assertIn("const current=options[state.grain]?state.grain", script)
        self.assertNotIn("data-history-select", script)
        self.assertNotIn("history-toolbar", script)




    def test_raw_search_has_live_count_empty_state_and_mobile_picker(self):
        script = (ROOT / "templates" / "dashboard.js").read_text(encoding="utf-8")
        self.assertIn('id="rawMatchCount" role="status" aria-live="polite"', script)
        self.assertIn('id="rawEmpty"', script)
        self.assertIn('id="clearRawSearch"', script)
        self.assertIn('id="rawFile" aria-label="选择底表文件"', script)
        self.assertIn("function rawFileDisplayName(file)", script)
        self.assertIn("file?.report_revision", script)
        self.assertIn('<span>${file?.report_revision?\'数据表\':\'Sheet\'}</span>', script)
        self.assertIn("按当前数据库报表导出全部数据表，不受筛选和排序影响", script)
        self.assertIn("$('#rawEmpty').hidden=filtered.length>1", script)
        self.assertIn("$('#rawEmpty').hidden=next.total>0", script)


    def test_navigation_discards_stale_pages_and_source_jump_preserves_back_path(self):
        script = (ROOT / "templates" / "dashboard.js").read_text(encoding="utf-8")
        self.assertIn('revision!==pageRevision||moduleId!==state.module', script)
        self.assertIn('revision!==rawRenderRevision||state.module!=="raw"', script)
        source_jump = script.split('async function jumpToSource(source)', 1)[1].split('function showToast', 1)[0]
        self.assertIn('await renderAll();syncUrl("push")', source_jump)

    @unittest.skipUnless(shutil.which("node"), "Node.js required")
    def test_ui_optimizations_for_trends_kpis_raw_and_heatmaps(self):
        script = (ROOT / "templates" / "dashboard.js").read_text(encoding="utf-8")
        css = (ROOT / "templates" / "dashboard.css").read_text(encoding="utf-8")
        self.assertIn("height:auto;\n  min-height:290px;", css)
        self.assertIn("--channel-name-width:148px;", css)
        self.assertIn(".fee-heat-row>.heat-head:first-child,\n.fee-heat-row>.heat-label {\n  position:sticky;\n  left:0;", css)
        self.assertIn(".export-button.secondary {", css)
        self.assertIn(".raw-table .data-table tbody tr:nth-child(even) td", css)
        self.assertNotIn('"Microsoft YaHei"', css)

        checks = r'''
const assert = require('node:assert/strict');
const fs = require('node:fs');
const source = fs.readFileSync('templates/dashboard.js', 'utf8');
const helpers = source.slice(source.indexOf('  const displayText ='), source.indexOf('  const colors ='));
const kpiCode = source.slice(source.indexOf('  function kpiIconPath('), source.indexOf('  function injectLaunchDateRows('));
const rawCode = source.slice(source.indexOf('  function rawCellIsData('), source.indexOf('  async function exportRaw('));
const api = new Function('outlineIcon',
  helpers + kpiCode + rawCode + ';return {renderKpis, renderRawTable};'
)((path, cls) => `<svg class="${cls}" data-path="${path}"></svg>`);

const noCompareHtml = api.renderKpis([{ label: '平均选配金额', value: 30000, unit: '元', note: '26-08' }]);
assert(noCompareHtml.includes('compact-kpi'));
assert(!noCompareHtml.includes('暂无可比数据'));
assert(noCompareHtml.includes('M4 7h16v10H4z'));

const kpiSample = [{ label: '大定', value: 428, unit: '单', note: '26WK34' }];
for (const moduleId of ['overview', 'cancellation', 'launch_rhythm']) {
  const html = api.renderKpis(kpiSample, moduleId);
  assert.equal((html.match(/<article class="kpi">/g)||[]).length, 1, moduleId);
}
for (const moduleId of ['channel_analysis', 'conversion', 'sku', 'small_order_mix', 'order_mix', 'lock_mix', 'option_fee']) {
  assert.equal(api.renderKpis(kpiSample, moduleId), '', moduleId);
}
assert.equal(api.renderKpis([], 'overview'), '');

const withCompareHtml = api.renderKpis([
  { label: '大定', value: 428, unit: '单', note: '26WK34', comparison: { status: 'available', direction: 'up', rate: 0.05, previous: 400 } },
  { label: '已交付', value: 400, unit: '单', note: '26WK34' }
]);
assert(!withCompareHtml.includes('compact-kpi'));
assert(withCompareHtml.includes('暂无可比数据'));

const rawSource = api.renderRawTable([['净大定<指标>'], ['当日净大定数量 & "合计"']]);
assert(rawSource.includes('净大定&lt;指标&gt;'));
assert(rawSource.includes('当日净大定数量 &amp; &quot;合计&quot;'));
assert(!rawSource.includes('留存大定'));
const rawHtml = api.renderRawTable([['车型', '数量', '占比'], ['问界 M9', 120, '50.0%']]);
assert(rawHtml.includes('<td data-raw-col="0" title="问界 M9">问界 M9</td>'));
assert(rawHtml.includes('<td data-raw-col="1" class="num" title="120">120</td>'));
assert(rawHtml.includes('<td data-raw-col="2" class="num" title="50.0%">50.0%</td>'));
'''
        result = subprocess.run([shutil.which("node"), "-e", checks], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stderr)

        self.assertIn('class="raw-search-group"', script)
        self.assertIn('class="export-button secondary" id="exportRawWorkbook"', script)
        self.assertIn('class="rhythm-day-hit trend-period-hit"', script)
        self.assertIn('${values}${hits}</g>${annotations.markup}', script)








if __name__ == "__main__":
    unittest.main()
