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

  const pages=JSON.parse(fs.readFileSync(path.join(output,'page-heading-pages.json'),'utf8'));
  const results=[];
  for(const viewport of [1280,390]) {
    await cdp('Emulation.setDeviceMetricsOverride',{width:viewport,height:900,deviceScaleFactor:1,mobile:false});
    for(const entry of pages) {
      await cdp('Network.deleteCookies',{name:'sessionid',url:'http://127.0.0.1:8765'});
      if(entry.auth) await cdp('Network.setCookie',{name:'sessionid',value:fs.readFileSync(path.join(output,'.preview-session'),'utf8').trim(),url:'http://127.0.0.1:8765',httpOnly:true,sameSite:'Lax'});
      await go(entry.path);
      try {await wait('!!document.querySelector(".app-page-title")');}catch(e){throw new Error(entry.name+' '+entry.path+': '+e.message);}
      const metrics=await evaluate(`([...document.querySelectorAll('.app-page-title')].filter(e=>getComputedStyle(e).display!=='none').map(e=>{const s=getComputedStyle(e);const h=e.closest('.app-page-header')||e;const r=document.createRange();r.selectNodeContents(e);return {text:e.textContent.trim(),size:s.fontSize,font:s.fontFamily,color:s.color,spacing:s.letterSpacing,transform:s.textTransform,line:getComputedStyle(h).borderBottomWidth,inside:r.getBoundingClientRect().right<=innerWidth+1}}))`);
      assert(metrics.length>=1,entry.name);
      for(const m of metrics) {
        assert.equal(m.size,'11.52px',entry.name+': '+JSON.stringify(m));
        assert.equal(m.transform,'uppercase',entry.name);
        assert.equal(m.line,'1px',entry.name);
        assert(m.inside,entry.name+': heading overflow');
      }
      results.push({name:entry.name,viewport,metrics});
      if(viewport===1280 && ['assets:list','assets:detail','inventory:session-list','accounts:user-list','settings:asset-types'].includes(entry.name)) await capture('heading-'+entry.name.replace(':','-')+'.png');
      if(entry.name==='inventory:session-sheet' || entry.name==='assets:archive-lt') {
        await cdp('Emulation.setEmulatedMedia',{media:'print'});
        assert.equal(await evaluate('getComputedStyle(document.querySelector(".app-page-heading--screen")).display'),'none');
        await cdp('Emulation.setEmulatedMedia',{media:''});
      }
    }
  }
  assert.deepEqual(errors,[]);
  fs.writeFileSync(path.join(output,'page-heading-browser-result.json'),JSON.stringify({pass:true,pages:pages.length,checks:results},null,2));
  console.log('PASS: '+pages.length+' page variants, 1280/390px heading typography, separators, and print-only document titles.');
})().catch(e=>{console.error(e);process.exitCode=1;}).finally(()=>{socket?.close();chrome.kill();});
