"""Review current deliveries using original production manifests as evidence."""
from pathlib import Path
import json
import re

from .native_chat_recording import file_sha256
from .review_feedback import interval_key
from .review_calibration import WeightCalibrator, safe_evaluate, scope_key
from .subtitle_editing import read_json
from .clip_presentation import timestamp_title, source_folder
from .boundary_calibration import BoundaryCalibrator,safe_boundary_evaluate


def allowed(path, roots):
    value = Path(path).resolve()
    if not any(value.is_relative_to(Path(root).resolve()) for root in roots):
        raise ValueError('Metadados fora da pasta de produção.')
    return value


def catalog(request, store):
    date = request['date']
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}',date):
        raise ValueError('Data de revisão inválida.')
    root = Path(request['root']).resolve()
    media_root = Path(request.get('mediaRoot',root)).resolve()
    roots = [root, media_root]
    day = root/date
    entries, warnings, manifest_cache, production_days = [], [], {}, {}
    sources_path = day/'sources.json'
    if sources_path.is_file():
        for source in read_json(sources_path).get('sources',[]):
            if not source.get('statePath'):
                continue
            try:
                state = read_json(allowed(source['statePath'],roots))
                if state.get('errors'):
                    warnings.append(f"{source.get('topic',source.get('id'))}: exportação incompleta; {len(state.get('ready',[]))} clips disponíveis.")
                for delivery in state.get('ready',[]):
                    original = allowed(delivery['originalPath'],roots)
                    manifest = delivery.get('manifestPath')
                    if manifest:
                        manifest = allowed(manifest,roots)
                    else:
                        # Old deliveries used job IDs in filenames. New exports
                        # have timestamps, so resolve by the original path/hash.
                        production_day = next((p for p in original.parents if re.fullmatch(r'\d{4}-\d{2}-\d{2}',p.name) and (p/'jobs').is_dir()),None)
                        if production_day is None:
                            raise ValueError('Falta a pasta de produção deste clip.')
                        if production_day not in production_days:
                            index = {}
                            paths = list((production_day/'jobs').glob('*/job.json'))
                            if len(paths)>10000:
                                raise ValueError('Há demasiados projetos de clips nesta pasta.')
                            for path in paths:
                                path = allowed(path,roots)
                                job = read_json(path)
                                manifest_cache[path] = job
                                for clip in job.get('clips',[]):
                                    if clip.get('status') == 'ready' and clip.get('path'):
                                        index[(str(Path(clip['path']).resolve()),clip.get('sha256'))] = path
                            production_days[production_day] = index
                        manifest = production_days[production_day].get((str(original),delivery['sha256']))
                        if manifest is None:
                            raise ValueError('Não foi encontrado o projeto deste clip.')
                    entries.append((manifest,delivery['sha256'],delivery['path'],source.get('topic'),original))
            except (OSError,ValueError,KeyError) as error:
                warnings.append(str(error))
    # Also include clips produced normally in the application today.
    for manifest in sorted((day/'jobs').glob('*/job.json')):
        try:
            for clip in read_json(manifest).get('clips',[]):
                if clip.get('status') == 'ready':
                    entries.append((manifest,clip.get('sha256'),clip.get('path'),None,clip.get('path')))
        except (OSError,ValueError) as error:
            warnings.append(str(error))
    with store.connect() as db:
        reviews = {row[0]:json.loads(row[1]) for row in db.execute('SELECT id,payload FROM reviews')}
    result, manifests = {}, manifest_cache
    for manifest,digest,delivery,topic,expected_original in entries:
        try:
            manifest = allowed(manifest,roots)
            if manifest not in manifests:
                manifests[manifest] = read_json(manifest)
            job = manifests[manifest]
            clip = next(c for c in job.get('clips',[]) if c.get('status') == 'ready' and c.get('sha256') == digest and Path(c['path']).resolve() == Path(expected_original).resolve())
            original = allowed(clip['path'],roots)
            # Delivery location is read from the local trusted batch record,
            # never from a UI argument. Opening verifies the manifest's hash.
            selected = Path(delivery).resolve() if delivery and Path(delivery).is_file() else original
            if not selected.is_file():
                continue
            source = dict(job['source'])
            if job.get('recordingStartedAt') is not None:
                source['recordingStartedAt'] = job['recordingStartedAt']
            identity = interval_key(source,clip['moment'])
            result[identity] = {'id':identity,'title':timestamp_title(clip['moment']['start']),'sourceTitle':source.get('title') or source['id'],
                'sourceGroup':source_folder(source,job.get('recordingStartedAt')), 'topic':topic or job.get('topic') or source['id'],
                'sourceId':source['id'],'scope':scope_key(source),'source':source,'duration':clip['duration'], 'moment':clip['moment'],
                'path':str(selected),'sha256':digest,'manifestPath':str(manifest),
                'canEditSubtitles':(clip.get('captions') or {}).get('status') == 'ready',
                'review':reviews.get(identity),'profile':job.get('clipProfile',{}),
                'analysisCandidates':job.get('analysisCandidates') or [c['moment'] for c in job['clips']]}
        except (OSError,ValueError,KeyError,StopIteration,IndexError) as error:
            warnings.append(str(error))
    return sorted(result.values(),key=lambda c:(c['topic'],c['sourceGroup'],c['moment']['start'],c['moment']['end'],c['id'])), list(dict.fromkeys(warnings))[:10]


