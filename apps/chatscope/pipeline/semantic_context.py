"""Cached multilingual sentence embeddings for topic continuity and event roles.

Similarity to role descriptions is an explainable semantic feature, not a
supervised humor/entailment classifier. It never makes text an independent vote.
"""
from abc import ABC,abstractmethod
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import json
import math
import re
import sqlite3
import numpy as np

from .model_assets import ASSETS,ModelAssetStore,onnx_session

ROLE_DESCRIPTIONS={
    'setup':['Someone explains the situation and introduces the people or problem.','Alguém explica a situação e apresenta as pessoas ou o problema.'],
    'action':['Someone does something unexpected or makes a surprising mistake.','Alguém faz algo inesperado ou comete um erro surpreendente.'],
    'payoff':['An answer or outcome resolves what happened in a surprising way.','Uma resposta ou um desfecho resolve o que aconteceu de forma surpreendente.'],
    'reaction':['People laugh or react with disbelief to something that just happened.','As pessoas riem ou reagem com surpresa ao que acabou de acontecer.']}


class SentenceEncoder(ABC):
    @abstractmethod
    def encode(self,texts):pass


class OnnxSentenceEncoder(SentenceEncoder):
    def __init__(self):
        from tokenizers import Tokenizer
        self.session=onnx_session('multilingual-context')
        self.tokenizer=Tokenizer.from_file(str(ModelAssetStore().require('multilingual-context')/'tokenizer.json'))
        self.tokenizer.enable_truncation(max_length=128)
        self.tokenizer.enable_padding(pad_id=1,pad_token='<pad>')

    def encode(self,texts):
        result=[]
        for offset in range(0,len(texts),16):
            encoded=self.tokenizer.encode_batch(texts[offset:offset+16])
            inputs={'input_ids':np.array([e.ids for e in encoded],dtype=np.int64),
                'attention_mask':np.array([e.attention_mask for e in encoded],dtype=np.int64),
                'token_type_ids':np.zeros((len(encoded),len(encoded[0].ids)),dtype=np.int64)}
            inputs={entry.name:inputs[entry.name] for entry in self.session.get_inputs()}
            output=self.session.run(None,inputs)[0]
            if output.ndim==3:
                mask=np.array([e.attention_mask for e in encoded],dtype=np.float32)[...,None]
                output=(output*mask).sum(axis=1)/np.maximum(mask.sum(axis=1),1)
            output=output/np.maximum(np.linalg.norm(output,axis=1,keepdims=True),1e-8)
            if not np.isfinite(output).all():raise ValueError('Embeddings semânticos inválidos.')
            result.extend(output.astype(np.float32))
        return result


class CachedSentenceEncoder(SentenceEncoder):
    def __init__(self,root,encoder_factory=OnnxSentenceEncoder):
        self.path=Path(root)/'semantic-embeddings.sqlite3';self.path.parent.mkdir(parents=True,exist_ok=True)
        self.factory=encoder_factory;self.encoder=None
        with closing(sqlite3.connect(self.path,timeout=15)) as db:
            db.execute('CREATE TABLE IF NOT EXISTS embeddings (id TEXT PRIMARY KEY, dimension INTEGER NOT NULL, vector BLOB NOT NULL)');db.commit()

    def encode(self,texts):
        keys=[sha256((ASSETS['multilingual-context']['revision']+':'+text).encode()).hexdigest() for text in texts]
        with closing(sqlite3.connect(self.path,timeout=15)) as db:
            existing={key:np.frombuffer(row[1],dtype='<f4').copy() for key in set(keys)
                      if (row:=db.execute('SELECT dimension,vector FROM embeddings WHERE id=?',(key,)).fetchone()) and len(row[1])==row[0]*4}
            missing=list(dict.fromkeys(key for key in keys if key not in existing))
            if missing:
                if self.encoder is None:self.encoder=self.factory()
                source={key:text for key,text in zip(keys,texts)}
                vectors=self.encoder.encode([source[key] for key in missing])
                for key,vector in zip(missing,vectors):
                    existing[key]=vector;db.execute('INSERT OR REPLACE INTO embeddings VALUES (?,?,?)',(key,len(vector),vector.astype('<f4').tobytes()))
                db.commit()
        return [existing[key] for key in keys]


def prospect_windows(tracks,start,end):
    anchors=[]
    for track in tracks:
        if track['name']=='transcript':continue
        points=track['points']
        if not points:continue
        values=[p['value'] for p in points];mean=sum(values)/len(values)
        deviation=math.sqrt(sum((v-mean)**2 for v in values)/len(values))
        if deviation<1e-6:continue
        for index,point in enumerate(points):
            if point['value']>=mean+deviation and (index==0 or point['value']>values[index-1]) and (index+1==len(values) or point['value']>=values[index+1]):
                center=(point['start_time']+point['end_time'])/2
                anchors.append((max(start,center-45),min(end,center+60)))
    return anchors


class SemanticContextAnalyzer:
    def __init__(self,encoder):self.encoder=encoder

    def analyze(self,transcript,windows):
        cues=transcript.get('segments',[])
        selected=[(i,c) for i,c in enumerate(cues) if c.get('quality',transcript.get('quality',0))>=.4 and any(c['end']>s and c['start']<e for s,e in windows)]
        # Bound local inference. Cached transcripts outside candidate windows are
        # retained, but do not trigger embedding calls over a multi-hour video.
        selected=selected[:160]
        if not selected:return {'version':1,'status':'no_reliable_candidate_text','segments':[],'semanticModel':False}
        descriptions=[text for texts in ROLE_DESCRIPTIONS.values() for text in texts]
        vectors=self.encoder.encode([c['text'] for _,c in selected]+descriptions)
        prototypes={name:np.mean(vectors[len(selected)+i*2:len(selected)+i*2+2],axis=0) for i,name in enumerate(ROLE_DESCRIPTIONS)}
        prototypes={name:vector/max(np.linalg.norm(vector),1e-8) for name,vector in prototypes.items()}
        segments=[]
        for offset,(index,cue) in enumerate(selected):
            vector=vectors[offset]
            roles={name:float(np.clip((np.dot(vector,p)-.20)/.60,0,1)) for name,p in prototypes.items()}
            # Low semantic similarity alone never splits a reply. Rust combines
            # continuity with pause/topic evidence and minimum-context policy.
            previous=float(np.dot(vector,vectors[offset-1])) if offset and index==selected[offset-1][0]+1 else None
            following=float(np.dot(vector,vectors[offset+1])) if offset+1<len(selected) and index==selected[offset+1][0]-1 else None
            segments.append({'index':index,'start':cue['start'],'end':cue['end'],'roles':roles,'previousSimilarity':previous,
                'nextSimilarity':following,'topicShift':max(0.,(.45-previous)/.45) if previous is not None else 0.,
                'quality':cue.get('quality',transcript.get('quality',0))})
        return {'version':1,'status':'available','provider':'multilingual_minilm_onnx','revision':ASSETS['multilingual-context']['revision'],
            'semanticModel':True,'segments':segments,'candidateWindowCount':len(windows),'analyzedSegments':len(segments),
            'detail':'Embedding continuity and role-description similarity; not validated humor or causal understanding.'}
