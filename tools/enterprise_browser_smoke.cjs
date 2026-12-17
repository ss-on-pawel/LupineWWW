/* Local synthetic preview only; Node 22+, Chrome, no npm dependencies. */
const {spawn} = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const output = path.resolve(__dirname, '../../enterprise-stage-1');
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
const chrome = spawn('C:/Program Files/Google/Chrome/Application/chrome.exe', [
  '--headless=new', '--disable-gpu', '--no-first-run', '--no-default-browser-check',
  '--remote-debugging-port=9333', '--remote-debugging-address=127.0.0.1',
  '--user-data-dir=' + path.join(output, 'browser-profile'), 'about:blank'
], {windowsHide:true, stdio:'ignore'});
let socket;
(async () => {
  let target;
  for(let n=0;n<60;n++) {
    try {target=await (await fetch('http://127.0.0.1:9333/json/new?about:blank',{method:'PUT'})).json();break;}catch{await delay(200);}
  }
  if(!target) throw new Error('Chrome debugging endpoint unavailable');
  socket=new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((resolve,reject)=>{socket.onopen=resolve;socket.onerror=reject;});
  let serial=0;const pending=new Map(), errors=[];
  socket.onmessage=e=>{const m=JSON.parse(e.data);if(m.id){const p=pending.get(m.id);pending.delete(m.id);if(m.error)p.reject(m.error);else p.resolve(m.result);}else if(m.method==='Runtime.exceptionThrown')errors.push(m.params.exceptionDetails.text);};
  const cdp=(method,params={})=>new Promise((resolve,reject)=>{const id=++serial;pending.set(id,{resolve,reject});socket.send(JSON.stringify({id,method,params}));});
  const evaluate=async expression=>{const r=await cdp('Runtime.evaluate',{expression,returnByValue:true,awaitPromise:true});if(r.exceptionDetails)throw new Error(JSON.stringify(r.exceptionDetails));return r.result.value;};
  await cdp('Page.enable');await cdp('Runtime.enable');await cdp('Network.enable');
  await cdp('Network.setCacheDisabled',{cacheDisabled:true});
  await cdp('Network.setCookie',{name:'sessionid',value:fs.readFileSync(path.join(output,'.preview-session'),'utf8').trim(),url:'http://127.0.0.1:8765',httpOnly:true,sameSite:'Lax'});
  const wait=async expression=>{for(let n=0;n<100;n++){if(await evaluate(expression))return;await delay(100);}throw new Error('Timeout: '+expression);};
  const go=async pathname=>{await cdp('Page.navigate',{url:'http://127.0.0.1:8765'+pathname});await wait('document.readyState === "complete"');};
  const capture=async name=>{const r=await cdp('Page.captureScreenshot',{format:'png',captureBeyondViewport:true});fs.writeFileSync(path.join(output,name),Buffer.from(r.data,'base64'));};
  await cdp('Emulation.setDeviceMetricsOverride',{width:1280,height:900,deviceScaleFactor:1,mobile:false});
  await go('/assets/catalog/');await wait('!!document.querySelector("button.app-view-tile")');
  for(let n=0;n<3 && !(await evaluate('!!document.querySelector(".app-view-tile--enterprise")'));n++) {
    const previous=await evaluate('document.querySelector("button.app-view-tile").textContent');
    await evaluate('document.querySelector("button.app-view-tile").click()');
    await wait(`document.querySelector("button.app-view-tile")?.textContent!==${JSON.stringify(previous)}`);
  }
  await go('/lokalizacje/');await wait('!!document.querySelector(".locations-workbar")');
  assert.equal(await evaluate('[...document.querySelectorAll(".app-nav a")].some(a=>a.textContent.trim()==="Filie")'),false);
  assert.equal(await evaluate('document.querySelector(".locations-header").innerText.trim()'),'LOKALIZACJE');
  const toolbar=await evaluate('([...document.querySelectorAll(".locations-workbar .ui-btn, .locations-search input")].map(e=>({top:Math.round(e.getBoundingClientRect().top),height:Math.round(e.getBoundingClientRect().height)})))');
  assert.equal(new Set(toolbar.map(e=>e.top)).size,1,JSON.stringify(toolbar));
  assert(toolbar.every(e=>e.height===36),JSON.stringify(toolbar));
  assert(await evaluate('document.querySelector("#location-labels-print").form.id==="location-labels-form"'));
  await evaluate('document.querySelector(".location-label-select").click()');
  assert.equal(await evaluate('document.querySelector("#location-labels-print").disabled'),false);
  await capture('locations-desktop.png');
  await evaluate('document.querySelector("[data-branch-create]").click()');
  assert.equal(await evaluate('document.querySelector("#branch-create-dialog").open'),true);
  assert.equal(await evaluate('document.activeElement.name'),'name');
  assert.equal(await evaluate('document.querySelectorAll("#branch-create-dialog input:not([type=hidden])").length'),1);
  await capture('branch-create-desktop.png');
  await evaluate('document.querySelector("[data-branch-cancel]").click()');
  assert.equal(await evaluate('document.querySelector("#branch-create-dialog").open'),false);
  await cdp('Emulation.setDeviceMetricsOverride',{width:320,height:900,deviceScaleFactor:1,mobile:true});
  assert(await evaluate('document.documentElement.scrollWidth<=innerWidth'));
  await capture('locations-mobile.png');
  await evaluate('document.querySelector("[data-branch-create]").click()');
  const dialogGeometry=await evaluate('({left:document.querySelector("dialog").getBoundingClientRect().left,right:document.querySelector("dialog").getBoundingClientRect().right,width:innerWidth})');
  assert(dialogGeometry.left>=0 && dialogGeometry.right<=dialogGeometry.width,JSON.stringify(dialogGeometry));
  await capture('branch-create-mobile.png');
  await evaluate('document.querySelector("[data-branch-cancel]").click()');
  await cdp('Emulation.setDeviceMetricsOverride',{width:1280,height:900,deviceScaleFactor:1,mobile:false});
  await go('/filie/');await wait('document.querySelectorAll(".branch-card").length===3');
  assert(await evaluate('document.body.textContent.includes("Inwentaryzacja w toku")'));
  assert.equal(await evaluate('document.querySelectorAll(".app-view-tile").length'),1);
  assert.equal(await evaluate('document.querySelectorAll(".app-mode-badge").length'),0);
  const header=await evaluate('({navRows:new Set([...document.querySelectorAll(".app-nav a")].map(e=>Math.round(e.getBoundingClientRect().top))).size,height:document.querySelector(".app-header-inner").getBoundingClientRect().height})');
  assert.equal(header.navRows,1,JSON.stringify(header));
  assert(header.height<=90,JSON.stringify(header));
  await capture('branches-desktop.png');
  const filtered=await evaluate('document.querySelector(".branch-card a").getAttribute("href")');
  assert(filtered.startsWith('/?branch='),filtered);
  await go(filtered);await wait('document.querySelector("#asset-results-summary")?.textContent.includes("z 3 rekordów")');
  assert(await evaluate('!!document.querySelector(".asset-branch-filter")'));
  assert.equal(await evaluate('document.querySelector("#catalog-shell")'),null);
  await capture('branch-filtered-inventory.png');
  await evaluate('document.querySelector("#asset-layout-search").value="Projektor";document.querySelector("#asset-layout-search").dispatchEvent(new Event("input"))');
  await wait('document.querySelector("#asset-results-summary")?.textContent.includes("z 1 rekordów")');
  const normalDetail=await evaluate('document.querySelector("#asset-table-body a").getAttribute("href")');
  assert(normalDetail.includes('branch='),normalDetail);
  await go(normalDetail);await wait('document.body.innerText.includes("Wróć do ewidencji filii")');
  const normalBack=await evaluate('[...document.querySelectorAll("a")].find(a=>a.textContent.includes("Wróć do ewidencji filii")).getAttribute("href")');
  assert.equal(normalBack,filtered);
  await go(normalBack);await wait('document.querySelector("#asset-results-summary")?.textContent.includes("z 3 rekordów")');
  const allAssets=await evaluate('document.querySelector(".asset-branch-filter a").getAttribute("href")');
  await go(allAssets);await wait('document.querySelector("#asset-results-summary")?.textContent.includes("z 4 rekordów")');
  assert.equal(await evaluate('!!document.querySelector(".asset-branch-filter")'),false);
  const catalog='/filie/'+new URL(filtered,'http://localhost').searchParams.get('branch')+'/kartoteka/';
  await go(catalog);await wait('document.querySelector("#catalog-summary").textContent.includes("3 pozycji")');
  assert.equal(await evaluate('document.querySelectorAll(".catalog-row").length'),3);
  await evaluate('document.querySelector("#catalog-search").value="Projektor"; document.querySelector("#catalog-search").dispatchEvent(new Event("input"))');
  await wait('document.querySelector("#catalog-summary").textContent.includes("1 pozycji")');
  assert(await evaluate('location.search.includes("search=Projektor")'));
  const detail=await evaluate('document.querySelector(".catalog-row a").getAttribute("href")');
  await go(detail);await wait('document.body.innerText.includes("Wróć do ewidencji filii")');
  const back=await evaluate('[...document.querySelectorAll("a")].find(a=>a.textContent.includes("Wróć do ewidencji filii")).getAttribute("href")');
  assert(back.includes('search=Projektor'));
  await go(back);await wait('document.querySelector("#catalog-summary").textContent.includes("1 pozycji")');
  await evaluate('document.querySelector("#catalog-clear").click()');
  await wait('document.querySelector("#catalog-summary").textContent.includes("3 pozycji")');
  assert(await evaluate('location.pathname.startsWith("/filie/")'));
  await capture('branch-catalog-desktop.png');
  await go('/filie/?layout=table');await wait('!!document.querySelector(".branch-table")');
  assert.equal(await evaluate('document.querySelectorAll(".branch-table tbody tr").length'),3);
  await go('/assets/catalog/');await wait('!!document.querySelector("button.app-view-tile")');
  const colors=[];
  for(const mode of ['lite','standard','enterprise']) {
    await evaluate('document.querySelector("button.app-view-tile").click()');
    await wait(`!!document.querySelector(".app-view-tile--${mode}")`);
    colors.push(await evaluate('getComputedStyle(document.querySelector(".app-view-tile")).backgroundColor'));
    assert.equal(await evaluate('[...document.querySelectorAll(".app-nav a")].some(a=>a.getAttribute("href")==="/filie/")'),false);
    await go('/lokalizacje/');await wait('!!document.querySelector(".locations-workbar")');
    assert.equal(await evaluate('!!document.querySelector("[data-branch-create]")'),mode==='enterprise');
    await go('/assets/catalog/');await wait('!!document.querySelector("button.app-view-tile")');
  }
  assert.equal(new Set(colors).size,3);
  await cdp('Emulation.setDeviceMetricsOverride',{width:320,height:900,deviceScaleFactor:1,mobile:false});
  await go('/filie/');await wait('document.querySelectorAll(".branch-card").length===3');
  const geometry=await evaluate('({width:innerWidth,scroll:document.documentElement.scrollWidth,focusable:document.querySelectorAll("a,button,input,select").length,overflow:[...document.querySelectorAll("body *")].filter(e=>e.getBoundingClientRect().right>innerWidth+1).slice(0,10).map(e=>({tag:e.tagName,cls:e.className,right:e.getBoundingClientRect().right}))})');
  await capture('branches-mobile.png');
  assert(geometry.scroll<=geometry.width+1,JSON.stringify(geometry));
  await go('/lokalizacje/');await wait('!!document.querySelector("[data-branch-create]")');
  assert(await evaluate('document.querySelectorAll(".locations-branch").length===3'));
  await evaluate('document.querySelector("[data-branch-create]").click();document.querySelector("#branch-create-dialog input[name=name]").value="Filia Alfa";document.querySelector("#branch-create-dialog form").requestSubmit()');
  await wait('!!document.querySelector("dialog[data-has-errors]")');
  assert(await evaluate('document.querySelector("dialog").open'));
  assert.equal(await evaluate('document.querySelector("#branch-create-dialog input[name=name]").value'),'Filia Alfa');
  assert(await evaluate('document.querySelector("dialog .errorlist").textContent.includes("już istnieje")'));
  assert.deepEqual(errors,[]);
  fs.writeFileSync(path.join(output,'browser-smoke-result.json'),JSON.stringify({pass:true,checks:['tiles','real process badge','branch catalog scope','search','URL state','asset return','clear scope','table','single view tile','1280px single row','three state cycle','three colors','320px overflow','no JS exceptions'],geometry,header,colors},null,2));
  console.log('PASS: Chrome synthetic preview: tiles, process status, catalog scope, search/URL, asset return, clear scope, table, 320px layout, no JS exceptions.');
})().catch(e=>{console.error(e);process.exitCode=1;}).finally(()=>{socket?.close();chrome.kill();});
