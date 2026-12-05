import {chromium} from 'playwright';
import {createServer} from 'node:http';
import {readFile,mkdir} from 'node:fs/promises';
import {fileURLToPath} from 'node:url';
import path from 'node:path';
import assert from 'node:assert/strict';
const root=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'..');
const server=createServer(async(req,res)=>{
  try{
    const file=req.url==='/'?'index.html':decodeURIComponent(req.url.slice(1));
    if(file.includes('..')){res.writeHead(404);return res.end();}
    res.setHeader('Content-Type',file.endsWith('.js')?'application/javascript':file.endsWith('.css')?'text/css':file.endsWith('.svg')?'image/svg+xml':'text/html');
    if(file==='app.js')return res.end("import{createReviewGallery}from'./review_gallery_view.js';createReviewGallery();");
    res.end(await readFile(path.join(root,'ui',file)));
  }catch{res.writeHead(404);res.end();}
});
await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
const browser=await chromium.launch({channel:'msedge',headless:true});
const page=await browser.newPage({viewport:{width:1280,height:860}});
const errors=[];page.on('pageerror',error=>errors.push(error.message));
await page.addInitScript(()=>{
  const clips=Array.from({length:5},(_,i)=>({id:String(i),topic:'Source '+i,sourceId:'video'+i,duration:40+i,moment:{start:i*60,end:i*60+40},path:'C:\\clip'+i+'.mp4',canEditSubtitles:i>0}));
  clips.push({...clips[1],id:'early',moment:{start:15,end:55}}, {...clips[1],id:'late',moment:{start:150,end:190}});
  clips.reverse();
  let enabled=true;window.galleryCalls=[];
  window.__TAURI__={core:{convertFileSrc:path=>'asset://localhost/'+encodeURIComponent(path),invoke:async(name,args)=>{
    window.galleryCalls.push({name,args});
    if(name!=='review_gallery')throw new Error('Unexpected '+name);
    const data=()=>({clips:structuredClone(clips),learning:[{scope:'youtube:recorded',enabled,weights:{heatmap:.35,chat:.25,transcript:.30,audio:.10},progress:{eligible:clips.filter(c=>c.review).length}}],warnings:[]});
    if(args.operation==='toggle'){enabled=args.enabled;return data();}
    if(args.operation==='list')return data();
    if(args.operation==='open')return structuredClone(clips.find(c=>c.id===args.itemId));
    if(args.operation==='record'){
      const clip=clips.find(c=>c.id===args.itemId);clip.review={decision:args.decision,category:args.category,reason:args.reason,correctedRange:args.correctedRange};
      return {label:structuredClone(clip.review),learning:{status:'waiting_for_reviews'}};
    }
    throw new Error('Unexpected operation '+args.operation);
  }}};
});
try{
  await page.goto(`http://127.0.0.1:${server.address().port}`);
  await page.locator('#open-review-gallery').click();
  await page.waitForFunction(()=>document.querySelector('#gallery-title').textContent==='00:00:00.000');
  assert.equal(await page.locator('#gallery-items option').count(),7);
  assert.deepEqual(await page.locator('#gallery-items option').evaluateAll(options=>options.map(o=>o.value)),['0','early','1','late','2','3','4']);
  assert(await page.locator('#gallery-edit').isDisabled());
  assert.equal(await page.locator('#gallery-category option[value="selection"]').count(),1,
    'Selection rejection must be available as a distinct category');
  await page.locator('#gallery-reject').click();
  assert.match(await page.locator('#gallery-status').textContent(),/Escolhe o motivo/);
  assert.equal(await page.evaluate(()=>window.galleryCalls.filter(c=>c.args.operation==='record').length),0);
  await page.locator('#gallery-category').selectOption('context');
  await page.locator('#gallery-corrected-start').fill('00:00:00.000');
  await page.locator('#gallery-corrected-end').fill('00:00:45.000');
  await page.locator('#gallery-reason').fill('<img src=x onerror=window.injected=true>');
  await page.locator('#gallery-reject').click();
  await page.waitForFunction(()=>document.querySelector('#gallery-count').textContent.includes('1 rejeitados'));
  const record=await page.evaluate(()=>window.galleryCalls.find(c=>c.args.operation==='record'));
  assert.equal(record.args.category,'context');
  assert.equal(record.args.itemId,'0');
  assert.deepEqual(record.args.correctedRange,{start:0,end:45});
  assert(!await page.evaluate(()=>window.injected));
  await page.locator('#gallery-next').click();
  await page.waitForFunction(()=>document.querySelector('#gallery-title').textContent==='00:00:15.000');
  assert(await page.locator('#gallery-edit').isEnabled());
  await page.locator('#gallery-approve').click();
  await page.waitForFunction(()=>document.querySelector('#gallery-count').textContent.includes('1 aprovados'));
  await page.locator('#gallery-pending').check();
  await page.waitForFunction(()=>document.querySelector('#gallery-items').options.length===5);
  await page.waitForFunction(()=>!document.querySelector('#gallery-next').disabled);
  await page.locator('#gallery-source').selectOption('video3');
  await page.waitForFunction(()=>document.querySelector('#gallery-title').textContent==='00:03:00.000');
  await page.locator('.gallery-learning summary').click();
  await page.locator('#gallery-learning').uncheck();
  await page.waitForFunction(()=>document.querySelector('#gallery-learning-state').textContent.includes('pausada'));
  for(const viewport of [{width:1280,height:860},{width:900,height:600},{width:640,height:800}]){
    await page.setViewportSize(viewport);
    assert(await page.locator('#review-gallery').evaluate(element=>element.scrollWidth<=element.clientWidth+1),
      'Gallery filters and review fields must fit the dialog');
    if (viewport.width >= 900) {
      await page.locator('.gallery-evaluation').evaluate(element=>element.scrollTop=0);
      const video=await page.locator('#gallery-video').boundingBox();
      const list=await page.locator('#gallery-items').boundingBox();
      assert(Math.abs(video.y-list.y)<=1,'Video and clip list must start on the same row');
    }
  }
  await page.setViewportSize({width:900,height:600});
  assert(await page.locator('#gallery-reject').isVisible());
  await mkdir(path.join(root,'artifacts'),{recursive:true});
  await page.screenshot({path:path.join(root,'artifacts/review-gallery.png')});
  assert.deepEqual(errors,[]);
  console.log('Review gallery: playback selection, categories, persistence, filters, learning toggle and compact layout passed.');
}finally{await browser.close();await new Promise(resolve=>server.close(resolve));}
