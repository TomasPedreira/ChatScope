"""Find produced clips, edit fixed subtitle text, and render copies from original media."""
from hashlib import sha256
from pathlib import Path
import json
import math
import re
import shutil

from .caption_models import SubtitleCue
from .caption_service import normalize_cues, format_subtitle_timestamp
from .job_storage import write_json_atomically, write_text_atomically
from .media_tools import run_media_command, resolve_ffmpeg_executable
from .native_chat_recording import NativeChatRecording, file_sha256
from .saved_caption_service import SavedCaptionService
from .subtitle_documents import SubtitleDocumentStore
from .video_renderer import FFmpegRenderer


def read_json(path):
    path = Path(path).resolve(strict=True)
    if not path.is_file() or path.stat().st_size > 32*1024*1024:
        raise ValueError('Metadados de clip inválidos ou demasiado extensos.')
    return json.loads(path.read_text(encoding='utf-8-sig'))


def within(path, root):
    resolved = Path(path).resolve()
    if not resolved.is_relative_to(Path(root).resolve()):
        raise ValueError('O ficheiro de legendas não pertence à produção deste clip.')
    return resolved


def validate_segments(items, duration):
    if not isinstance(items, list) or not 1 <= len(items) <= 2000:
        raise ValueError('Este clip não tem segmentos de legendas editáveis.')
    result, previous, total = [], 0.0, 0
    for index, item in enumerate(items):
        start, end, text = item.get('start'), item.get('end'), item.get('text')
        if any(type(value) not in (int,float) or not math.isfinite(value) for value in (start,end)) or not isinstance(text,str):
            raise ValueError('Transcrição guardada inválida.')
        total += len(text)
        if start < previous-.001 or end <= start or end > duration+.05 or len(text)>10000 or total>200000:
            raise ValueError('Tempos ou texto das legendas inválidos.')
        result.append({'id':str(index),'start':start,'end':end,'text':text})
        previous = end
    return result


def resolve_production_clip(selected_path, digest, roots, manifest_path=None):
    roots = [Path(root).resolve(strict=True) for root in roots if Path(root).is_dir()][:8]
    manifests = []
    if manifest_path:
        candidate = Path(manifest_path).resolve()
        if any(candidate.is_relative_to(root) for root in roots):
            manifests.append(candidate)
    for root in roots:
        manifests.extend(path for path in root.rglob('job.json') if path.parent.parent.name == 'jobs' and path.resolve().is_relative_to(root))
        if len(manifests)>10000:
            raise ValueError('Há demasiados projetos de clips nesta pasta; abre o clip na lista da produção.')
    for manifest_path in dict.fromkeys(manifests):
        try:
            job = read_json(manifest_path)
        except (ValueError,OSError):
            continue
        for clip in job.get('clips',[]):
            if clip.get('status')!='ready' or clip.get('sha256')!=digest:
                continue
            captions = clip.get('captions') or {}
            if captions.get('status')!='ready' or not captions.get('transcriptPath'):
                raise ValueError('Este clip não tem legendas guardadas. Cria o clip com legendas para as editar.')
            root = manifest_path.parents[3]
            transcript_path = within(captions['transcriptPath'],root)
            transcript = read_json(transcript_path)
            duration = transcript.get('inputEndSeconds',0)-transcript.get('inputStartSeconds',0)
            if not 0 < duration <= 180.01:
                raise ValueError('Duração do projeto de legendas inválida.')
            media = Path(clip.get('media','')).resolve()
            if job['source']['kind']!='local':
                within(media,root)
            if Path(transcript.get('inputMedia','')).resolve()!=media or abs(transcript['inputStartSeconds']-(clip['moment']['start']-clip.get('mediaOrigin',0)))>.001:
                raise ValueError('A transcrição pertence a outro vídeo ou corte.')
            if abs(transcript['inputEndSeconds']-(clip['moment']['end']-clip.get('mediaOrigin',0)))>.001:
                raise ValueError('A transcrição pertence a outro corte.')
            segments = validate_segments(transcript.get('segments'),duration)
            binding = {'manifestPath':str(manifest_path),'productionRoot':str(root),'source':job['source'],
                'clip':clip,'renderProfile':job['renderProfile'],'recordingStartedAt':job.get('recordingStartedAt'),
                'transcript':transcript,'media':str(media),'duration':duration,
                'exportStem':Path(selected_path).stem}
            return binding,segments
    raise ValueError('Não foi encontrado o projeto deste MP4. Abre um clip produzido pelo ChatScope com os ficheiros de trabalho ainda guardados.')


