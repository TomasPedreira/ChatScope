"""Explicit, inspectable text contributions; fluent sentences are not highlights."""
import math
import re

DEFAULT_TEXT_WEIGHTS={'semanticAction':.25,'semanticPayoff':.25,'semanticReaction':.35,'lexicalReaction':.15}
REACTIONS=re.compile(r'\b(?:lulw?|omegalul|lol|lmao|lmfao|kekw|pog(?:gers|champ)?|ha(?:ha)+|a(?:ha)+|k{3,})\b|[😂🤣]',re.I)


class TextInterestScorer:
    def __init__(self,weights=None):
        self.weights=DEFAULT_TEXT_WEIGHTS if weights is None else weights
        if set(self.weights)!=set(DEFAULT_TEXT_WEIGHTS) or any(type(v) not in (int,float) or not math.isfinite(v) or not 0<=v<=1 for v in self.weights.values()) or sum(self.weights.values())<=0:
            raise ValueError('Contributos de texto inválidos.')

    def track(self,transcript,start,end):
        cues=transcript.get('segments',[]);points=[];reports=[];total=sum(self.weights.values())
        for cue in cues:
            roles=(cue.get('semantic') or {}).get('roles',{})
            setup=roles.get('setup',0)
            contrast=lambda role:max(0.,min(1.,(roles.get(role,0)-setup+.05)/.45)) if roles else 0.
            raw={'semanticAction':contrast('action'),'semanticPayoff':contrast('payoff'),
                 'semanticReaction':contrast('reaction'),'lexicalReaction':float(bool(REACTIONS.search(cue['text'])))}
            quality=cue.get('quality',transcript.get('quality',0))
            contributions={name:{'raw':value,'weight':self.weights[name]/total,'contribution':value*self.weights[name]/total} for name,value in raw.items()}
            value=sum(v['contribution'] for v in contributions.values())*quality
            reports.append({'start':cue['start'],'end':cue['end'],'quality':quality,'qualitySource':(cue.get('reliability') or {}).get('source','source_prior'),'value':value,'contributions':contributions})
        for second in range(int(math.floor(start)),int(math.ceil(end))):
            active=[r for r in reports if r['start']<second+1 and r['end']>second]
            points.append({'start_time':max(start,second),'end_time':min(end,second+1),'value':max((r['value'] for r in active),default=0.)})
        return {'name':'transcript','quality':transcript.get('quality',0.),'points':points,
                'features':{'version':2,'weights':self.weights,'segments':[r for r in reports if r['value']>0][:160],
                            'removedBonuses':['speech_presence','question_mark','sentence_punctuation','word_diversity','discourse_marker'],
                            'detail':'Experimental semantic/lexical contributions scaled by ASR reliability; not optimal fitted humor weights.'}}
