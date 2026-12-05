// Hidden WebView2 -> Tauri -> saved draft -> forced alignment -> corrected MP4.
import {chromium} from 'playwright';
import {spawn,execFileSync} from 'node:child_process';
import {createServer} from 'node:net';
import {mkdir,readFile,writeFile,stat} from 'node:fs/promises';
import {createHash} from 'node:crypto';
import {fileURLToPath} from 'node:url';
import path from 'node:path';
import assert from 'node:assert/strict';
const root=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'..');
const stamp=Date.now();const folder=path.join(root,'artifacts',`subtitle-editor-${stamp}`);
await mkdir(folder,{recursive:true});
const speechCommand=String.raw`
$settings=[Console]::In.ReadToEnd() | ConvertFrom-Json
Add-Type -AssemblyName System.Speech
$voice=New-Object System.Speech.Synthesis.SpeechSynthesizer
$english=$voice.GetInstalledVoices() | Where-Object { $_.VoiceInfo.Culture.Name -like 'en-*' } | Select-Object -First 1
if($english){$voice.SelectVoice($english.VoiceInfo.Name)}
$voice.SetOutputToWaveFile([string]$settings.first)
$voice.Speak('This is a subtitle test.')
$voice.SetOutputToNull()
$voice.SetOutputToWaveFile([string]$settings.second)
$voice.Speak('Keep this sentence.')
$voice.Dispose()
`;
const first=path.join(folder,'first.wav'),second=path.join(folder,'second.wav'),speech=path.join(folder,'speech.wav');
execFileSync('powershell.exe',['-NoProfile','-NonInteractive','-Command',speechCommand],{input:JSON.stringify({first,second}),windowsHide:true,timeout:30000});
const python=path.join(root,'.venv-youtube/Scripts/python.exe');
const fixture=JSON.parse(execFileSync(python,['-X','utf8','-c',String.raw`
import sys,json
from pathlib import Path
sys.path.insert(0,str(Path.cwd()/'tests'))
from test_subtitle_editing import make_caption_project
from pipeline.media_tools import run_media_command,resolve_ffmpeg_executable
folder=Path(sys.argv[1]);first,second,speech=map(Path,sys.argv[2:5])
run_media_command([resolve_ffmpeg_executable(),'-v','error','-nostdin','-n','-i',str(first),'-i',str(second),'-filter_complex','[0:a]apad,atrim=0:4[a];[1:a]apad,atrim=0:2[b];[a][b]concat=n=2:v=0:a=1[out]','-map','[out]','-ar','16000','-ac','1',str(speech)])
production,selected,clip,manifest=make_caption_project(folder,speech,sys.argv[5])
print(json.dumps({'selected':str(selected),'originalSha256':clip['sha256'],'manifest':str(manifest)}))
`,folder,first,second,speech,(stamp%0xffffff).toString(16).padStart(6,'0')],{cwd:root,windowsHide:true,timeout:90000,encoding:'utf8'}));
const executable=process.env.CHATSCOPE_EXE||path.join(root,'dist/ChatScope.exe');
const delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
let app,browser,page,logs='';
async function launch(){
  const reserve=createServer();await new Promise(resolve=>reserve.listen(0,'127.0.0.1',resolve));
  const port=reserve.address().port;await new Promise(resolve=>reserve.close(resolve));
  app=spawn(executable,['--isolated-test'],{cwd:root,windowsHide:true,stdio:'pipe',env:{...process.env,
    WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS:`--remote-debugging-port=${port} --remote-debugging-address=127.0.0.1`,
    WEBVIEW2_USER_DATA_FOLDER:path.join(folder,'webview-'+port)}});
  app.stderr.on('data',data=>logs+=data);
  for(let i=0;i<100;i++){try{if((await fetch(`http://127.0.0.1:${port}/json/version`)).ok)break;}catch{}await delay(200);}
  browser=await chromium.connectOverCDP(`http://127.0.0.1:${port}`);
  page=browser.contexts().flatMap(c=>c.pages()).find(p=>p.url().includes('tauri.localhost'));
  for(let i=0;!page&&i<70;i++){await delay(100);page=browser.contexts().flatMap(c=>c.pages()).find(p=>p.url().includes('tauri.localhost'));}
  assert(page,logs);await page.waitForFunction(()=>window.__TAURI__?.core&&document.querySelector('#open-subtitle-clip'));
  assert.equal(await page.evaluate(()=>window.__TAURI__.window.getCurrentWindow().isVisible()),false);
}
async function open(){
  await page.evaluate(async selected=>{const{getSubtitleEditor}=await import('./subtitle_editor_view.js');await getSubtitleEditor().open({path:selected});},fixture.selected);
  await page.locator('#subtitle-editor').waitFor({state:'visible'});
}
const invoke=(name,args)=>page.evaluate(({name,args})=>window.__TAURI__.core.invoke(name,args),{name,args});
try{
  await launch();await open();
  await page.waitForFunction(()=>document.querySelector('#subtitle-preview').readyState>=1);
  assert.equal(await page.locator('#subtitle-segments textarea').first().inputValue(),'This is a subtitle tset.');
  await page.locator('#subtitle-segments textarea').first().fill('This is a subtitle test.');
  await page.locator('#subtitle-save').click();
  await page.waitForFunction(()=>document.querySelector('#subtitle-draft-state').textContent==='Rascunho 1');
  const doc=await invoke('open_clip_subtitles',{path:fixture.selected});
  await assert.rejects(()=>invoke('save_clip_subtitles',{documentId:doc.id,revision:0,segments:doc.segments.map(c=>({id:c.id,text:c.text}))}),/mudaram/);
  await page.locator('#subtitle-render').click();
  await page.waitForFunction(()=>document.querySelector('#subtitle-status').textContent.includes('MP4 corrigido guardado'),{},{timeout:180000});
  const rendered=await invoke('render_clip_subtitles',{documentId:doc.id,revision:1});
  assert.equal(rendered.version.status,'ready');
  assert.equal(rendered.version.transcriptionRepeated,false);
  assert.equal(rendered.version.captions.style,'word_highlight');
  assert.deepEqual(rendered.version.dimensions,[1080,1920]);
  assert((await stat(rendered.version.path)).size>10000);
  assert.equal(createHash('sha256').update(await readFile(fixture.selected)).digest('hex'),fixture.originalSha256);
  const srt=await readFile(rendered.version.captions.srtPath,'utf8');
  assert(srt.includes('subtitle test.'));assert(!srt.includes('tset'));
  const ass=await readFile(rendered.version.captions.assPath,'utf8');assert(ass.includes('&H48D5FF&'));
  await page.waitForFunction(()=>document.querySelector('#subtitle-preview').readyState>=1&&document.querySelector('#subtitle-preview').duration>5.8);
  await page.screenshot({path:path.join(folder,'native-editor.png')});
  app.kill();await delay(500);await browser.close();browser=null;
  await launch();await open();
  assert.equal(await page.locator('#subtitle-segments textarea').first().inputValue(),'This is a subtitle test.');
  assert.match(await page.locator('#subtitle-draft-state').textContent(),/Rascunho 1/);
  await writeFile(path.join(folder,'verification.json'),JSON.stringify({fixture,version:rendered.version,draftRestored:true,originalPreserved:true},null,2));
  console.log(JSON.stringify({test:'subtitle-editor-native',savedRevision:1,correctedMp4:'ready',yellowHighlight:'verified',preview:'loaded',draftRestored:true,originalPreserved:true,folder}));
}finally{if(browser)await browser.close();app?.kill();}
