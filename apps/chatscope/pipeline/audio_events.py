"""Timestamped sound classes, kept separate from loudness and transcript content."""
from abc import ABC,abstractmethod
from functools import lru_cache
import csv
import math
import numpy as np

from .media_tools import resolve_ffmpeg_executable,run_media_command
from .model_assets import ModelAssetStore,ASSETS,onnx_session


class AudioEventClassifier(ABC):
    @abstractmethod
    def classify(self,waveform,sample_rate=16000):pass


@lru_cache(maxsize=1)
def yamnet_labels():
    path=ModelAssetStore().require('yamnet')/'yamnet_class_map.csv'
    with path.open(encoding='utf8',newline='') as stream:return [r['display_name'] for r in csv.DictReader(stream)]


class YamnetClassifier(AudioEventClassifier):
    def classify(self,waveform,sample_rate=16000):
        if sample_rate!=16000:raise ValueError('YAMNet exige mono a 16 kHz.')
        samples=np.asarray(waveform,dtype=np.float32)
        if samples.ndim!=1 or not np.isfinite(samples).all() or len(samples)>16000*600:raise ValueError('Áudio de classificação inválido.')
        samples=np.pad(samples,(0,max(0,15600-len(samples))))
        session=onnx_session('yamnet');labels=yamnet_labels()
        output=session.run(None,{session.get_inputs()[0].name:samples})
        scores=next((x for x in output if x.ndim==2 and x.shape[1]==521),None)
        if scores is None or not np.isfinite(scores).all():raise ValueError('Scores de classificação de áudio inválidos.')
        groups={
            'laughter':{'Laughter','Baby laughter','Giggle','Snicker','Belly laugh','Chuckle, chortle'},
            'excitedSpeech':{'Shout','Bellow','Whoop','Yell','Screaming','Cheering'},
            'speech':{'Speech','Child speech, kid speaking','Conversation','Narration, monologue','Babbling'},
            'music':{'Music','Singing','Musical instrument','Background music'},
            'noise':{'Noise','Static','White noise','Pink noise','Distortion'},'silence':{'Silence'}}
        columns={name:[i for i,label in enumerate(labels) if label in wanted] for name,wanted in groups.items()}
        duration=len(waveform)/sample_rate
        return [{'start':index*.48,'end':min(duration,index*.48+.96),
                 **{name:float(np.max(row[indices])) if indices else 0. for name,indices in columns.items()}}
                for index,row in enumerate(scores) if index*.48<duration]


def classify_media(media,start,end,origin=0,classifier=None):
    if not 0<end-start<=600:raise ValueError('Classificação de áudio limitada a 10 minutos.')
    pcm=run_media_command([resolve_ffmpeg_executable(),'-v','error','-nostdin','-ss',str(start-origin),'-i',str(media),'-t',str(end-start),'-vn','-ac','1','-ar','16000','-f','f32le','pipe:1'],timeout=max(60,end-start+30))
    waveform=np.frombuffer(pcm,dtype='<f4')
    frames=(classifier or YamnetClassifier()).classify(waveform)
    for frame in frames:frame['start']+=start;frame['end']+=start
    return {'version':1,'status':'available','provider':'yamnet_onnx','revision':ASSETS['yamnet']['revision'],'frames':frames,
            'detail':'Overlapping model event scores, not calibrated clip/humor probabilities.'}


def classified_audio_track(energy,classification):
    frames=classification['frames'];points=[]
    for point in energy:
        active=[f for f in frames if f['start']<point['end_time'] and f['end']>point['start_time']]
        if not active:points.append(point);continue
        values={name:max(f[name] for f in active) for name in ('laughter','excitedSpeech','speech','music','noise','silence')}
        event=max(values['laughter'],values['excitedSpeech'])
        suppress=max(values['music'],values['noise'],values['silence'])*(1-event)
        # Speech excitement is not inferred from RMS alone; unclassified loud
        # sounds contribute less, and overlapping laughter can survive music.
        value=min(1.,.55*event+.30*point['value']*(.25+.75*values['speech'])+.15*point['value'])*(1-.75*suppress)
        points.append({**point,'value':value})
    return {'name':'audio','quality':.85,'points':points,'provider':'energy_and_yamnet_v1'}