def public_item(item):
    result={k:v for k,v in item.items() if k not in ('profile','analysisCandidates','source')}
    if result.get('review'):
        result['review']={key:result['review'].get(key) for key in ('id','decision','reason','category','correctedRange','updatedAt')}
    return result


def gallery_request(request, store):
    operation = request['operation']
    calibrator = WeightCalibrator(store) if operation != 'gallery_record' else None
    if operation == 'gallery_toggle':
        calibrator.configure(request['enabled'])
    items,warnings = catalog(request,store)
    if operation in ('gallery_list','gallery_toggle'):
        learning = {}
        for item in items:
            scope = scope_key(item['source'])
            if scope not in learning:
                state = calibrator.state(item['source'])
                records = calibrator.records(item['source'])
                state['progress'] = {'eligible':len(records),'minimum':30,'videos':len({r['source']['id'] for r in records})}
                boundary=BoundaryCalibrator(store)
                state['boundaries']=boundary.state(item['source'])
                state['boundaries']['eligible']=len(boundary.records(item['source']))
                learning[scope] = state
        return {'date':request['date'],'clips':[public_item(c) for c in items], 'learning':list(learning.values()), 'warnings':warnings}
    item = next((c for c in items if c['id'] == request.get('itemId')),None)
    if item is None:
        raise ValueError('O clip já não está neste lote. Atualiza a lista.')
    if operation == 'gallery_rollback':
        return {'weights':calibrator.rollback(item['source']),'boundaries':BoundaryCalibrator(store).rollback(item['source'])}
    if operation not in ('gallery_open','gallery_record','gallery_prepare'):
        raise ValueError('Operação da galeria desconhecida.')
    if file_sha256(item['path']) != item['sha256']:
        raise ValueError('O MP4 mudou e não corresponde ao projeto. A revisão não foi guardada.')
    if operation=='gallery_prepare':
        # Internal Tauri transport. Keep raw signal distributions for the same
        # calibrator, but strip unrelated text/model frame reports from the IPC.
        from .text_signals import TextInterestScorer
        job=read_json(item['manifestPath']);original=job.get('analysisEvidence') or {}
        transcript=json.loads(json.dumps(original.get('transcript') or {'segments':[]}))
        left=max(item['source'].get('start',0),item['moment']['start']-180)
        right=min(item['source'].get('end') or item['source'].get('duration') or item['moment']['end']+180,item['moment']['end']+180)
        cues=[c for c in transcript.get('segments',[]) if c['end']>left and c['start']<right]
        unknown=any('quality' not in cue for cue in cues)
        for cue in cues:cue.setdefault('quality',min(.5,transcript.get('quality',.5)))
        transcript['segments']=cues
        if unknown:transcript['quality']=min(.5,transcript.get('quality',.5))
        if not transcript.get('quality') and cues:transcript['quality']=sum(c['quality'] for c in cues)/len(cues)
        classified=original.get('audioEvents',{}).get('status')=='available' or any(r.get('audioEvents',{}).get('status')=='available' for r in original.get('refinement',{}).get('regions',[]))
        tracks=[]
        for track in original.get('tracks',[]):
            if track['name']=='transcript':continue
            copied={k:track[k] for k in ('name','quality','points') if k in track}
            if copied['name']=='audio' and not classified:copied['quality']=min(.45,copied.get('quality',.45))
            tracks.append(copied)
        if cues and right-left<=36000:
            tracks.append(TextInterestScorer().track(transcript,left,right))
        frames=list(original.get('audioEvents',{}).get('frames',[]))
        for region in original.get('refinement',{}).get('regions',[]):frames.extend(region.get('audioEvents',{}).get('frames',[]))
        peak=item['moment'].get('peak',(item['moment']['start']+item['moment']['end'])/2)
        selected=[frame for frame in frames if frame['start']<peak+3 and frame['end']>peak-3]
        audio_summary={name:sum(frame[name] for frame in selected)/len(selected) for name in ('laughter','excitedSpeech','speech','music','noise','silence')} if selected else None
        evidence={'tracks':tracks,'transcript':transcript,'legacyEvidenceFallback':unknown or not classified,'audioSummary':audio_summary}
        return {'item':public_item(item),'source':item['source'],'profile':item['profile'],'candidates':item['analysisCandidates'],'evidence':evidence}
    if operation == 'gallery_open':
        return public_item(item)
    category = request.get('category','unspecified')
    if request['decision'] == 'rejected' and category == 'unspecified':
        raise ValueError('Escolhe o motivo da rejeição para separar seleção de problemas técnicos.')
    store.record_analysis(item['source'],item['analysisCandidates'],item['profile'])
    label = store.record(item['source'],item['moment'],request['decision'],request.get('reason',''),category,request.get('correctedRange'))
    learning=safe_evaluate(store,item['source']);learning['boundaries']=safe_boundary_evaluate(store,item['source'])
    return {'label':label,'learning':learning,'metrics':store.metrics(item['source'])}
