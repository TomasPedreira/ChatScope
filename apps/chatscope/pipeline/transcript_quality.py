"""Conservative ASR reliability diagnostics shared by analysis and captions.

These are decoder diagnostics, not calibrated word-accuracy probabilities.
Thresholds originate in Whisper's decoding fallback; coefficients remain explicit.
"""
from dataclasses import dataclass
import math
import re
from numbers import Real

DECODE_OPTIONS={'beam_size':5,'temperature':(0.,.2,.4),'condition_on_previous_text':False,
    'compression_ratio_threshold':2.4,'log_prob_threshold':-1.,'no_speech_threshold':.6,
    'word_timestamps':True,'vad_filter':True,'vad_parameters':{'min_silence_duration_ms':500,'speech_pad_ms':200},
    'chunk_length':25,'hallucination_silence_threshold':2.}


def finite(value):return isinstance(value,Real) and not isinstance(value,bool) and math.isfinite(value)


def assess_segment(segment):
    metrics={name:getattr(segment,name,None) for name in ('avg_logprob','no_speech_prob','compression_ratio')}
    metrics={name:float(value) if finite(value) else None for name,value in metrics.items()}
    words=getattr(segment,'words',None) or []
    probabilities=[float(w.probability) for w in words if finite(getattr(w,'probability',None))]
    metrics['mean_word_probability']=sum(probabilities)/len(probabilities) if probabilities else None
    tokens=re.findall(r'\w+',segment.text.casefold())
    grams=[tuple(tokens[i:i+4]) for i in range(max(0,len(tokens)-3))]
    metrics['repeated_ngram_ratio']=1-len(set(grams))/len(grams) if grams else 0.
    available=any(finite(v) for key,v in metrics.items() if key!='repeated_ngram_ratio')
    logprob=metrics['avg_logprob'];no_speech=metrics['no_speech_prob'];compression=metrics['compression_ratio']
    rejected=(finite(no_speech) and finite(logprob) and no_speech>=.6 and logprob<=-1.) or (len(tokens)>20 and metrics['repeated_ngram_ratio']>.7)
    confidence=min([math.exp(min(0.,logprob)) if finite(logprob) else .75,
                    metrics['mean_word_probability'] if probabilities else .75])
    if finite(no_speech):confidence*=1-max(0.,min(1.,no_speech))
    if finite(compression) and compression>2.4:confidence*=max(.1,2.4/compression)
    confidence*=1-metrics['repeated_ngram_ratio']
    return {'quality':0. if rejected else max(0.,min(1.,confidence)), 'metrics':metrics,'rejected':bool(rejected),
            'source':'whisper_decoder_diagnostics' if available else 'unknown_decoder_metrics_prior',
            'accuracyProbability':False}


def segment_record(segment):
    quality=assess_segment(segment)
    words=[]
    for word in getattr(segment,'words',None) or []:
        if finite(word.start) and finite(word.end) and word.end>=word.start:
            probability=getattr(word,'probability',None)
            words.append({'start':float(word.start),'end':float(word.end),'word':word.word,'probability':float(probability) if finite(probability) and 0<=probability<=1 else None})
    return {'start':float(segment.start),'end':float(segment.end),'text':segment.text,'words':words,
            'quality':quality['quality'],'reliability':quality}


@dataclass
class DecodedSpeech:
    records:list
    language:str
    report:dict


class ReliableWhisperDecoder:
    def decode(self,model,audio_path,language=None,task='transcribe',retry_model_factory=None):
        decoded,info=model.transcribe(str(audio_path),language=language,task=task,**DECODE_OPTIONS)
        records=[segment_record(s) for s in decoded]
        retry_count=0;retry_errors=[];budget=0.
        # A cached stronger model can retry only doubtful local spans. The
        # original is replaced only if decoder reliability improves materially.
        for index,record in sorted(enumerate(records),key=lambda p:p[1]['quality']):
            if retry_count>=2 or record['quality']>=.45 or retry_model_factory is None:continue
            left=max(0.,record['start']-.5);right=record['end']+.5
            if right-left>30 or budget+right-left>45:continue
            retry_count+=1;budget+=right-left
            try:
                stronger=retry_model_factory()
                options={**DECODE_OPTIONS,'vad_filter':False,'clip_timestamps':f'{left},{right}'}
                alternatives,_=stronger.transcribe(str(audio_path),language=language or info.language,task=task,**options)
                alternatives=[segment_record(s) for s in alternatives]
                alternatives=[r for r in alternatives if r['start']>=left-.05 and r['end']<=right+.05]
                if alternatives and sum(r['quality'] for r in alternatives)/len(alternatives)>record['quality']+.10:
                    record['replacement']=alternatives
            except Exception as error:retry_errors.append(type(error).__name__)
        expanded=[r for item in records for r in item.get('replacement',[item])]
        kept=[r for r in expanded if not r['reliability']['rejected'] and r['end']>r['start'] and r['text'].strip()]
        kept.sort(key=lambda r:r['start'])
        # Retries have small context overlap; retain one transcript for each span.
        result=[]
        for record in kept:
            if result and record['start']<result[-1]['end']-.1:
                if record['end']<=result[-1]['end']:continue
                record={**record,'start':result[-1]['end']}
            result.append(record)
        seconds=sum(r['end']-r['start'] for r in result)
        quality=sum(r['quality']*(r['end']-r['start']) for r in result)/seconds if seconds else 0.
        report={'version':1,'quality':quality,'rejectedSegments':len(expanded)-len(kept),'uncertainSegments':sum(r['quality']<.45 for r in result),
                'retryCount':retry_count,'retrySeconds':budget,'retryFailures':retry_errors,'accuracyProbability':False,
                'decoding':DECODE_OPTIONS,'detail':'VAD, word timing, repetition/no-speech diagnostics and bounded cached-model retries.'}
        return DecodedSpeech(result,info.language,report)
