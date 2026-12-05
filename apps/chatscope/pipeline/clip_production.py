"""Execute local clip batches from explicit candidate intervals."""

from pathlib import Path
import math
import re
from .media_sources import MediaSourceRegistry
from .video_renderer import FFmpegRenderer
from .media_tools import probe_video
from .job_storage import save_production_manifest, current_lisbon_date
from .request_validation import validate_clip_profile, validate_render_profile
from .review_index import build_review_index
from .chat_models import ChatProfile
from .native_chat_service import NativeChatService
from .clip_presentation import timestamp_title, source_folder, available_clip_path


def render_clip_batch(request):
    render_profile = request["renderProfile"]
    validate_render_profile(render_profile)
    validate_clip_profile(request["clipProfile"])
    chat_profile = ChatProfile.from_dict(render_profile.get("chatProfile", {}))
    output_root = Path(request["root"]).resolve()
    job_folder = output_root / current_lisbon_date() / "jobs" / request["id"]
    job_folder.mkdir(parents=True, exist_ok=False)
    clip_candidates = sorted(request["moments"],key=lambda item:(item['start'],item['end']))
    if not 1 <= len(clip_candidates) <= 1000:
        raise ValueError("A fila deve ter entre 1 e 1000 intervalos; a quantidade detetada depende do threshold.")
    topic = request.get("topic", "geral")
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,48}", topic):
        raise ValueError("O tema só pode conter letras, números, _ e -.")
    manifest = {
        "schemaVersion": 1,
        "id": request["id"],
        "status": "running",
        "folder": str(job_folder),
        "source": request["source"],
        "clipProfile": request["clipProfile"],
        "renderProfile": render_profile,
        "detectionReport": request.get("detectionReport"),
        "analysisEvidence": request.get("analysisEvidence"),
        "analysisCandidates": request.get("analysisCandidates"),
        "mediaWindows": request.get("mediaWindows"),
        "recordingStartedAt": request.get("recordingStartedAt"),
        "clips": [
            {"index": i, "moment": item, "status": "queued"}
            for i, item in enumerate(clip_candidates)
        ],
    }
    save_production_manifest(job_folder, output_root, manifest)
    source_url = request["source"]["url"]
    if request["source"]["kind"] == "clip":
        # Twitch chat offsets for clips refer to their parent VOD.
        source_url = f"https://www.twitch.tv/videos/{request['source']['id']}"
    _, source_adapter = MediaSourceRegistry().resolve(source_url)
    day_folder = job_folder.parent.parent
    try:
        for clip in manifest["clips"]:
            try:
                clip["status"] = "acquiring"
                save_production_manifest(job_folder, output_root, manifest)
                clip_candidate = clip["moment"]
                if request['clipProfile'].get('fusion',{}).get('requireInterestEvidence',True) and (clip_candidate.get('scoring') or {}).get('stage')=='prospect':
                    raise ValueError('Prospect de heatmap ainda sem confirmação de áudio/chat. Analisa o intervalo antes de exportar.')
                clip_start_seconds, clip_end_seconds = float(
                    clip_candidate["start"]
                ), float(clip_candidate["end"])
                bounds = request["source"]
                if (
                    not all(
                        math.isfinite(t) for t in (clip_start_seconds, clip_end_seconds)
                    )
                    or not 0 <= clip_start_seconds < clip_end_seconds
                    or clip_end_seconds - clip_start_seconds > 180.001
                    or clip_start_seconds < bounds["start"] - 0.001
                    or clip_end_seconds > bounds["end"] + 0.001
                ):
                    raise ValueError("Momento fora do intervalo da origem.")
                clip_folder = job_folder / str(clip["index"] + 1)
                clip_folder.mkdir()
                chat_overlay = None
                if chat_profile.enabled:
                    cached_chat = request.get("localChat")
                    if cached_chat and not Path(cached_chat).resolve().is_relative_to(
                        output_root / "cache"
                    ):
                        raise ValueError(
                            "O chat capturado não pertence à cache desta aplicação."
                        )
                    chat_recording, chat_metadata = NativeChatService().acquire(
                        {**bounds, "url": source_url},
                        clip_start_seconds,
                        clip_end_seconds,
                        clip_folder,
                        chat_profile,
                        cached_chat,
                        request.get("chat"),
                        recording_started_at=request.get("recordingStartedAt"),
                    )
                    clip["chat"] = chat_metadata
                    if chat_recording is not None:
                        chat_overlay = {
                            "recording": chat_recording,
                            "source": {**bounds, "url": source_url},
                            "recordingStartedAt": request.get("recordingStartedAt"),
                            "profile": chat_profile,
                            "start": clip_start_seconds,
                            "end": clip_end_seconds,
                        }
                local_master_path = request.get("localMedia")
                media_origin=request.get('mediaOrigin',0)
                if not local_master_path:
                    covering=[window for window in request.get('mediaWindows') or [] if window['start']<=clip_start_seconds+.001 and window['end']>=clip_end_seconds-.001]
                    if covering:
                        cached=min(covering,key=lambda w:w['end']-w['start'])
                        local_master_path=cached['path'];media_origin=cached['origin']
                if local_master_path:
                    local_master_path = Path(local_master_path).resolve(strict=True)
                    if bounds[
                        "kind"
                    ] != "local" and not local_master_path.is_relative_to(
                        output_root / "cache"
                    ):
                        raise ValueError(
                            "O master não pertence à cache desta aplicação."
                        )
                    master_source_offset_seconds = media_origin
                else:
                    if bounds["kind"].endswith("_live") or bounds["kind"] == "live":
                        raise ValueError(
                            "Este direto não tem vídeo capturado. Usa o modo Vídeo/áudio."
                        )
                    local_master_path, master_source_offset_seconds = (
                        source_adapter.acquire(
                            clip_start_seconds, clip_end_seconds, clip_folder / "master"
                        )
                    )
                clip["status"] = "rendering"
                save_production_manifest(job_folder, output_root, manifest)
                output_folder = day_folder / "clips" / topic
                output_folder.mkdir(parents=True, exist_ok=True)
                output_folder = output_folder/source_folder(bounds,request.get('recordingStartedAt'))
                output_folder.mkdir(parents=True,exist_ok=True)
                final_clip_path = available_clip_path(output_folder,clip_start_seconds)
                rendered_clip_path = clip_folder / "draft.mp4"
                rendered_metadata = FFmpegRenderer().render(
                    local_master_path,
                    rendered_clip_path,
                    clip_start_seconds - master_source_offset_seconds,
                    clip_end_seconds - master_source_offset_seconds,
                    render_profile,
                    chat_overlay=chat_overlay,
                )
                with rendered_clip_path.open("rb") as stream:
                    from hashlib import sha256

                    hasher = sha256()
                    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                        hasher.update(chunk)
                    digest = hasher.hexdigest()
                if final_clip_path.exists():
                    raise ValueError(
                        "O destino já existe; o clip anterior foi preservado."
                    )
                rendered_clip_path.rename(final_clip_path)
                clip.update(
                    status="ready",
                    path=str(final_clip_path),
                    sha256=digest,
                    title=timestamp_title(clip_start_seconds),
                    manifestPath=str(job_folder/'job.json'),
                    media=str(local_master_path),
                    mediaOrigin=master_source_offset_seconds,
                    duration=rendered_metadata["duration"],
                    dimensions=[
                        rendered_metadata["width"],
                        rendered_metadata["height"],
                    ],
                )
                if "captions" in rendered_metadata:
                    clip["captions"] = rendered_metadata["captions"]
                if "chat" in rendered_metadata:
                    clip["chat"].update(rendered_metadata["chat"])
                    if clip["chat"].get("timelineStatus") == "partial":
                        clip["chat"]["status"] = "partial"
                    clip["composition"] = rendered_metadata["composition"]
            except Exception as error:
                clip.update(status="error", error=str(error)[:1800])
            save_production_manifest(job_folder, output_root, manifest)
            build_review_index(day_folder)
        ready = sum(item["status"] == "ready" for item in manifest["clips"])
        manifest["status"] = (
            "complete"
            if ready == len(clip_candidates)
            else "partial" if ready else "error"
        )
    finally:
        save_production_manifest(job_folder, output_root, manifest)
        build_review_index(day_folder)
    return manifest
