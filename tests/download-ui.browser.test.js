'use strict';
// Download page states with a mocked server: honest convert stage, expired-job recovery, ready state.
const fs=require('node:fs'),assert=require('node:assert/strict'),{chromium}=require('playwright-core');
const html=fs.readFileSync('index.html','utf8');
const oldHtml=require('node:child_process').execFileSync('git',['show','ce7eb71:index.html'],{encoding:'utf8'});
(async()=>{const browser=await chromium.launch({executablePath:'/usr/bin/google-chrome',args:['--no-sandbox']});try{
async function scenario(statuses, markup=html, events={prepare:0}){
 const page=await browser.newPage({viewport:{width:390,height:844}});
 await page.route('**/*',r=>{const u=r.request().url();
  if(u.startsWith('https://vg.test/'))return r.fulfill({contentType:'text/html',body:markup});
  if(u.endsWith('/api/prepare')){events.prepare++;return r.fulfill({contentType:'application/json',body:JSON.stringify({id:'abcdef123456'})});}
  if(u.includes('/api/status/')){const s=statuses.shift()||statuses[statuses.length-1]||{};return r.fulfill({status:s._404?404:200,contentType:'application/json',body:JSON.stringify(s)});}
  if(u.includes('/api/file/'))return r.fulfill({contentType:'video/mp4',headers:{'Content-Disposition':'attachment; filename=Example.mp4'},body:Buffer.from('synthetic')});
  return r.abort();});
 await page.goto('https://vg.test/');
 await page.locator('#url').fill('https://www.example.com/watch/abc');
 await page.locator('#go').click();
 return page;
}
// A: download -> convert -> ready: the status line tells the truth at each stage
{
 const page=await scenario([{state:'working',stage:'download',pct:41},{state:'working',stage:'download',pct:70},{state:'working',stage:'convert',pct:96.4},{state:'done',stage:'ready',files:[{name:'Example clip.mp4',size:2048000}]}]);
 await page.waitForFunction(()=>/Fetching your file\.\.\. 41%/.test(document.getElementById('st').textContent),null,{timeout:6000});
 await page.waitForFunction(()=>/Getting it ready for your phone\.\.\. 96%/.test(document.getElementById('st').textContent),null,{timeout:6000});
 assert(!/Fetching your file\.\.\. 96%/.test(await page.locator('#st').innerText()),'conversion is never labelled as fetching');
 assert.equal(await page.locator('#pctBig').innerText(),'96%','big percent figure tracks the stage');
 if(process.env.PREVIEW)await page.screenshot({path:'/downloads/vg-after-convert-390.png'});
 await page.waitForFunction(()=>/Your file is ready/i.test(document.getElementById('st').textContent),null,{timeout:6000});
 assert(await page.locator('#res a.dl').first().isVisible(),'ready file link shown');
 if(process.env.PREVIEW)await page.screenshot({path:'/downloads/vg-after-ready-390.png'});
 await page.close();
}
// B: the server forgets the job (restart) -> clear failure with Try again, no endless 99%
{
 const page=await scenario([{state:'working',stage:'convert',pct:96.4},{_404:1,error:'Expired'}]);
 await page.waitForFunction(()=>/Getting it ready for your phone/.test(document.getElementById('st').textContent),null,{timeout:6000});
 await page.waitForFunction(()=>/job is no longer available/.test(document.getElementById('st').textContent),null,{timeout:8000});
 assert(await page.locator('#res button.sv',{hasText:'Try again'}).isVisible(),'Try again offered');
 await page.close();
}
// New app against a legacy backend: unknown work is indeterminate; old ready still downloads.
{
 const page=await scenario([{state:'working',pct:99},{state:'done',files:[{name:'Example.mp4',size:2048}]}]);
 await page.getByText('Preparing your file...', {exact:true}).waitFor();
 assert.equal(await page.locator('#pctBig').textContent(),'');
 await page.locator('#res a.dl').first().waitFor();await page.close();
}
// Old app against the new backend's fallback response: it shows failure rather than a false Ready.
{
 const page=await scenario([{state:'working',stage:'convert',pct:72},{state:'failed',error:'Could not prepare this file for iPhone. Update the app to save the original format.'}],oldHtml);
 await page.getByText(/Update the app to save the original format/).waitFor();assert(await page.getByRole('button',{name:'Try again'}).isVisible());await page.close();
}
// New app: the original is available explicitly, without a Photos guarantee.
{
 const page=await scenario([{state:'done',stage:'ready',note:'original-format',files:[{name:'Example.webm',size:2048}]}]);
 await page.getByText(/may not play on an iPhone/).waitFor();assert(await page.locator('#res a.dl').first().isVisible());
 assert.equal(await page.getByText('Save to Photos / Share').count(),0);
 if(process.env.PREVIEW)await page.locator('#prog').screenshot({path:'/downloads/vg-original-format-390.png'});
 await page.close();
}
{
 const page=await scenario([{state:'done',stage:'ready',files:[]}]);
 await page.getByText(/No file was returned/).waitFor();assert(await page.getByRole('button',{name:'Try again'}).isVisible());await page.close();
}
{
 const events={prepare:0};const page=await scenario([{state:'working',stage:'download',pct:12},{state:'done',stage:'ready',files:[{name:'Example.mp4',size:2048}]}],html,events);
 await page.getByRole('button',{name:'Check status'}).waitFor();
 assert(await page.locator('#go').isDisabled());
 await page.reload();
 await page.getByRole('button',{name:'Check status'}).click();
 await page.locator('#res a.dl').first().waitFor();assert.equal(events.prepare,1,'recovery follows the same ID without dispatching again');await page.close();
}
console.log('VG download UI: download/convert/ready stages label honestly, expired jobs fail with Try again.');
}finally{await browser.close()}})().catch(e=>{console.error(e);process.exit(1)});
