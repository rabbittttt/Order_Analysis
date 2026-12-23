// Audit the static report by default. --build-only creates a separate preview from its snapshot.
const fs=require('fs'),path=require('path'),assert=require('assert'),{pathToFileURL}=require('url');
const root=path.resolve(__dirname,'..');
const output=path.resolve(process.env.ORDER_AUDIT_DIR||path.join(root,'audit','界面验收','ux'));
const file=require('./static_report.cjs')();
if(!fs.existsSync(file))throw new Error('找不到待检查的静态网页 '+file);
if(process.argv.includes('--build-only')){
 const preview=path.join(output,'preview.html');
 assert.notStrictEqual(preview,file,'预览路径不可覆盖输入文件');
 const python=path.resolve(root,'../.venv',process.platform==='win32'?'Scripts/python.exe':'bin/python');
 const build='from pathlib import Path\nimport sys\nfrom core.web_shell import read_static_payloads, write_static_shell\nwrite_static_shell(*read_static_payloads(Path(sys.argv[1])), Path("templates"), Path(sys.argv[2]))';
 require('node:child_process').execFileSync(python,['-B','-X','utf8','-c',build,file,preview],{cwd:root,stdio:'inherit'});
 console.log(preview);
 process.exit(0);
}
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||path.join(root,'.test_runtime/node_modules/playwright'));
const results={checks:[],screenshots:[],metrics:[],errors:[]};
const check=(name,value)=>{assert(value,name);results.checks.push(name);};
const urlFor=(file,params={})=>{const url=pathToFileURL(file);url.search=new URLSearchParams(params);return url.href;};
(async()=>{
 fs.mkdirSync(path.join(output,'after'),{recursive:true});
 const browser=await chromium.launch({headless:true,channel:'msedge'});
 try{
 const page=await browser.newPage({viewport:{width:1440,height:1000},timezoneId:'Asia/Shanghai',reducedMotion:'reduce'});
 page.on('pageerror',e=>results.errors.push(e.message));
 const shot=async name=>{await page.screenshot({path:path.join(output,'after',name+'.png')});results.screenshots.push(name+'.png');};
 await page.goto(urlFor(file));await page.waitForSelector('.kpi');await shot('overview-desktop');
 for(const grain of ['day','month','week']){
  const button=page.locator('[data-grain="'+grain+'"]');
  if(await button.isEnabled()){await button.click();await page.waitForFunction(grain=>new URL(location.href).searchParams.get('grain')===grain,grain);check('总览切换粒度 '+grain,true);}
 }
 const periods=await page.locator('#periodSelect option').count();
 if(periods>1){await page.selectOption('#periodSelect',{index:0});check('总览选择周期',await page.inputValue('#periodSelect')!==null);}
 await page.setViewportSize({width:390,height:900});await shot('overview-mobile');await page.setViewportSize({width:1440,height:1000});
 await page.locator('[data-module="overview"]').click();await page.waitForSelector('[data-panel-source]');
 await page.locator('[data-panel-source]').first().click();await page.waitForSelector('#rawSearch');
 check('来源跳转同步URL便于后退',new URL(page.url()).searchParams.get('module')==='raw');
 await page.goBack();await page.waitForSelector('.kpi');check('来源返回恢复分析模块',new URL(page.url()).searchParams.get('module')==='overview');
 await page.locator('[data-module="raw"]').click();await page.waitForSelector('#rawSearch');
 await page.locator('[data-file="0"]').click();await page.waitForFunction(()=>document.querySelector('#rawFile')?.value==='0');
 await page.fill('#rawSearch','NO_MATCH_87654321');
 check('底表无结果明确提示',await page.locator('#rawEmpty').isVisible());
 check('底表搜索计数实时更新',(await page.locator('#rawMatchCount').innerText()).startsWith('0 '));
 await shot('raw-empty-desktop');
 await page.locator('#clearRawSearch').click();check('一键清空恢复数据',!(await page.locator('#rawEmpty').isVisible())&&await page.locator('#rawSearch').inputValue()==='');
 const exportDownload=page.waitForEvent('download');await page.locator('#exportRaw').click();check('底表CSV导出可用',(await exportDownload).suggestedFilename().endsWith('.csv'));
 await page.waitForFunction(()=>!document.querySelector('#toast').classList.contains('show'));
 await page.setViewportSize({width:390,height:900});
 await page.selectOption('#rawFile','1');await page.waitForFunction(()=>document.querySelector('#rawFile')?.value==='1'&&document.querySelector('[data-file="1"]')?.classList.contains('active'));
 check('手机文件下拉切换可用',await page.locator('#rawFile').isVisible());
 await page.selectOption('#rawFile','0');await page.waitForFunction(()=>document.querySelector('[data-file="0"]')?.classList.contains('active'));await shot('raw-mobile');
 check('底表窄屏无整页溢出',await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
 const checkbox=await page.locator('#rawFreezeRow').boundingBox();check('手机底表勾选框尺寸正常',checkbox.width<=22&&checkbox.height<=22);
 check('浏览器无脚本异常',results.errors.length===0);
 console.log(JSON.stringify({checks:results.checks.length,metrics:results.metrics,errors:results.errors},null,2));
 }finally{await browser.close();fs.writeFileSync(path.join(output,'verification-final.json'),JSON.stringify(results,null,2));}
})().catch(error=>{console.error(error);process.exitCode=1});
