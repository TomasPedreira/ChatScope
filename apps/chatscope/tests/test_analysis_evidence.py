import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from pipeline.analysis_evidence import chat_track, enrich_analysis, transcript_track
from pipeline.chat_models import ChatMessage, ChatTimeline
from pipeline.transcript_providers import TranscriptService, WhisperTranscriptProvider, YouTubeCaptionProvider, normalize_segments, parse_json3
from pipeline.source_analysis import analyze_media_request


class TranscriptEvidenceTests(unittest.TestCase):
    def test_caption_transcription_uses_chunks_that_fit_word_alignment(self):
        from pipeline.speech_transcriber import WhisperTranscriber
        from pipeline.caption_models import CaptionProfile
        calls = []
        def transcribe(path, **options):
            calls.append(options)
            return iter([]), SimpleNamespace(language='en')
        with patch('pipeline.speech_transcriber.load_whisper_model', return_value=SimpleNamespace(transcribe=transcribe)):
            WhisperTranscriber().transcribe('speech.wav', CaptionProfile.from_dict({'sourceLanguage':'en','targetLanguage':'en'}))
        self.assertLess(calls[0]['chunk_length'], 29.5)
        self.assertEqual(calls[0]['task'], 'transcribe')
        self.assertTrue(calls[0]['word_timestamps'])

    def test_long_vad_caption_uses_actual_word_times_without_changing_text(self):
        from pipeline.speech_transcriber import split_caption_segment
        segment=SimpleNamespace(start=0,end=60,text='A complete sentence.',words=[
            SimpleNamespace(start=1,end=2,word=' A'),
            SimpleNamespace(start=30,end=31,word=' complete'),
            SimpleNamespace(start=56,end=57,word=' sentence.'),
        ])
        cues=split_caption_segment(segment)
        self.assertEqual([(cue.start_seconds,cue.end_seconds) for cue in cues],[(1,2),(30,31),(56,57)])
        self.assertEqual(' '.join(cue.text for cue in cues),segment.text)

    def test_metadata_keeps_player_responses_for_caption_discovery(self):
        from pipeline.media_sources import YtDlpSource
        options = YtDlpSource('https://www.youtube.com/watch?v=ej-1Ji2YQHI', 'youtube').options(metadata=True)
        self.assertNotIn('configs', options.get('extractor_args', {}).get('youtube', {}).get('player_skip', []))

    def test_caption_timestamps_clipping_duplicates_and_validation(self):
        value = parse_json3({"events": [
            {"tStartMs": 8000, "dDurationMs": 4000, "segs": [{"utf8": "Olá &amp; adeus."}]},
            {"tStartMs": 10000, "dDurationMs": 4000, "segs": [{"utf8": "Olá &amp; adeus."}]},
            {"tStartMs": 20000, "dDurationMs": 1000, "segs": [{"utf8": "Fora."}]},
        ]}, 10, 15)
        self.assertEqual(value, [{"start": 10, "end": 14, "text": "Olá & adeus."}])
        with self.assertRaises(ValueError):
            normalize_segments([{"start": float("nan"), "end": 2, "text": "bad"}], 0, 3)

    def test_youtube_prefers_original_manual_captions(self):
        calls = []
        class Client:
            def __init__(self, options): pass
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def urlopen(self, url):
                calls.append(url)
                return io.BytesIO(json.dumps({"events": [{"tStartMs": 0, "dDurationMs": 5000, "segs": [{"utf8": "A complete sentence."}]}]}).encode())
        metadata = {"language": "en", "subtitles": {"en": [{"ext": "json3", "url": "https://www.youtube.com/api/timedtext?manual=1"}]},
                    "automatic_captions": {"en": [{"ext": "json3", "url": "https://www.youtube.com/api/timedtext?auto=1"}]}}
        with patch("yt_dlp.YoutubeDL", Client):
            result = YouTubeCaptionProvider().collect(SimpleNamespace(provider="youtube", options=lambda **_: {}), metadata, 0, 10, None, None, 0, {})
        self.assertEqual(result["provider"], "youtube_subtitles")
        self.assertEqual(len(calls), 1)
        self.assertIn("manual=1", calls[0])

    def test_whisper_analysis_keeps_original_language_and_absolute_clock(self):
        model = SimpleNamespace(transcribe=lambda path, **kwargs: ([SimpleNamespace(start=1, end=3, text="Frase portuguesa.")], SimpleNamespace(language="pt")))
        with TemporaryDirectory() as folder, patch("pipeline.transcript_providers.cached_analysis_model", return_value=model), patch("pipeline.transcript_providers.run_media_command"):
            result = WhisperTranscriptProvider().collect(None, {}, 100, 110, folder, "local.mp4", 100, {})
        self.assertEqual(result["language"], "pt")
        self.assertEqual(result["task"], "transcribe")
        self.assertEqual(result["segments"][0]["start"], 101)

    def test_cached_transcript_reused_and_failure_does_not_poison_cache(self):
        class Missing:
            def collect(self, *args): raise OSError("unavailable")
        provider = SimpleNamespace(collect=lambda *args: {"segments": [{"start": 2, "end": 6, "text": "Context and ending."}], "provider": "fixture", "quality": .9, "status": "available"})
        adapter = SimpleNamespace(url="https://www.youtube.com/watch?v=YE7VzlLtp-4")
        with TemporaryDirectory() as folder:
            path = Path(folder) / "cache" / "job1" / "evidence"
            first = TranscriptService([Missing(), provider]).acquire(adapter, {"id": "video", "duration": 20}, 0, 10, path, None, 0, {})
            second = TranscriptService([Missing()]).acquire(adapter, {"id": "video", "duration": 20}, 0, 10, path, None, 0, {})
            changed = TranscriptService([Missing()]).acquire(adapter, {"id": "different", "duration": 20}, 0, 10, path, None, 0, {})
            self.assertFalse(first["cacheHit"])
            self.assertTrue(second["cacheHit"])
            self.assertEqual(changed["status"], "unavailable")


