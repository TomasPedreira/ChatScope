import {$,createTextElement,showToast} from './dom_helpers.js';
import {invokeTauriCommand} from './tauri_client.js';

let instance;
export const getSubtitleEditor=()=>instance ||= createSubtitleEditor();

export function createSubtitleEditor() {
  const dialog=$('subtitle-editor');
  const video=$('subtitle-preview');
  let document=null,busy=false,rendering=false;
  const fields=()=>[...$('subtitle-segments').querySelectorAll('textarea')];
  const dirty=()=>!!document && fields().some((field,index)=>field.value!==document.segments[index].text);
  const mediaUrl=path=>window.__TAURI__.core.convertFileSrc?.(path) || '';
  function updateControls(){
    const changed=dirty();
    const lastReady=Math.max(0,...(document?.versions||[]).filter(v=>v.status==='ready').map(v=>v.revision));
    $('subtitle-save').disabled=busy||!changed;
    $('subtitle-render').disabled=busy||!document?.canRender||(!changed&&document.revision<=lastReady);
    $('subtitle-export').disabled=busy||!document;
    $('subtitle-restore').disabled=busy||!document;
    $('subtitle-reload').disabled=busy||!document;
    $('subtitle-close').disabled=busy;
    $('subtitle-cancel').classList.toggle('hidden',!rendering);
    for(const field of fields())field.disabled=busy;
    $('subtitle-draft-state').textContent=document
      ? `Rascunho ${document.revision}${changed?' · alterações por guardar':''}`:'';
  }
  function status(text,error=false){
    $('subtitle-status').textContent=text;
    $('subtitle-status').classList.toggle('error',error);
  }
  function showVideo(path,label){
    video.pause();
    video.src=mediaUrl(path);
    $('subtitle-preview-label').textContent=label;
  }
  function draw(){
    $('subtitle-title').textContent=document.title;
    $('subtitle-language').textContent=`${document.language.toUpperCase()} · ${document.style==='word_highlight'?'palavra ativa a amarelo':'legendas simples'}`;
    $('subtitle-segments').replaceChildren(...document.segments.map((cue,index)=>{
      const row=window.document.createElement('label');row.className='subtitle-segment';
      const time=createTextElement('button','subtitle-time',`${cue.start.toFixed(2)} — ${cue.end.toFixed(2)} s`);
      time.type='button';time.setAttribute('aria-label',`Ouvir segmento ${index+1}`);
      time.addEventListener('click',()=>{try{video.currentTime=cue.start;video.play().catch(()=>{});}catch{status('Aguarda o carregamento do vídeo para ouvir este segmento.');}});
      const text=window.document.createElement('textarea');text.rows=2;text.value=cue.text;
      text.dataset.id=cue.id;text.maxLength=10000;text.setAttribute('aria-label',`Texto do segmento ${index+1}`);
      text.addEventListener('input',updateControls);
      row.append(time,text);return row;
    }));
    const latest=document.versions.find(version=>version.status==='ready');
    $('subtitle-latest').classList.toggle('hidden',!latest);
    $('subtitle-latest').onclick=()=>showVideo(latest.path,`Versão corrigida · rascunho ${latest.revision}`);
    $('subtitle-opened').onclick=()=>showVideo(document.selectedPath,'Clip aberto · as correções aparecem após gerar uma cópia');
    updateControls();
  }
  async function run(action){
    if(busy)return;
    busy=true;updateControls();
    try{await action();}catch(error){if(dialog.open)status(String(error),true);else showToast(String(error));}finally{busy=false;rendering=false;updateControls();}
  }
  async function persist(){
    if(!dirty())return;
    const selectedPath=document.selectedPath;
    document=await invokeTauriCommand('save_clip_subtitles',{
      documentId:document.id,revision:document.revision,
      segments:fields().map(field=>({id:field.dataset.id,text:field.value})),
    });
    document.selectedPath ||= selectedPath;
    draw();
  }
  async function open(args={}){
    if(busy)return;
    if(document&&dirty()&&!window.confirm('Descartar as alterações de legendas por guardar?'))return;
    await run(async()=>{
      const result=await invokeTauriCommand('open_clip_subtitles',args);
      if(!result)return;
      document=result;draw();showVideo(document.selectedPath,'Clip aberto · as correções aparecem após gerar uma cópia');
      status(document.renderUnavailableReason||'Corrige o texto. Guardar mantém o rascunho; gerar cria outro MP4.');
      if(!dialog.open)dialog.showModal();
    });
  }
  $('open-subtitle-clip').addEventListener('click',()=>open().catch(error=>showToast(String(error))));
  $('subtitle-save').addEventListener('click',()=>run(async()=>{await persist();status('Rascunho guardado. O MP4 aberto mantém-se até gerares uma cópia corrigida.');}));
  $('subtitle-render').addEventListener('click',()=>run(async()=>{
    await persist();rendering=true;updateControls();status('A alinhar as palavras corrigidas e gerar uma cópia…');
    const result=await invokeTauriCommand('render_clip_subtitles',{documentId:document.id,revision:document.revision});
    document=result.document;draw();showVideo(result.version.path,`Versão corrigida · rascunho ${result.version.revision}`);
    status('MP4 corrigido guardado ao lado do clip aberto. O original foi preservado.');
  }));
  $('subtitle-export').addEventListener('click',()=>run(async()=>{
    await persist();const result=await invokeTauriCommand('export_clip_subtitles',{documentId:document.id,revision:document.revision});
    if(result)status('Legendas SRT exportadas.');
  }));
  $('subtitle-cancel').addEventListener('click',()=>invokeTauriCommand('cancel_subtitle_render').catch(error=>status(String(error),true)));
  $('subtitle-restore').addEventListener('click',()=>{
    fields().forEach((field,index)=>field.value=document.originalSegments[index].text);updateControls();
    status('Transcrição inicial reposta no editor. Guarda para criar outra revisão.');
  });
  $('subtitle-reload').addEventListener('click',()=>open({path:document.selectedPath}));
  function close(event){
    event?.preventDefault();
    if(busy)return;
    if(dirty()&&!window.confirm('Descartar as alterações de legendas por guardar?'))return;
    if(dirty())draw();
    video.pause();dialog.close();
  }
  $('subtitle-close').addEventListener('click',close);dialog.addEventListener('cancel',close);
  dialog.addEventListener('keydown',event=>{
    if((event.ctrlKey||event.metaKey)&&event.key==='s'){event.preventDefault();$('subtitle-save').click();}
  });
  video.addEventListener('timeupdate',()=>{
    if(!document)return;
    [...$('subtitle-segments').children].forEach((row,index)=>row.classList.toggle('active',video.currentTime>=document.segments[index].start&&video.currentTime<document.segments[index].end));
  });
  return {open};
}
