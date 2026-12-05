"""Collect independent analysis evidence; original chat rendering stays separate."""
from collections import defaultdict
from pathlib import Path
import math
import re

from .audio_signals import extract_audio_energy_signal
from .chat_models import ChatProfile
from .chat_service import ChatAcquisition, ChatService
from .job_storage import write_json_atomically
from .transcript_providers import TranscriptService
from .text_signals import TextInterestScorer

REACTIONS = re.compile(r"\b(?:lulw?|omegalul|lol|lmao|lmfao|kekw|pog(?:gers|champ)?|ha(?:ha)+|a(?:ha)+|k{3,})\b|[😂🤣]", re.I)


def chat_track(timeline, start, end):
    buckets = defaultdict(list)
    for message in timeline.messages:
        if start <= message.offset < end:
            buckets[int(math.floor(message.offset))].append(message)
    points = []
    for second in range(int(math.floor(start)), int(math.ceil(end))):
        messages = buckets.get(second, [])
        users = len({m.user.casefold() for m in messages})
        reactions = sum(bool(REACTIONS.search(m.text)) for m in messages)
        # Multiple participants + reaction ratio. Raw values are calibrated later in Rust.
        activity = min(1.0, math.log1p(len(messages)) / math.log(21))
        diversity = min(1.0, users / 5)
        ratio = reactions / len(messages) if messages else 0
        value = (0.45 * activity + 0.35 * ratio + 0.20 * diversity) if users >= 2 else 0.0
        points.append({"start_time": max(start, second), "end_time": min(end, second + 1), "value": value})
    return {"name": "chat", "quality": 0.65 if timeline.status == "partial" else 0.9, "points": points}


def transcript_track(transcript, start, end):
    return TextInterestScorer().track(transcript,start,end)


def enrich_analysis(request, adapter, metadata, source, analysis, live_chat=None, existing_transcript=None):
    options = request["clipProfile"].get("fusion", {})
    if options.get("enabled", True) is False:
        return
    start, end = source["start"], source["end"]
    folder = Path(request["root"]) / "cache" / request["id"] / "evidence"
    folder.mkdir(parents=True, exist_ok=True)
    tracks = []
    if analysis["signal"] == "youtube_heatmap" and analysis["points"]:
        tracks.append({"name": "heatmap", "points": analysis["points"], "quality": 0.9})
    elif analysis["points"]:
        tracks.append({"name": "audio", "points": analysis["points"], "quality": 0.8})
    statuses = {}
    local_media = analysis.get("localMedia")
    origin = analysis.get("mediaOrigin", 0)
    # Bound expensive media acquisition. Full-video public captions/heatmaps remain cheap.
    if options.get("audio", True) and end-start <= 600 and not any(t["name"] == "audio" for t in tracks):
        try:
            if local_media is None:
                local_media, origin = adapter.acquire(start, end, folder / "master")
            audio = extract_audio_energy_signal(local_media, start, end, origin)
            tracks.append({"name": "audio", "points": audio, "quality": 0.8})
            statuses["audio"] = "available"
        except Exception as error:
            statuses["audio"] = "unavailable:" + type(error).__name__
    if existing_transcript is not None:
        transcript = existing_transcript
    elif options.get("transcript", True):
        transcript = TranscriptService().acquire(adapter, metadata, start, end, folder, local_media, origin, options)
    else:
        transcript = {"status": "disabled", "segments": [], "quality": 0}
    chat_metadata = {"status": "disabled" if not options.get("chat", True) else "unavailable"}
    if options.get("chat", True) and source["kind"] != "local" and end-start <= 600:
        timeline = live_chat
        if timeline is None and not metadata.get("is_live"):
            timeline, chat_metadata = ChatService().acquire(source, start, end, folder / "chat", ChatProfile(enabled=True))
        if timeline is not None and timeline.messages:
            tracks.append(chat_track(timeline, start, end))
            chat_metadata = {"status": timeline.status, "provider": timeline.provider, "messageCount": len(timeline.messages), "appearance": "analysis_only"}
    elif options.get("chat", True) and end-start > 600:
        chat_metadata = {"status": "bounded_interval_required", "maximumSeconds": 600}
    audio_events={'status':'disabled' if not options.get('audioClassification',True) else 'unavailable'}
    if options.get('audioClassification',True) and local_media is not None and end-start<=600:
        audio=next((t for t in tracks if t['name']=='audio'),None)
        if audio and audio['points']:
            try:
                from .audio_events import classify_media,classified_audio_track
                audio_events=classify_media(local_media,start,end,origin)
                replacement=classified_audio_track(audio['points'],audio_events)
                replacement['energyPoints']=audio['points']
                tracks[tracks.index(audio)]=replacement
            except Exception as error:
                audio_events={'status':'unavailable','detail':str(error)[:350]}
                audio['quality']=.45;audio['provider']='unclassified_energy_fallback'
    semantic={'status':'disabled' if not options.get('semanticContext',True) else 'unavailable','semanticModel':False}
    if options.get('semanticContext',True) and transcript.get('segments'):
        try:
            from .semantic_context import CachedSentenceEncoder,SemanticContextAnalyzer,prospect_windows
            windows=prospect_windows(tracks,start,end)
            semantic=SemanticContextAnalyzer(CachedSentenceEncoder(Path(request['root'])/'cache')).analyze(transcript,windows)
            for segment in semantic.get('segments',[]):transcript['segments'][segment['index']]['semantic']=segment
        except Exception as error:semantic={'status':'unavailable','semanticModel':False,'detail':str(error)[:350]}
    if transcript.get('segments') and end-start<=36000:
        tracks.append(TextInterestScorer(options.get('textFeatureWeights')).track(transcript,start,end))
    evidence = {"version": 1, "tracks": tracks, "transcript": transcript, "chat": chat_metadata,
                'audioEvents':audio_events,'semanticContext':semantic,
                "acquisition": statuses, "textAnalyzer": "semantic_contributions_v2", "semanticModel": semantic.get('semanticModel',False),
                "boundedAcquisitionSeconds": 600}
    analysis["evidence"] = evidence
    if local_media is not None:
        analysis["localMedia"], analysis["mediaOrigin"] = str(Path(local_media).resolve()), origin
    write_json_atomically(folder / "evidence.json", evidence)


def start_live_chat(request, source, provider, folder):
    if not request["clipProfile"].get("fusion", {}).get("enabled", True) or not request["clipProfile"].get("fusion", {}).get("chat", True):
        return None
    try:
        return ChatAcquisition(source, provider, 0, request.get("captureSeconds", 120), folder, live=True).start()
    except Exception:
        return None