def document_view(document, selected_path=None, digest=None):
    binding = document['binding']
    return {'id':document['id'],'revision':document['revision'],'segments':document['segments'],
        'originalSegments':document['original_segments'],'duration':binding['duration'],
        'language':binding['transcript']['language'],'style':binding['clip']['captions']['style'],
        'title':binding['source'].get('title') or binding['exportStem'],
        'selectedPath':str(selected_path) if selected_path else None,'selectedSha256':digest,
        'canRender':Path(binding['media']).is_file(),
        'renderUnavailableReason':None if Path(binding['media']).is_file() else 'Falta o vídeo original na cache. Podes guardar o rascunho ou exportar SRT.',
        'versions':document['versions']}


def open_document(request, store):
    selected = Path(request['clipPath']).resolve(strict=True)
    if selected.suffix.lower()!='.mp4' or not selected.is_file():
        raise ValueError('Escolhe um MP4 produzido pelo ChatScope.')
    digest = file_sha256(selected)
    document = store.find_hash(digest)
    if document is None:
        binding,segments = resolve_production_clip(selected,digest,request.get('searchRoots',[]),request.get('manifestPath'))
        document = store.create(sha256(('subtitle:'+digest).encode()).hexdigest(),digest,binding,segments)
    store.recover(document['id'])
    return document_view(store.get(document['id']),selected,digest)


def prepared_transcript(document):
    binding = document['binding']
    cues = normalize_cues([SubtitleCue(c['start'],c['end'],c['text']) for c in document['segments'] if c['text'].strip()],binding['duration'])
    transcript = {**binding['transcript'],'provider':'human_edited','editedDocumentId':document['id'],
        'editedRevision':document['revision'],'originalProvider':binding['transcript']['provider'],
        'segments':[{'start':cue.start_seconds,'end':cue.end_seconds,'text':cue.text} for cue in cues]}
    srt = '\n'.join(f'{index+1}\n{format_subtitle_timestamp(cue.start_seconds)} --> {format_subtitle_timestamp(cue.end_seconds)}\n{cue.text}\n' for index,cue in enumerate(cues))
    return transcript,srt


