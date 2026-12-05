// Real hidden WebView2, scoped video playback and persisted human decisions.
import {chromium} from 'playwright';
import {spawn,execFileSync} from 'node:child_process';
import {createServer} from 'node:net';
import {mkdir,readFile,writeFile} from 'node:fs/promises';
import {fileURLToPath} from 'node:url';
import path from 'node:path';
import assert from 'node:assert/strict';
const root=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'..');
const stamp=Date.now(),folder=path.join(root,'artifacts',`review-gallery-${stamp}`);
await mkdir(folder,{recursive:true});
const day=new Date();day.setMinutes(day.getMinutes()-day.getTimezoneOffset());const date=day.toISOString().slice(0,10);
const fixture=JSON.parse(execFileSync(path.join(root,'.venv-youtube/Scripts/python.exe'),['-X','utf8','-c',String.raw`
import sys,json
from pathlib import Path
sys.path.insert(0,str(Path.cwd()/'tests'))
from test_pipeline import synthetic
from pipeline.native_chat_recording import file_sha256
from pipeline.review_feedback import interval_key
root=Path.cwd()/'artifacts'/'media-native';date,identity=sys.argv[1:3]
output=root/date/'clips'/identity/'clip.mp4';output.parent.mkdir(parents=True)
synthetic(output)
source={'id':identity,'kind':'local','url':output.as_uri(),'title':'Native review fixture','start':0,'end':12,'duration':12}
moment={'start':0,'end':12,'peak':6}
clip={'index':0,'path':str(output),'status':'ready','sha256':file_sha256(output),'duration':12,'moment':moment}
manifest=root/date/'jobs'/identity/'job.json';manifest.parent.mkdir(parents=True)
manifest.write_text(json.dumps({'id':identity,'source':source,'clips':[clip],'clipProfile':{}}),encoding='utf8')
print(json.dumps({'id':interval_key(source,moment),'sourceId':identity,'path':str(output)}))
`,date,'native-'+stamp],{cwd:root,windowsHide:true,timeout:60000,encoding:'utf8'}));
const executable=process.env.CHATSCOPE_EXE||path.join(root,'dist/ChatScope-Review.exe');
const reserve=createServer();await new Promise(resolve=>reserve.listen(0,'127.0.0.1',resolve));
const port=reserve.address().port;await new Promise(resolve=>reserve.close(resolve));
const app=spawn(executable,['--isolated-test'],{cwd:root,windowsHide:true,stdio:'pipe',env:{...process.env,
  WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS:`--remote-debugging-port=${port} --remote-debugging-address=127.0.0.1`,
  WEBVIEW2_USER_DATA_FOLDER:path.join(folder,'webview')}});
let browser,logs='';app.stderr.on('data',data=>logs+=data);
const delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
try{
  for(let i=0;i<100;i++){try{if((await fetch(`http://127.0.0.1:${port}/json/version`)).ok)break;}catch{}await delay(200);}
  browser=await chromium.connectOverCDP(`http://127.0.0.1:${port}`);
  let page;
  for(let i=0;!page&&i<100;i++){page=browser.contexts().flatMap(c=>c.pages()).find(p=>p.url().includes('tauri.localhost'));if(!page)await delay(100);}
  assert(page,logs);await page.waitForFunction(()=>window.__TAURI__?.core&&document.querySelector('#open-review-gallery'));
  assert.equal(await page.evaluate(()=>window.__TAURI__.window.getCurrentWindow().isVisible()),false);
  const invoke=(operation,args={})=>page.evaluate(({operation,args,date})=>window.__TAURI__.core.invoke('review_gallery',{operation,date,...args}),{operation,args,date});
  const items=await invoke('list');assert(items.clips.some(c=>c.id===fixture.id));
  await page.locator('#open-review-gallery').click();
  await page.waitForFunction(id=>[...document.querySelector('#gallery-items').options].some(o=>o.value===id),fixture.id);
  await page.waitForFunction(()=>!document.querySelector('#gallery-items').disabled);
  await page.locator('#gallery-items').selectOption(fixture.id);
  await page.waitForFunction(expected=>document.querySelector('#gallery-path').textContent===expected&&!document.querySelector('#gallery-approve').disabled,fixture.path);
  await page.waitForFunction(()=>document.querySelector('#gallery-video').readyState>=2);
  await page.locator('#gallery-video').evaluate(async el=>{el.muted=true;await el.play();});
  await page.waitForFunction(()=>document.querySelector('#gallery-video').currentTime>.1);
  assert(await page.locator('#gallery-edit').isDisabled());
  await page.locator('#gallery-edit').hover();
  await page.locator('#ui-tooltip').waitFor({state:'visible'});
  assert.match(await page.locator('#ui-tooltip').textContent(),/legendas/);
  assert(await page.locator('#ui-tooltip').evaluate(element=>{
    const bounds=element.getBoundingClientRect();return bounds.left>=0&&bounds.top>=0&&bounds.right<=innerWidth&&bounds.bottom<=innerHeight;
  }),'Native modal tooltip must fit the window');
  await page.keyboard.press('Escape');
  assert(await page.locator('#review-gallery').evaluate(element=>element.open));
  await page.locator('#gallery-approve').click();
  await page.waitForFunction(()=>document.querySelector('#gallery-status').textContent.includes('Avaliação guardada'));
  let saved=(await invoke('list')).clips.find(c=>c.id===fixture.id);assert.equal(saved.review.decision,'approved');
  await page.locator('#gallery-category').selectOption('captions');
  await page.locator('#gallery-reason').fill('Review test: transcription typo, not a bad moment.');
  await page.locator('#gallery-reject').click();
  await page.waitForFunction(()=>!document.querySelector('#gallery-approve').disabled);
  saved=await invoke('open',{itemId:fixture.id});assert.equal(saved.review.category,'captions');assert.equal(saved.review.decision,'rejected');
  await page.locator('#gallery-close').click();
  await page.locator('#open-review-gallery').click();
  assert.equal((await invoke('open',{itemId:fixture.id})).review.reason,'Review test: transcription typo, not a bad moment.');
  await page.screenshot({path:path.join(folder,'native-gallery.png')});
  await writeFile(path.join(folder,'result.json'),JSON.stringify({status:'passed',fixture,date,playback:true,persistedDecision:saved.review,learning:(await invoke('list')).learning},null,2));
  console.log('Native review gallery: real scoped MP4 playback, trusted record, changed category and reopen persistence passed. '+folder);
}finally{if(browser)await browser.close();app.kill();}
