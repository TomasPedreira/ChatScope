"""Original-language analysis transcripts: public YouTube captions, then cached local Whisper."""
from abc import ABC, abstractmethod
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlparse
import hashlib
import html
import json
import math
import re

from .job_storage import write_json_atomically
from .media_tools import resolve_ffmpeg_executable, run_media_command
from .transcript_quality import ReliableWhisperDecoder


def normalize_segments(items, start, end):
    result = []
    if not isinstance(items, list) or len(items) > 20000:
        raise ValueError("Transcrição demasiado extensa ou inválida.")
    for item in items:
        left, right = item.get("start"), item.get("end")
        if any(type(t) not in (int, float) or not math.isfinite(t) for t in (left, right)) or right <= left:
            raise ValueError("Timestamp de transcrição inválido.")
        text = html.unescape(re.sub(r"<[^>]*>", "", str(item.get("text", ""))))
        text = " ".join(text.split())[:10000]
        if not text or right <= start or left >= end:
            continue
        cue = {"start": max(start, left), "end": min(end, right), "text": text}
        for key in ('quality','reliability','words'):
            if key in item:cue[key]=item[key]
        if result and result[-1]["text"] == text and cue["start"] <= result[-1]["end"] + 0.1:
            result[-1]["end"] = max(result[-1]["end"], cue["end"])
        else:
            result.append(cue)
    return sorted(result, key=lambda cue: (cue["start"], cue["end"]))


def parse_json3(payload, start, end):
    items = []
    for event in payload.get("events", []):
        if not event.get("segs") or "tStartMs" not in event or not event.get("dDurationMs"):
            continue
        left = event["tStartMs"] / 1000
        items.append({"start": left, "end": left + event["dDurationMs"] / 1000,
                      "text": "".join(segment.get("utf8", "") for segment in event["segs"])})
    return normalize_segments(items, start, end)


class TranscriptProvider(ABC):
    @abstractmethod
    def collect(self, adapter, metadata, start, end, folder, local_media, media_origin, options):
        """Return original-language source-timed text; never translate analysis input."""


class YouTubeCaptionProvider(TranscriptProvider):
    def collect(self, adapter, metadata, start, end, folder, local_media, media_origin, options):
        if getattr(adapter, "provider", None) != "youtube" or metadata.get("is_live"):
            return None
        language = metadata.get("language") or ""
        for field, quality in (("subtitles", 0.95), ("automatic_captions", 0.75)):
            languages = metadata.get(field) or {}
            # Avoid translated copies of the same speech and count one text source only.
            keys = sorted(languages, key=lambda code: (code not in (language, language + "-orig"), not code.endswith("-orig"), code))
            for code in keys:
                if language and code.split("-")[0] != language.split("-")[0]:
                    continue
                tracks = [track for track in languages[code] if track.get("ext") == "json3" and "tlang=" not in track.get("url", "")]
                for track in tracks[:1]:
                    parsed = urlparse(track.get("url", ""))
                    if parsed.scheme != "https" or parsed.hostname not in ("www.youtube.com", "youtube.com", "m.youtube.com") or parsed.username or parsed.password:
                        continue
                    from yt_dlp import YoutubeDL
                    with YoutubeDL(adapter.options(metadata=True)) as client:
                        response = client.urlopen(track["url"])
                        try:
                            payload = response.read(8 * 1024 * 1024 + 1)
                        finally:
                            response.close()
                    if len(payload) > 8 * 1024 * 1024:
                        raise ValueError("Legendas excedem 8 MB.")
                    segments = parse_json3(json.loads(payload), start, end)
                    if segments:
                        for segment in segments:
                            segment['quality']=quality
                            segment['reliability']={'quality':quality,'source':'provider_prior_not_measured_accuracy','accuracyProbability':False}
                        return {"status": "available", "provider": "youtube_" + field, "language": code,
                                "quality": quality, "segments": segments, "task": "transcribe"}
        return None


@lru_cache(maxsize=2)
def cached_analysis_model(name):
    from faster_whisper import WhisperModel
    # Analysis never downloads a model or calls a paid API implicitly.
    return WhisperModel(name, device="cpu", compute_type="int8", cpu_threads=4, local_files_only=True)


class WhisperTranscriptProvider(TranscriptProvider):
    def collect(self, adapter, metadata, start, end, folder, local_media, media_origin, options):
        if end - start > 600:
            return None
        model = cached_analysis_model(options.get("transcriptModel", "small"))
        if local_media is None:
            local_media, media_origin = adapter.acquire(start, end, Path(folder) / "transcript-master")
        audio = Path(folder) / "analysis-audio.wav"
        run_media_command([resolve_ffmpeg_executable(), "-v", "error", "-nostdin", "-y", "-ss", str(start - media_origin),
                           "-i", str(local_media), "-t", str(end - start), "-vn", "-ac", "1", "-ar", "16000", str(audio)], timeout=max(60, end-start+30))
        decoded=ReliableWhisperDecoder().decode(model,audio,task='transcribe',
            retry_model_factory=(lambda:cached_analysis_model('medium')) if options.get('transcriptModel','small') in ('tiny','base','small') else None)
        records=[]
        for item in decoded.records:
            records.append({**item,'start':start+item['start'],'end':start+item['end'],
                'words':[{**w,'start':start+w['start'],'end':start+w['end']} for w in item['words']]})
        segments=normalize_segments(records,start,end)
        return {"status": "available" if segments else "no_speech", "provider": "local_whisper", "model": options.get("transcriptModel", "small"),
                "language": decoded.language, "quality": decoded.report['quality'], "qualityReport":decoded.report, "task": "transcribe", "segments": segments}


class TranscriptService:
    def __init__(self, providers=None):
        self.providers = providers if providers is not None else (YouTubeCaptionProvider(), WhisperTranscriptProvider())

    def acquire(self, adapter, metadata, start, end, folder, local_media, media_origin, options):
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        identity = {"sourceId": str(metadata["id"]), "duration": metadata.get("duration"), "url": getattr(adapter, "url", str(getattr(adapter, "path", ""))),
                    "start": start, "end": end, "model": options.get("transcriptModel", "small"), "version": 2}
        local_path = getattr(adapter, "path", None)
        if local_path is not None:
            identity["localMtimeNs"] = local_path.stat().st_mtime_ns
            identity["localBytes"] = local_path.stat().st_size
        key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        cache = folder.parent.parent / "transcripts" / (key + ".json")
        if not metadata.get("is_live") and cache.is_file():
            try:
                cached = json.loads(cache.read_text(encoding="utf-8"))
                if cached.get("identity") == identity:
                    cached["segments"] = normalize_segments(cached["segments"], start, end)
                    return {**cached, "cacheHit": True}
            except (ValueError, KeyError, OSError):
                pass
        failures = []
        for provider in self.providers:
            try:
                result = provider.collect(adapter, metadata, start, end, folder, local_media, media_origin, options)
                if result and result.get("segments"):
                    result.update(identity=identity, cacheHit=False)
                    if not metadata.get("is_live"):
                        write_json_atomically(cache, result)
                    write_json_atomically(folder / "transcript.json", result)
                    return result
            except Exception as error:
                failures.append(type(error).__name__)
        return {"status": "unavailable", "segments": [], "quality": 0.0, "failures": failures,
                "detail": "Sem legendas públicas utilizáveis ou modelo Whisper local disponível; restante análise preservada."}
