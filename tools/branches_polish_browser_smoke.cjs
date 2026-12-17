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
  await go('/filie/');await wait('!!document.querySelector(".branch-card")');
  assert.equal(await evaluate('[...document.querySelectorAll(".branches a")].some(e=>e.textContent.includes("←"))'),false);
  assert(await evaluate('[...document.querySelectorAll(".branch-tools a")].every(e=>e.classList.contains("ui-btn"))'));
  const toolbar=await evaluate('[...document.querySelectorAll(".branch-tools .ui-btn,.branch-tools input:not([type=hidden]),.branch-tools select")].map(e=>({top:Math.round(e.getBoundingClientRect().top),height:Math.round(e.getBoundingClientRect().height)}))');
  assert.equal(new Set(toolbar.map(e=>e.top)).size,1,JSON.stringify(toolbar));
  assert(toolbar.every(e=>e.height===36),JSON.stringify(toolbar));
  assert(await evaluate('!!document.querySelector(".branch-card--process .branch-pill--process")'));
  assert(await evaluate('[...document.querySelectorAll(".branch-card")].every(e=>e.querySelector(".branch-folder")&&e.querySelector(".branch-card-counts")&&e.querySelector("a").getAttribute("href").startsWith("/?branch="))'));
  await capture('branches-polished-desktop.png');
  await cdp('Emulation.setDeviceMetricsOverride',{width:390,height:900,deviceScaleFactor:1,mobile:false});
  assert(await evaluate('document.documentElement.scrollWidth<=innerWidth'));
  await capture('branches-polished-mobile.png');
  await cdp('Emulation.setDeviceMetricsOverride',{width:1280,height:900,deviceScaleFactor:1,mobile:false});
  await go('/filie/?layout=table&q=Filia');await wait('!!document.querySelector(".branch-table")');
  assert(await evaluate('[...document.querySelectorAll(".branch-table tbody a")].every(e=>e.classList.contains("ui-btn"))'));
  await capture('branches-polished-table.png');
  await evaluate('document.querySelector("[data-branch-create]").click();document.querySelector("dialog input[name=name]").value="Filia Alfa";document.querySelector("dialog form").requestSubmit()');
  await wait('!!document.querySelector("dialog[data-has-errors]")');
  assert(await evaluate('document.querySelector("dialog").open && !!document.querySelector(".branch-table")'));
  assert.equal(await evaluate('document.querySelector(".branch-tools input[name=q]").value'),'Filia');
  await evaluate('document.querySelector("dialog input[name=name]").value="Zlikwidowane w 2025 r.";document.querySelector("dialog form").requestSubmit()');
  await wait('location.pathname==="/filie/" && !!document.querySelector(".branch-table")');
  assert(await evaluate('location.search==="?layout=table"'));
  assert(await evaluate('document.querySelector(".branch-table").innerText.includes("Zlikwidowane w 2025 r.")'));
  await go('/filie/');await wait('!!document.querySelector(".branch-card")');
  assert(await evaluate('document.querySelector(".branch-grid").innerText.includes("Zlikwidowane w 2025 r.")'));
  await go('/lokalizacje/');await wait('!!document.querySelector("[data-branch-create]")');
  await evaluate('document.querySelector("[data-branch-create]").click();document.querySelector("dialog input[name=name]").value="Kontener z lokalizacji";document.querySelector("dialog form").requestSubmit()');
  await wait('location.pathname==="/lokalizacje/" && document.body.innerText.includes("Kontener z lokalizacji")');
  assert.deepEqual(errors,[]);
  fs.writeFileSync(path.join(output,'branches-polish-browser-result.json'),JSON.stringify({pass:true,toolbar,checks:['toolbar buttons','equal heights','one row desktop','process badge','folder cards','390px overflow','table buttons','duplicate retains branch page and filters','successful create retains table','new branch in tiles','create from locations retains locations']},null,2));
  console.log('PASS: branch toolbar/cards, 1280/390px, duplicate/success return to branches, table layout, location-origin return.');
})().catch(e=>{console.error(e);process.exitCode=1;}).finally(()=>{socket?.close();chrome.kill();});
