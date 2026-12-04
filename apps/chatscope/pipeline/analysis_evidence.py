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
    cues = transcript.get("segments", [])
    points = []
    for second in range(int(math.floor(start)), int(math.ceil(end))):
        active = [cue for cue in cues if cue["start"] < second+1 and cue["end"] > second]
        if not active:
            value = 0.0
        else:
            text = " ".join(cue["text"] for cue in active)
            words = re.findall(r"\w+", text.casefold())
            complete = text.rstrip().endswith((".", "!", "?", "…"))
            question = "?" in text
            response = any(cue["text"].rstrip().endswith("?") and 0 <= second-cue["end"] <= 12 for cue in cues)
            reaction = bool(REACTIONS.search(text))
            discourse = bool(re.search(r"\b(?:but|actually|because|suddenly|wait|why|how|mas|afinal|porque|espera|como)\b", text, re.I))
            value = min(1.0, 0.15 + 0.15*complete + 0.15*question + 0.25*response + 0.20*reaction + 0.10*discourse + 0.10*(len(set(words)) >= 5))
        points.append({"start_time": max(start, second), "end_time": min(end, second+1), "value": value})
    return {"name": "transcript", "quality": transcript.get("quality", 0.0), "points": points}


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
    if transcript.get("segments"):
        # Limit the numeric track to 36k seconds; full text still provides boundaries.
        if end-start <= 36000:
            tracks.append(transcript_track(transcript, start, end))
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
    evidence = {"version": 1, "tracks": tracks, "transcript": transcript, "chat": chat_metadata,
                "acquisition": statuses, "textAnalyzer": "discourse_heuristics_v1", "semanticModel": False,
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
