// Visit every module with an available subject, in desktop and mobile viewports.
// This is a visual/rendering smoke audit, not exhaustive data validation.
const fs=require('fs'),path=require('path'),assert=require('assert'),{pathToFileURL}=require('url');
const root=path.resolve(__dirname,'..');
const out=path.resolve(process.env.ORDER_AUDIT_DIR||path.join(root,'audit','界面验收','modules'));
const current=require('./static_report.cjs')();
const files=[['after',current]];
if(process.env.ORDER_TEST_BASELINE)files.unshift(['before',path.resolve(process.env.ORDER_TEST_BASELINE)]);
for(const [version,file] of files){
 if(!fs.existsSync(file))throw new Error('找不到待检查的静态网页 '+file);
 fs.mkdirSync(path.join(out,version),{recursive:true});
}
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||path.join(root,'.test_runtime/node_modules/playwright'));
(async()=>{
 const browser=await chromium.launch({headless:true,channel:'msedge'}),report=[];
 try{
  const page=await browser.newPage({viewport:{width:1440,height:1000},reducedMotion:'reduce'});
  const errors=[];page.on('pageerror',error=>errors.push(error.message));
  await page.goto(pathToFileURL(current).href);await page.waitForSelector('.kpi');
  const modules=await page.evaluate(()=>window.DASHBOARD_DATA.config.module_order.map(id=>{
   const data=window.DASHBOARD_DATA,subject=data.subjects.find(s=>s.type==='generation'&&s.modules.includes(id))||data.subjects.find(s=>s.modules.includes(id));
   return {id,label:data.config.module_labels[id],subject:subject?.id};
  }));
  for(const module of modules){
   if(['overview','raw'].includes(module.id))continue;
   if(!module.subject){report.push({...module,skipped:'当前样例无可用主体'});continue;}
   for(const [version,file] of files){
    const url=pathToFileURL(file);url.search=new URLSearchParams({module:module.id,subject:module.subject});
    await page.goto(url.href);
    await page.waitForSelector('#page .panel, #page .kpi, #page .empty-page');
    assert.equal(await page.locator('#page [role="alert"]').count(),0,module.label+' 加载失败');
    for(const width of [1440,390]){
     await page.setViewportSize({width,height:width===1440?1000:900});
     const dimensions=await page.evaluate(()=>({width:innerWidth,documentWidth:document.documentElement.scrollWidth,content:document.querySelector('#page').innerText.slice(0,100)}));
     await page.screenshot({path:path.join(out,version,module.id+'-'+(width===1440?'desktop':'mobile')+'.png')});
     report.push({...module,version,...dimensions});
    }
   }
   console.log('AUDITED',module.label);
  }
  report.push({errors});
  fs.writeFileSync(path.join(out,'module-audit.json'),JSON.stringify(report,null,2));
  assert.equal(errors.length,0);
  const overflow=report.filter(r=>r.version==='after'&&r.documentWidth>r.width+1);
  console.log(JSON.stringify({modules:modules.length,overflow},null,2));assert.equal(overflow.length,0);
 }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1});
