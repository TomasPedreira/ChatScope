// Real CLI -> Rust fusion -> Python -> FFmpeg -> MP4 -> transactional review.
// Synthetic local media only; no platform access, model downloads or desktop input.
import {execFileSync, spawnSync} from 'node:child_process';
import {readFile, writeFile, mkdir, stat, readdir} from 'node:fs/promises';
import {createHash} from 'node:crypto';
import {fileURLToPath, pathToFileURL} from 'node:url';
import path from 'node:path';
import assert from 'node:assert/strict';

const root=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'..');
const folder=path.join(root,'artifacts',`signal-fusion-${Date.now()}`);
await mkdir(folder,{recursive:true});
const source=path.join(folder,'two-events.mp4');
const python=path.join(root,'.venv-youtube','Scripts','python.exe');
execFileSync(python,['-c',String.raw`
import math,sys,wave,subprocess
from array import array
from pathlib import Path
from pipeline.media_tools import resolve_ffmpeg_executable
target=Path(sys.argv[1]);audio=target.with_suffix('.wav');rate=8000
samples=array('h')
for i in range(55*rate):
    t=i/rate;amplitude=.8 if 8<=t<13 else .6 if 35<=t<44 else .003
    samples.append(int(32767*amplitude*math.sin(2*math.pi*440*t)))
with wave.open(str(audio),'wb') as stream:
    stream.setnchannels(1);stream.setsampwidth(2);stream.setframerate(rate);stream.writeframes(samples.tobytes())
subprocess.run([resolve_ffmpeg_executable(),'-v','error','-nostdin','-f','lavfi','-i','color=c=blue:s=320x180:r=15','-i',str(audio),'-t','55','-c:v','libx264','-preset','ultrafast','-c:a','aac',str(target)],check=True)
`,source],{cwd:root,windowsHide:true,timeout:60000});
const executable=process.env.CHATSCOPE_EXE || path.join(root,'dist','ChatScope.exe');
const outputRoot=path.join(folder,'production');
async function run(name,request,command='--media-job') {
  const file=path.join(folder,name+'.json'),output=path.join(folder,name+'-result.json');
  await writeFile(file,JSON.stringify({...request,outputRoot,output}));
  const result=spawnSync(executable,[command,file],{cwd:root,windowsHide:true,encoding:'utf8',timeout:240000,maxBuffer:16000000});
  assert.equal(result.status,0,result.stderr || String(result.error));
  return JSON.parse(await readFile(output,'utf8'));
}
const document=await run('produce',{
  url:pathToFileURL(source).href,start:0,end:55,produce:true,topic:'fusion-test',
  clipProfile:{duration:20,beforePeak:8,fusion:{enabled:true,transcript:false,chat:false},boundaries:{mode:'adaptive',minimumSeconds:5,maximumSeconds:20,contextSeconds:8,reactionSeconds:2}},
  renderProfile:{aspect:'9:16',fit:'pad',captions:false},
});
assert.equal(document.production.status,'complete');
const clips=document.production.clips;
assert.equal(clips.length,2,'Two independent audio events should produce separate clips');
assert(new Set(clips.map(clip=>Math.round(clip.duration))).size>1,'Adaptive clips should have different durations');
for(const clip of clips) {
  assert.deepEqual(clip.dimensions,[1080,1920]);
  assert(clip.duration>=5&&clip.duration<=20.2);
  assert(clip.moment.scoring.clipScore>=35);
  assert.equal(clip.moment.scoring.probability,false);
  assert.deepEqual(Object.keys(clip.moment.scoring.signalScores),['audio']);
  assert((await stat(clip.path)).size>10000);
  assert.equal(createHash('sha256').update(await readFile(clip.path)).digest('hex'),clip.sha256);
}
const sourceIdentity=document.source;
// Re-rank saved private evidence and render with a new editorial policy, without acquisition.
const cacheEntries=await readdir(path.join(outputRoot,'cache'),{withFileTypes:true});
const cachedAnalysis=path.join(outputRoot,'cache',cacheEntries.find(entry=>entry.isDirectory()).name,'analysis.json');
// Seed explicit synthetic preferences only in this test's isolated store.
const learned=JSON.parse(execFileSync(python,['-c',String.raw`
import sys,json
from pipeline.review_feedback import FeedbackStore
from pipeline.review_calibration import WeightCalibrator
store=FeedbackStore(sys.argv[1])
for identity in ('train-a','train-b','train-c'):
    source={'id':identity,'kind':'local'}
    for i in range(12):
        approved=i%2==0
        values={'heatmap':.9 if approved else .1,'audio':.1 if approved else .9,'transcript':.5}
        scoring={'version':2,'featureSchema':'temporal_window_v1','stage':'verified_signals','boundaries':{'version':2},'signalScores':{n:{'calibrated':v,'quality':.8,'coverage':1} for n,v in values.items()}}
        store.record(source,{'start':i*30,'end':i*30+20,'scoring':scoring},'approved' if approved else 'rejected',category='selection')
print(json.dumps(WeightCalibrator(store).evaluate(source)))
`,outputRoot],{cwd:root,windowsHide:true,encoding:'utf8'}));
assert.equal(learned.status,'activated');
const reused=await run('reuse',{
  url:pathToFileURL(source).href,start:0,end:55,produce:true,topic:'cached-fusion-test',analysisPath:cachedAnalysis,
  clipProfile:{duration:20,beforePeak:12,fusion:{enabled:true,transcript:false,chat:false},boundaries:{mode:'adaptive',minimumSeconds:5,preferredMinimumSeconds:20,maximumSeconds:20,contextSeconds:12}},
  renderProfile:{aspect:'9:16',fit:'pad',captions:false},
});
assert.equal(reused.video.evidence.reusedAnalysis.acquisitionRepeated,false);
assert.equal(reused.production.clips.length,2);
assert(reused.production.clips.every(clip=>clip.moment.scoring.boundaries.version===2));
assert.equal(reused.video.evidence.reviewWeights.version,learned.version);
for(const name of Object.keys(learned.weights)){
  assert(Math.abs(reused.video.clipProfile.fusion.weights[name]-learned.weights[name])<1e-12);
  assert(Math.abs(reused.production.clipProfile.fusion.weights[name]-learned.weights[name])<1e-12);
}
assert(reused.production.clips.every(clip=>clip.moment.scoring.reviewWeights.version===learned.version));
const invalidCached=JSON.parse(await readFile(cachedAnalysis,'utf8'));
invalidCached.source.url='file:///different-source.mp4';
const invalidCachedPath=path.join(folder,'wrong-source.json');
await writeFile(invalidCachedPath,JSON.stringify(invalidCached));
const invalidRequestPath=path.join(folder,'wrong-source-request.json');
await writeFile(invalidRequestPath,JSON.stringify({url:pathToFileURL(source).href,analysisPath:invalidCachedPath,outputRoot,output:path.join(folder,'should-not-exist.json')}));
const invalidRun=spawnSync(executable,['--media-job',invalidRequestPath],{cwd:root,windowsHide:true,encoding:'utf8',timeout:30000});
assert.notEqual(invalidRun.status,0,'Cached evidence from another source must be rejected');
await run('approve',{operation:'record',source:sourceIdentity,candidate:clips[0].moment,decision:'approved'},'--review-job');
await run('approve-again',{operation:'record',source:sourceIdentity,candidate:clips[0].moment,decision:'approved'},'--review-job');
await run('reject',{operation:'record',source:sourceIdentity,candidate:clips[1].moment,decision:'rejected',reason:'Synthetic negative review'},'--review-job');
await run('missed',{operation:'record',source:sourceIdentity,candidate:{start:22,end:28},decision:'missed'},'--review-job');
const metrics=await run('metrics',{operation:'metrics',source:sourceIdentity},'--review-job');
assert.deepEqual(metrics.counts,{approved:1,rejected:1,missed:1});
assert.equal(metrics.approvalRate,.5);
assert.equal(metrics.falsePositiveRate,null);
assert.equal(metrics.unresolvedMissedMoments,1);
const optedOut=await run('opt-out',{
  url:pathToFileURL(source).href,start:0,end:55,produce:false,analysisPath:cachedAnalysis,
  clipProfile:{fusion:{useReviewWeights:false,transcript:false,chat:false}},
});
assert.equal(optedOut.video.evidence.reviewWeights.applied,false);
assert.equal(optedOut.video.clipProfile.fusion.weights.audio,.45);
await writeFile(path.join(folder,'verification.json'),JSON.stringify({durations:clips.map(c=>c.duration),metrics},null,2));
console.log(JSON.stringify({test:'signal-fusion-native',clips:clips.length,durations:clips.map(c=>c.duration),approvalRate:metrics.approvalRate,hashes:'verified',reviewPersistence:'passed',folder}));