def render_document(request, store, renderer_factory=FFmpegRenderer):
    document_id = request['documentId']
    if not re.fullmatch('[a-zA-Z0-9_-]{1,80}',str(request.get('id',''))):
        raise ValueError('Identificador de geração inválido.')
    with store.render_lease(document_id):
        store.interrupt_pending(document_id)
        document = store.get(document_id)
        if type(request['revision']) is not int or document['revision']!=request['revision']:
            raise ValueError('O rascunho mudou. Recarrega antes de gerar o MP4.')
        binding = document['binding']
        media = Path(binding['media']).resolve(strict=True)
        selected = Path(request['selectedPath']).resolve(strict=True)
        digest = file_sha256(selected)
        recognized = store.find_hash(digest)
        if digest!=request['selectedSha256'] or recognized is None or recognized['id']!=document_id:
            raise ValueError('O clip aberto mudou; volta a abri-lo antes de gerar uma cópia.')
        for version in document['versions']:
            path=Path(version['path']) if version.get('path') else None
            if version['status']=='ready' and version['revision']==document['revision'] and path is not None and path.parent==selected.parent and path.is_file() and file_sha256(path)==version['sha256']:
                with store.connect() as db:
                    result=json.loads(db.execute('SELECT metadata FROM renders WHERE id=?',(version['id'],)).fetchone()['metadata'])
                return {'version':result,'document':document_view(document,selected,digest)}
        media_identity = (media.stat().st_size,media.stat().st_mtime_ns)
        render_id = request['id']
        store.begin_render(render_id,document)
        work = store.folder/document_id/'renders'/render_id
        work.mkdir(parents=True,exist_ok=False)
        pending = None
        try:
            transcript,srt = prepared_transcript(document)
            transcript_path,srt_path,audio_path = work/'edited.json',work/'edited.srt',work/'speech.wav'
            write_json_atomically(transcript_path,transcript)
            write_text_atomically(srt_path,srt)
            run_media_command([resolve_ffmpeg_executable(),'-v','error','-nostdin','-n','-ss',str(transcript['inputStartSeconds']),
                '-i',str(media),'-t',str(binding['duration']),'-vn','-ar','16000','-ac','1',str(audio_path)])
            profile = json.loads(json.dumps(binding['renderProfile']))
            overlay = None
            chat = binding['clip'].get('chat') or {}
            if chat.get('appearance')=='native' and chat.get('status') in ('available','ready','partial') and chat.get('archivePath'):
                from .chat_models import ChatProfile
                archive = within(chat['archivePath'],binding['productionRoot'])
                recording = NativeChatRecording.read(archive)
                overlay={'recording':recording,'source':binding['source'],'recordingStartedAt':binding['recordingStartedAt'],
                    'profile':ChatProfile.from_dict(profile.get('chatProfile',{})),
                    'start':binding['clip']['moment']['start'],'end':binding['clip']['moment']['end']}
            elif chat and chat.get('fallback')!='without_chat' and chat.get('messageCount',0)>0:
                raise ValueError('Este arquivo antigo tem chat reconstruído; a sua reedição não é suportada.')
            else:
                profile['chatProfile']={**profile.get('chatProfile',{}),'enabled':False}
            renderer = renderer_factory(caption_service=SavedCaptionService(transcript_path,srt_path,audio_path))
            draft = work/'corrected.mp4'
            metadata = renderer.render(media,draft,transcript['inputStartSeconds'],transcript['inputEndSeconds'],profile,chat_overlay=overlay)
            if media_identity!=(media.stat().st_size,media.stat().st_mtime_ns):
                raise ValueError('O vídeo original mudou durante a geração.')
            target = selected.parent/f"{binding['exportStem']}-subtitles-r{document['revision']}-{render_id[-8:]}.mp4"
            if target.exists() or target==selected:
                raise ValueError('O destino já existe; o clip anterior foi preservado.')
            pending = target.with_name('.'+target.stem+'.pending.mp4')
            if pending.exists():
                raise ValueError('O ficheiro temporário já existe.')
            shutil.copyfile(draft,pending)
            output_digest = file_sha256(pending)
            pending.replace(target)
            result={'id':render_id,'revision':document['revision'],'status':'ready','path':str(target),'sha256':output_digest,
                'duration':metadata['duration'],'dimensions':[metadata['width'],metadata['height']],
                'captions':metadata.get('captions'),'chat':metadata.get('chat'),'transcriptionRepeated':False}
            write_json_atomically(work/'render.json',result)
            store.finish_render(render_id,'ready',result)
            return {'version':result,'document':document_view(store.get(document_id),selected,digest)}
        except Exception as error:
            store.finish_render(render_id,'error',error=str(error)[:1500])
            raise
        finally:
            if pending is not None and pending.is_file():
                pending.unlink()


def subtitle_request(request):
    store = SubtitleDocumentStore(request['root'])
    operation = request['operation']
    if operation=='load':
        return open_document(request,store)
    if operation=='save':
        return document_view(store.save(request['documentId'],request['revision'],request['segments']))
    if operation=='render':
        return render_document(request,store)
    if operation=='export':
        document=store.get(request['documentId'])
        if document['revision']!=request['revision']:
            raise ValueError('O rascunho mudou. Recarrega antes de exportar.')
        return {'srt':prepared_transcript(document)[1],'revision':document['revision']}
    raise ValueError('Operação de legendas desconhecida.')
