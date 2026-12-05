from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
import numpy as np

from pipeline.transcript_quality import assess_segment,ReliableWhisperDecoder,segment_record
from pipeline.audio_events import classified_audio_track
from pipeline.semantic_context import CachedSentenceEncoder
from pipeline.text_signals import TextInterestScorer


def segment(text='Real spoken words.',quality=-.1,no_speech=.01):
    return SimpleNamespace(start=1.,end=4.,text=text,avg_logprob=quality,no_speech_prob=no_speech,compression_ratio=1.1,
        words=[SimpleNamespace(start=1.,end=2.,word=' Real',probability=.9)])


class MultimodalSignalTests(unittest.TestCase):
    def test_native_numpy_word_timestamps_and_confidences_remain_json_serializable(self):
        value=segment();value.words=[SimpleNamespace(start=np.float64(1),end=np.float64(2),word=' Real',probability=np.float32(.9))]
        value.avg_logprob=np.float32(-.1)
        record=segment_record(value)
        import json
        encoded=json.dumps(record,allow_nan=False)
        self.assertEqual(len(record['words']),1)
        self.assertEqual(record['words'][0]['start'],1.)
        self.assertIn('whisper_decoder_diagnostics',encoded)
    def test_silence_hallucination_rejected_and_uncertain_speech_downweighted(self):
        good=assess_segment(segment())
        doubtful=assess_segment(segment(quality=-1.1,no_speech=.2))
        invented=assess_segment(segment(quality=-1.4,no_speech=.9))
        self.assertGreater(good['quality'],doubtful['quality'])
        self.assertTrue(invented['rejected'])
        self.assertFalse(good['accuracyProbability'])

    def test_bounded_stronger_model_retry_retains_language_and_word_times(self):
        calls=[]
        first=SimpleNamespace(transcribe=lambda *a,**kw:([segment('Uncertain text.',-1.1,.1)],SimpleNamespace(language='pt')))
        def transcribe(*args,**kwargs):
            calls.append(kwargs)
            return [segment('Palavras corrigidas.',-.1,.01)],SimpleNamespace(language='pt')
        result=ReliableWhisperDecoder().decode(first,'fixture.wav',task='transcribe',retry_model_factory=lambda:SimpleNamespace(transcribe=transcribe))
        self.assertEqual(result.records[0]['text'],'Palavras corrigidas.')
        self.assertEqual(result.language,'pt')
        self.assertEqual(calls[0]['language'],'pt')
        self.assertIn('clip_timestamps',calls[0])
        self.assertEqual(result.records[0]['words'][0]['start'],1.)
        self.assertLessEqual(result.report['retrySeconds'],45)

    def test_same_loudness_scores_laughter_above_music_and_noise(self):
        energy=[{'start_time':0.,'end_time':1.,'value':.9}]
        base={'start':0.,'end':1.,'laughter':0.,'excitedSpeech':0.,'speech':0.,'music':0.,'noise':0.,'silence':0.}
        laughter=classified_audio_track(energy,{'frames':[{**base,'laughter':.9,'speech':.4}]})
        music=classified_audio_track(energy,{'frames':[{**base,'music':.95}]})
        noise=classified_audio_track(energy,{'frames':[{**base,'noise':.95}]})
        self.assertGreater(laughter['points'][0]['value'],music['points'][0]['value']*3)
        self.assertGreater(laughter['points'][0]['value'],noise['points'][0]['value']*3)

    def test_semantic_embeddings_cache_survives_another_encoder_instance(self):
        calls=[]
        class Encoder:
            def encode(self,texts):
                calls.append(texts)
                return [np.array([len(t),1],dtype=np.float32) for t in texts]
        with TemporaryDirectory() as folder:
            first=CachedSentenceEncoder(folder,Encoder).encode(['same','same','different'])
            second=CachedSentenceEncoder(folder,lambda:self.fail('Unexpected inference')).encode(['different','same'])
            self.assertEqual(len(calls),1);self.assertEqual(len(calls[0]),2)
            self.assertTrue(np.array_equal(first[0],second[1]))

    def test_text_punctuation_is_not_interest_and_contributions_are_inspectable(self):
        scorer=TextInterestScorer()
        ordinary=scorer.track({'quality':.9,'segments':[{'start':0,'end':4,'text':'Why? Because it is the answer.'}]},0,5)
        self.assertEqual(max(p['value'] for p in ordinary['points']),0)
        cue={'start':0,'end':4,'text':'LOL that was unexpected!','quality':.9,
             'semantic':{'roles':{'setup':0.,'action':1.,'payoff':1.,'reaction':1.}}}
        strong=scorer.track({'quality':.9,'segments':[cue]},0,5)
        doubtful=scorer.track({'quality':.1,'segments':[{**cue,'quality':.1}]},0,5)
        self.assertGreater(max(p['value'] for p in strong['points']),max(p['value'] for p in doubtful['points'])*5)
        row=strong['features']['segments'][0]
        self.assertAlmostEqual(sum(c['contribution'] for c in row['contributions'].values())*row['quality'],row['value'])
