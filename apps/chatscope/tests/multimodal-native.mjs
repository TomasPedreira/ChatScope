// Real local models, private cached masters and CLI refinement; no platform access.
import {execFileSync,spawnSync} from 'node:child_process';
import {mkdir,readFile,writeFile,readdir,stat} from 'node:fs/promises';
import {fileURLToPath,pathToFileURL} from 'node:url';
import path from 'node:path';
import assert from 'node:assert/strict';
const root=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'..');
const folder=path.join(root,'artifacts','multimodal-'+Date.now());await mkdir(folder,{recursive:true});
const python=path.join(root,'.venv-youtube/Scripts/python.exe');
const executable=process.env.CHATSCOPE_EXE||path.join(root,'dist/ChatScope-Multimodal.exe');
const outputRoot=path.join(folder,'production');
const fixture=JSON.parse(execFileSync(python,['-X','utf8','-c',String.raw`
import sys,json,hashlib
from pathlib import Path
from pipeline.media_tools import run_media_command,resolve_ffmpeg_executable
from pipeline.media_sources import LocalSource
from pipeline.model_assets import ASSETS
from pipeline.audio_events import YamnetClassifier
from pipeline.semantic_context import OnnxSentenceEncoder
import numpy as np
folder=Path(sys.argv[1]);media=folder/'long-local.mp4'
expression=r'aevalsrc=if(between(t\,200\,206)+between(t\,500\,508)\,0.8\,0.003)*sin(2*PI*440*t):s=8000'
run_media_command([resolve_ffmpeg_executable(),'-v','error','-nostdin','-n','-f','lavfi','-i','color=c=blue:s=160x90:r=2','-f','lavfi','-i',expression,'-t','720','-c:v','libx264','-preset','ultrafast','-c:a','aac',str(media)],timeout=120)
metadata=LocalSource(media.as_uri()).metadata()
source={'id':metadata['id'],'url':media.as_uri(),'kind':'local','title':'Long local fixture','channel':'Fixture','start':0,'end':720,'duration':720}
points=[{'start_time':i*10.,'end_time':(i+1)*10.,'value':.9 if i in (20,50) else .05} for i in range(72)]
cached={'source':source,'analysis':{'clipProfile':{},'availability':'available','extractorVersion':'fixture','signal':'youtube_heatmap','points':points,'heatmap':points,'moments':[],
    'evidence':{'tracks':[{'name':'heatmap','quality':.9,'points':points}],'transcript':{'segments':[]}}}}
path=folder/'prospects.json';path.write_text(json.dumps(cached),encoding='utf8')
silence=YamnetClassifier().classify(np.zeros(16000,dtype=np.float32))
assert max(frame['silence'] for frame in silence)>.9
vectors=OnnxSentenceEncoder().encode(['He slipped and everybody laughed.','Ele escorregou e todos se riram.','The weather forecast predicts snow.'])
same=float(np.dot(vectors[0],vectors[1]));different=float(np.dot(vectors[0],vectors[2]));assert same>different+.4
print(json.dumps({'source':source,'analysisPath':str(path),'silenceScore':max(f['silence'] for f in silence),'semanticSame':same,'semanticDifferent':different}))
`,folder],{cwd:root,windowsHide:true,timeout:180000,encoding:'utf8'}));
const profile={duration:30,beforePeak:8,fusion:{transcript:false,chat:false,audioClassification:false,semanticContext:false},
  boundaries:{mode:'adaptive',minimumSeconds:5,preferredMinimumSeconds:15,maximumSeconds:30,contextSeconds:8,preRollSeconds:8,reactionSeconds:3}};
async function run(name,request){
  const file=path.join(folder,name+'.json'),output=path.join(folder,name+'-result.json');
  await writeFile(file,JSON.stringify({...request,outputRoot,output}));
  const result=spawnSync(executable,['--media-job',file],{cwd:root,windowsHide:true,encoding:'utf8',timeout:240000,maxBuffer:16000000});
  assert.equal(result.status,0,result.stderr||String(result.error));return JSON.parse(await readFile(output,'utf8'));
}
const produced=await run('refine',{url:fixture.source.url,analysisPath:fixture.analysisPath,produce:true,topic:'multimodal',clipProfile:profile,renderProfile:{aspect:'9:16',fit:'pad',captions:false}});
assert.equal(produced.production.status,'complete');
assert(produced.production.clips.length>=2);
assert.equal(produced.video.evidence.refinement.status,'complete');
assert(produced.video.evidence.refinement.regions.every(r=>r.end-r.start<=600));
assert(produced.production.mediaWindows.length>=2);
assert(!Object.hasOwn(produced.video,'mediaWindows'));
const starts=produced.production.clips.map(c=>c.moment.start);assert.deepEqual(starts,[...starts].sort((a,b)=>a-b));
for(const clip of produced.production.clips){
  assert.equal(clip.moment.scoring.stage,'verified_signals');
  assert.equal(clip.moment.scoring.version,2);
  assert(clip.moment.scoring.temporalWindow.end-clip.moment.scoring.temporalWindow.start<=6.001);
  assert((await stat(clip.path)).size>10000);
  assert.match(path.basename(clip.path),/^\d{2}-\d{2}-\d{2}\.\d{3}\.mp4$/);
}
const cache=(await readdir(path.join(outputRoot,'cache'))).find(n=>n.startsWith('refined-'));assert(cache);
const privatePath=path.join(outputRoot,'cache',cache,'analysis.json');const saved=JSON.parse(await readFile(privatePath,'utf8'));
assert(saved.analysis.mediaWindows.length>=2);
const reranked=await run('reuse',{url:fixture.source.url,analysisPath:privatePath,produce:false,clipProfile:profile});
assert.equal(reranked.video.evidence.reusedAnalysis.acquisitionRepeated,false);
assert(!reranked.video.moments.some(c=>c.scoring.stage==='prospect'));
await writeFile(path.join(folder,'verification.json'),JSON.stringify({models:fixture,clips:produced.production.clips.map(c=>({path:c.path,duration:c.duration})),regions:produced.video.evidence.refinement.windowCount,privateMasters:produced.production.mediaWindows.length,reuse:'passed'},null,2));
console.log(JSON.stringify({test:'multimodal-native',clips:produced.production.clips.length,models:'real ONNX inference passed',refinement:'passed',privateMasterReuse:'passed',folder}));
