import {goToPage,openExamples} from './ui_navigation.mjs';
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
    if(file==='app.js')return res.end("import{createClipProductionView}from'./clip_production_view.js';createClipProductionView(()=>({source:{},moments:[]}));");
    res.end(await readFile(path.join(root,'ui',file)));
  }catch{res.writeHead(404);res.end();}
});
await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
const browser=await chromium.launch({channel:'msedge',headless:true});
const page=await browser.newPage({viewport:{width:1280,height:860}});
const errors=[];page.on('pageerror',error=>errors.push(error.message));
await page.addInitScript(()=>{
  let doc={id:'a'.repeat(64),revision:0,title:'A clip with saved subtitles',language:'en',style:'word_highlight',canRender:true,
    selectedPath:'C:\\Clips\\clip.mp4',selectedSha256:'b'.repeat(64),
    segments:[{id:'0',start:0,end:3,text:'A subtitle tset.'},{id:'1',start:3,end:6,text:'Keep this line.'}],versions:[]};
  doc.originalSegments=structuredClone(doc.segments);
  window.editorCalls=[];window.cancelRender=null;
  window.__TAURI__={core:{convertFileSrc:()=>'',invoke:async(name,args)=>{
    window.editorCalls.push({name,args});
    if(name==='get_production')return {id:'fixture-job',busy:false,status:'complete',clips:[{status:'ready',moment:{start:0,end:6},captions:{status:'ready'}}]};
    if(name==='open_clip_subtitles')return structuredClone(doc);
    if(name==='save_clip_subtitles'){
      if(args.revision!==doc.revision)throw new Error('As legendas mudaram noutra janela.');
      doc.segments=doc.segments.map((cue,index)=>({...cue,text:args.segments[index].text}));doc.revision++;
      return structuredClone(doc);
    }
    if(name==='render_clip_subtitles')return new Promise((resolve,reject)=>{
      window.cancelRender=()=>reject(new Error('Geração cancelada; rascunho preservado.'));
      setTimeout(()=>{
        const version={id:'render'+doc.revision,revision:doc.revision,status:'ready',path:'C:\\Clips\\corrected.mp4'};
        doc.versions.unshift(version);resolve({version,document:structuredClone(doc)});
      },300);
    });
    if(name==='cancel_subtitle_render'){window.cancelRender?.();return;}
    if(name==='export_clip_subtitles')return {path:'C:\\Clips\\corrected.srt'};
    throw new Error('Unexpected editor command '+name);
  }}};
});
try{
  await page.goto(`http://127.0.0.1:${server.address().port}`);
  await goToPage(page,'production-results');
  await page.locator('#production-results').evaluate(element=>element.open=true);
  await page.locator('.edit-subtitles').click();
  await page.locator('#subtitle-editor').waitFor({state:'visible'});
  assert.equal(await page.locator('#subtitle-segments textarea').count(),2);
  await page.locator('#subtitle-segments textarea').first().fill('A subtitle test.');
  assert(await page.locator('#subtitle-save').isEnabled());
  await page.locator('#subtitle-save').click();
  await page.waitForFunction(()=>document.querySelector('#subtitle-draft-state').textContent.includes('Rascunho 1'));
  const saved=await page.evaluate(()=>window.editorCalls.find(call=>call.name==='save_clip_subtitles'));
  assert.deepEqual(saved.args.segments,[{id:'0',text:'A subtitle test.'},{id:'1',text:'Keep this line.'}]);
  await page.locator('#subtitle-render').click();
  await page.waitForFunction(()=>document.querySelector('#subtitle-status').textContent.includes('MP4 corrigido guardado'));
  assert(await page.locator('#subtitle-render').isDisabled());
  assert.match(await page.locator('#subtitle-preview-label').textContent(),/corrigida/);
  await page.locator('#subtitle-segments textarea').first().fill('<img src=x onerror=window.injected=true>');
  await page.locator('#subtitle-save').click();
  assert.equal(await page.locator('#subtitle-segments img').count(),0);
  assert.equal(await page.evaluate(()=>window.injected),undefined);
  await page.locator('#subtitle-export').click();
  await page.waitForFunction(()=>document.querySelector('#subtitle-status').textContent.includes('SRT exportadas'));
  await page.locator('#subtitle-restore').click();
  assert.equal(await page.locator('#subtitle-segments textarea').first().inputValue(),'A subtitle tset.');
  for(const viewport of [{width:1280,height:860},{width:900,height:600}]){
    await page.setViewportSize(viewport);
    const bounds=await page.locator('#subtitle-editor').boundingBox();
    assert(bounds.x>=0&&bounds.y>=0&&bounds.x+bounds.width<=viewport.width+1&&bounds.y+bounds.height<=viewport.height+1);
    assert(await page.locator('#subtitle-editor').evaluate(element=>element.scrollWidth<=element.clientWidth+1));
  }
  await mkdir(path.join(root,'artifacts'),{recursive:true});
  await page.screenshot({path:path.join(root,'artifacts/subtitle-editor-ui.png')});
  assert.deepEqual(errors,[]);
  console.log('Subtitle editor UI: text edits, saved drafts, corrected copy, SRT, safe text and compact layout passed.');
}finally{await browser.close();await new Promise(resolve=>server.close(resolve));}
