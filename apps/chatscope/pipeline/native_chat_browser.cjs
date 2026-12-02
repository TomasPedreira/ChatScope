/* Capture pixels from the official chat panel. No message injection or CSS reconstruction. */
const fs = require('node:fs');
const path = require('node:path');
const { performance } = require('node:perf_hooks');

async function record(request) {
  const { chromium } = require(request.playwrightPath);
  const target = request.target;
  const edge = process.platform === 'win32' && [process.env['PROGRAMFILES(X86)'],process.env.PROGRAMFILES].filter(Boolean).some(root=>fs.existsSync(path.join(root,'Microsoft','Edge','Application','msedge.exe')));
  const browser = await chromium.launch({ headless: true, ...(edge ? { channel: 'msedge' } : {}) });
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 }, deviceScaleFactor: 2, colorScheme: 'dark', serviceWorkers: 'block' });
  const page = await context.newPage();
  const frames = [];
  const deadline = performance.now() + (request.end-request.start+150)*1000;
  try {
    await page.goto(target.page_url, { waitUntil: 'domcontentloaded', timeout: 45000 });
    const scope = target.frame_selector ? page.frameLocator(target.frame_selector) : page;
    const panel = scope.locator(target.panel_selector).first();
    await panel.waitFor({ state: 'visible', timeout: 30000 });
    if (!request.live && target.replay_frame_path) {
      const src = await page.locator(target.frame_selector).getAttribute('src');
      if (!src || new URL(src, target.page_url).pathname !== target.replay_frame_path) throw new Error('A plataforma não disponibilizou o painel de replay oficial.');
    }
    const video = page.locator('video').first();
    const absoluteStart = request.start + target.seek_offset;
    const absoluteEnd = request.end + target.seek_offset;
    if (!request.live) {
      if (!Number.isFinite(target.video_duration) || target.video_duration <= 0) throw new Error('Não foi possível verificar o relógio do VOD original.');
      await page.waitForFunction(expected => {
        const v = document.querySelector('video');
        return v && Number.isFinite(v.duration) && Math.abs(v.duration-expected) < 3;
      }, target.video_duration, { timeout: 45000 });
      await video.evaluate((v, start) => { v.muted=true; v.playbackRate=1; v.currentTime=Math.max(0,start-5); }, absoluteStart);
      await video.evaluate(v => v.play());
      await page.waitForFunction(start => { const v=document.querySelector('video');return v && !v.paused && v.currentTime>=start; }, absoluteStart, {timeout: 30000});
      const first = await video.evaluate(v => v.currentTime);
      if (first > absoluteStart+.5) throw new Error('O replay não ficou sincronizado com o início do clip.');
    }
    if (target.message_selector) {
      await scope.locator(target.message_selector).first().waitFor({state:'visible',timeout:15000});
    }
    const initialBox = await panel.boundingBox();
    if (!initialBox || initialBox.width < 100 || initialBox.height < 50) throw new Error('O painel original de chat não está acessível.');
    const begin = performance.now();
    let previous = -Infinity;
    while (performance.now()<deadline) {
      if (request.live && fs.existsSync(request.stopFile)) break;
      const before = Date.now()/1000;
      const clock = request.live ? (performance.now()-begin)/1000 : (await video.evaluate(v=>v.currentTime))-absoluteStart;
      if (!request.live && frames.length===0 && clock>.5) throw new Error('O painel original não ficou pronto a tempo do início do clip.');
      if (!request.live && clock>=request.end-request.start) break;
      if (request.live && clock>request.end-request.start+90) throw new Error('A captura original terminou sem ordem de paragem.');
      if (clock<=previous+.015) { await page.waitForTimeout(30);continue; }
      const box = await panel.boundingBox();
      if (!box || box.width<100 || box.height<50) throw new Error('O painel de chat deixou de estar disponível.');
      const height = Math.min(box.height,box.width*3);
      const clip = {x:Math.max(0,box.x),y:Math.max(0,box.y+box.height-height),width:box.width,height};
      if (clip.x+clip.width>1440.5 || clip.y+clip.height>1000.5) throw new Error('O painel original ficou fora da área de captura.');
      const filename = `native-${String(frames.length).padStart(6,'0')}.png`;
      await page.screenshot({path:path.join(request.framesDirectory,filename),clip});
      const after = Date.now()/1000;
      frames.push({file:filename,time:Math.max(0,clock),utc:(before+after)/2});
      if (frames.length===1) fs.writeFileSync(request.readyFile, JSON.stringify({ ready:true, captureOrigin:request.live?'official_live':'official_replay' }));
      previous=clock;
      if (frames.length>6000) throw new Error('Limite de frames da captura original atingido.');
      await page.waitForTimeout(100);
    }
    if (performance.now()>=deadline) throw new Error('O replay oficial não avançou dentro do limite.');
    if (frames.length<2) throw new Error('Não foram gravados frames suficientes do painel original.');
    fs.writeFileSync(request.framesManifest,JSON.stringify({frames,endedUtc:Date.now()/1000,capturePage:target.page_url}));
  } finally { await context.close();await browser.close(); }
}

record(JSON.parse(fs.readFileSync(0,'utf8'))).catch(error=>{ console.error(error.message);process.exitCode=1; });
