import {$,formatClipTimestamp} from './dom_helpers.js';
import {invokeTauriCommand} from './tauri_client.js';
import {getSubtitleEditor} from './subtitle_editor_view.js';

export function createReviewGallery(){
  const dialog=$('review-gallery'),video=$('gallery-video');
  let items=[],learning=[],current=null,busy=false,opening=0,refreshing=false;
  const today=new Date();today.setMinutes(today.getMinutes()-today.getTimezoneOffset());
  $('gallery-date').value=today.toISOString().slice(0,10);
  const request=(operation,args={})=>invokeTauriCommand('review_gallery',{operation,date:$('gallery-date').value,...args});
  const sourceKey=c=>c.sourceGroup||c.sourceId;
  const order=data=>[...data].sort((a,b)=>a.topic.localeCompare(b.topic)||sourceKey(a).localeCompare(sourceKey(b))||a.moment.start-b.moment.start||a.moment.end-b.moment.end||a.id.localeCompare(b.id));
  const visible=()=>items.filter(c=>(!$('gallery-source').value||sourceKey(c)===$('gallery-source').value)&&(!$('gallery-pending').checked||!c.review));
  const status=(text,error=false)=>{$('gallery-status').textContent=text;$('gallery-status').classList.toggle('error',error);};
  function controls(){
    for(const id of ['gallery-approve','gallery-reject','gallery-next','gallery-prev','gallery-edit','gallery-rollback'])$(id).disabled=busy||!current;
    $('gallery-edit').disabled=busy||!current?.canEditSubtitles;
    $('gallery-learning').disabled=busy;
    $('gallery-date').disabled=busy;
    $('gallery-source').disabled=busy;
    $('gallery-pending').disabled=busy;
    $('gallery-reason').disabled=busy||!current;
    $('gallery-category').disabled=busy||!current;
    $('gallery-items').disabled=busy;
    $('gallery-rollback').disabled=busy||!current||!learning.find(l=>l.scope===current.scope)?.version;
  }
  function drawLearning(){
    $('gallery-learning').checked=learning.every(l=>l.enabled);
    $('gallery-learning-state').textContent=learning.map(l=>{
      const progress=l.progress||{};
      return `${l.scope}: ${l.enabled?'aprendizagem ativa':'pausada'} · ${l.version?'versão '+l.version:'pesos iniciais'} · ${progress.eligible||0} avaliações de seleção (mínimo 30, com aprovações/rejeições e 3 vídeos). `+
        Object.entries(l.weights||{}).map(([k,v])=>`${k} ${(v*100).toFixed(1)}%`).join(' / ');
    }).join('\n')||'Ainda não há clips neste dia.';
  }
  function drawList(){
    const selected=$('gallery-source').value;
    const sources=[...new Map(items.map(c=>[sourceKey(c),c.topic])).entries()];
    $('gallery-source').replaceChildren(new Option('Todas as fontes',''),...sources.map(([id,label])=>new Option(label,id)));
    if(sources.some(([id])=>id===selected))$('gallery-source').value=selected;
    const filtered=visible();
    $('gallery-items').replaceChildren(...filtered.map(c=>new Option(`${c.review?c.review.decision==='approved'?'✓ ':'✕ ':''}${formatClipTimestamp(c.moment.start)} · ${c.topic} · ${c.duration.toFixed(1)}s`,c.id)));
    if(current)$('gallery-items').value=current.id;
    const approved=items.filter(c=>c.review?.decision==='approved').length,rejected=items.filter(c=>c.review?.decision==='rejected').length;
    $('gallery-count').textContent=`${items.length} clips · ${approved} aprovados · ${rejected} rejeitados · ${items.length-approved-rejected} por rever`;
    controls();
  }
  async function openItem(id){
    const seq=++opening;
    if(!id){current=null;video.pause();video.removeAttribute('src');video.load();$('gallery-title').textContent='Sem clips por rever nesta seleção.';controls();return;}
    busy=true;current=null;video.pause();controls();status('A verificar e abrir o clip…');
    try{
      const item=await request('open',{itemId:id});if(seq!==opening)return;
      current=item;video.pause();video.src=window.__TAURI__.core.convertFileSrc(item.path);
      $('gallery-title').textContent=formatClipTimestamp(item.moment.start);
      $('gallery-source-label').textContent=`${item.topic} · ${item.duration.toFixed(1)}s · até ${formatClipTimestamp(item.moment.end)}`;
      $('gallery-path').textContent=item.path;
      $('gallery-reason').value=item.review?.reason||'';
      $('gallery-category').value=item.review?.category||'';
      $('gallery-items').value=item.id;
      status(item.review?`Decisão guardada: ${item.review.decision==='approved'?'aprovado':'rejeitado'}`:'Vê o clip e guarda a tua avaliação.');
    }catch(error){status(String(error),true);}finally{if(seq===opening){busy=false;controls();}}
  }
  async function refresh(select=false){
    if(refreshing||busy)return;
    refreshing=true;
    try{
      const data=await request('list');items=order(data.clips);learning=data.learning;
      drawList();drawLearning();
      const filtered=visible();
      if(select||!current||!filtered.some(c=>c.id===current.id))await openItem(filtered[0]?.id);
      $('gallery-warnings').textContent=(data.warnings||[]).join(' · ');
    }catch(error){status(String(error),true);}finally{refreshing=false;}
  }
  async function move(delta){
    if(busy)return;
    const filtered=visible(),index=filtered.findIndex(c=>c.id===current?.id);
    await openItem(filtered[Math.min(filtered.length-1,Math.max(0,index+delta))]?.id);
  }
  async function save(decision){
    if(busy||!current)return;
    const category=$('gallery-category').value;
    if(decision==='rejected'&&!category){status('Escolhe o motivo da rejeição.',true);$('gallery-category').focus();return;}
    busy=true;controls();
    try{
      const result=await request('record',{itemId:current.id,decision,category:category||'selection',reason:$('gallery-reason').value});
      current.review=result.label;const old=items.find(c=>c.id===current.id);if(old)old.review=result.label;
      drawList();
      const messages={activated:'Nova versão dos pesos ativada após validação.',waiting_for_reviews:'A reunir exemplos para calibrar os pesos.',waiting_for_balanced_videos:'Faltam avaliações equilibradas em vídeos diferentes.',waiting_for_new_reviews:'A aguardar mais 10 avaliações novas ou alteradas.',validation_did_not_improve:'Os novos pesos não melhoraram a validação; mantidos os atuais.',disabled:'Aprendizagem pausada.',error:'Avaliação guardada; a calibração encontrou um erro.'};
      status(`Avaliação guardada. ${messages[result.learning?.status]||''}`);
      const data=await request('list');items=order(data.clips);learning=data.learning;drawList();drawLearning();
    }catch(error){status(String(error),true);}finally{busy=false;controls();}
  }
  $('open-review-gallery').onclick=async()=>{dialog.showModal();await refresh(!current);};
  $('gallery-close').onclick=()=>dialog.close();dialog.addEventListener('close',()=>video.pause());
  $('gallery-refresh').onclick=()=>refresh();
  $('gallery-date').onchange=()=>refresh(true);
  $('gallery-source').onchange=$('gallery-pending').onchange=()=>{drawList();openItem(visible()[0]?.id);};
  $('gallery-items').onchange=()=>openItem($('gallery-items').value);
  $('gallery-next').onclick=()=>move(1);$('gallery-prev').onclick=()=>move(-1);
  $('gallery-approve').onclick=()=>save('approved');$('gallery-reject').onclick=()=>save('rejected');
  $('gallery-edit').onclick=async()=>{if(current&&!busy){video.pause();await getSubtitleEditor().open({path:current.path});}};
  $('gallery-learning').onchange=async()=>{try{const data=await request('toggle',{enabled:$('gallery-learning').checked});learning=data.learning;drawLearning();}catch(error){status(String(error),true);}};
  $('gallery-rollback').onclick=async()=>{if(current&&!busy){try{await request('rollback',{itemId:current.id});await refresh();status('Reposta a versão anterior para esta plataforma.');}catch(error){status(String(error),true);}}};
  dialog.addEventListener('keydown',event=>{
    if(event.target.matches('input,textarea,select')||busy||$('subtitle-editor').open)return;
    if(event.key==='ArrowRight'){event.preventDefault();move(1);}
    if(event.key==='ArrowLeft'){event.preventDefault();move(-1);}
  });
  setInterval(()=>{if(dialog.open&&!busy&&!$('subtitle-editor').open)refresh();},8000);
  return {refresh,openItem};
}