class EvidenceCollectionTests(unittest.TestCase):
    def test_chat_diversity_and_text_independent_from_audio(self):
        messages = [ChatMessage(str(i), 5, "same", "KEKW") for i in range(10)]
        timeline = ChatTimeline("kick", "source", "source", messages)
        self.assertEqual(max(p["value"] for p in chat_track(timeline, 0, 10)["points"]), 0)
        timeline.messages.append(ChatMessage("other", 5, "different", "LOL"))
        self.assertGreater(max(p["value"] for p in chat_track(timeline, 0, 10)["points"]), .5)
        text = {"quality": .9, "segments": [{"start": 1, "end": 4, "text": "Why did you do that?"}, {"start": 4, "end": 9, "text": "Because I thought it was funny!"}]}
        signal = transcript_track(text, 0, 12)
        self.assertEqual(max(p['value'] for p in signal['points']),0,'Question/answer structure alone is not evidence of humor.')
        self.assertIn('question_mark',signal['features']['removedBonuses'])

    def test_analysis_combines_text_and_chat_without_reconstructed_overlay(self):
        with TemporaryDirectory() as folder:
            source = {"kind": "youtube", "id": "video", "url": "https://www.youtube.com/watch?v=YE7VzlLtp-4", "start": 0, "end": 20}
            analysis = {"signal": "youtube_heatmap", "points": [{"start_time": 0, "end_time": 20, "value": .8}], "localMedia": None}
            adapter = SimpleNamespace(acquire=lambda *args: (Path(folder)/"master.mp4", 0))
            timeline = ChatTimeline("youtube", "video", "source", [ChatMessage("a",5,"a","LOL"),ChatMessage("b",5,"b","KEKW")])
            transcript = {"status":"available","quality":.9,"segments":[{"start":2,"end":8,"text":"Why? Because it is funny!"}]}
            with patch("pipeline.analysis_evidence.extract_audio_energy_signal", return_value=[]), patch("pipeline.analysis_evidence.TranscriptService.acquire", return_value=transcript), patch("pipeline.analysis_evidence.ChatService.acquire", return_value=(timeline,{})):
                enrich_analysis({"root":folder,"id":"job","clipProfile":{}}, adapter, {"id":"video"}, source, analysis)
            self.assertEqual({track["name"] for track in analysis["evidence"]["tracks"]}, {"heatmap","audio","transcript","chat"})
            self.assertEqual(analysis["evidence"]["chat"]["appearance"], "analysis_only")
            self.assertNotIn("localChat", analysis)
            self.assertTrue(analysis["localMedia"].endswith("master.mp4"))

    def test_disabled_fusion_does_not_acquire_anything(self):
        adapter = SimpleNamespace(acquire=lambda *args: self.fail("unexpected download"))
        result = {}
        enrich_analysis({"clipProfile":{"fusion":{"enabled":False}}}, adapter, {}, {}, result)
        self.assertEqual(result, {})

    def test_long_video_without_heatmap_uses_public_text_without_media_download(self):
        metadata={"id":"video","duration":1800,"title":"fixture","heatmap":None}
        adapter=SimpleNamespace(metadata=lambda:metadata,acquire=lambda *args:self.fail("unexpected full-video download"))
        transcript={"status":"available","quality":.9,"segments":[{"start":100,"end":107,"text":"Why did that happen?"},{"start":107,"end":115,"text":"Because he never saw it coming!"}]}
        with TemporaryDirectory() as folder, patch("pipeline.source_analysis.MediaSourceRegistry.resolve",return_value=("youtube",adapter)), patch("pipeline.source_analysis.TranscriptService.acquire",return_value=transcript):
            result=analyze_media_request({"url":"https://www.youtube.com/watch?v=YE7VzlLtp-4","root":folder,"id":"long-text","clipProfile":{"duration":30,"beforePeak":20},"start":0,"end":1800})
        self.assertEqual(result["analysis"]["signal"],"transcript")
        self.assertEqual(result["analysis"]["evidence"]["tracks"][0]["name"],"transcript")

    def test_long_video_without_any_available_signal_keeps_bounded_acquisition(self):
        metadata={"id":"video","duration":1800,"heatmap":None}
        adapter=SimpleNamespace(metadata=lambda:metadata,acquire=lambda *args:self.fail("unexpected download"))
        with TemporaryDirectory() as folder, patch("pipeline.source_analysis.MediaSourceRegistry.resolve",return_value=("youtube",adapter)), patch("pipeline.source_analysis.TranscriptService.acquire",return_value={"status":"unavailable","segments":[]}):
            with self.assertRaisesRegex(ValueError,"10 minutos"):
                analyze_media_request({"url":"https://www.youtube.com/watch?v=YE7VzlLtp-4","root":folder,"id":"bounded","clipProfile":{"duration":30,"beforePeak":20},"start":0,"end":1800})


if __name__ == "__main__": unittest.main()
