"""Rendering is platform independent and consumes only local files and explicit intervals."""

from abc import ABC, abstractmethod
import math
from pathlib import Path

from .media_tools import resolve_ffmpeg_executable, probe_video, run_media_command


from .request_validation import validate_render_profile


class Renderer(ABC):
    @abstractmethod
    def render(
        self,
        source_path,
        output_path,
        clip_start_seconds,
        clip_end_seconds,
        render_profile,
        chat_overlay=None,
    ):
        pass


class FFmpegRenderer(Renderer):
    def __init__(self, caption_service=None):
        self.caption_service = caption_service

    def render(
        self,
        source_path,
        output_path,
        clip_start_seconds,
        clip_end_seconds,
        render_profile,
        chat_overlay=None,
    ):
        validate_render_profile(render_profile)
        from .chat_models import ChatProfile

        requested_chat = ChatProfile.from_dict(render_profile.get("chatProfile", {}))
        if requested_chat.enabled and requested_chat.required and chat_overlay is None:
            raise ValueError(
                "O perfil exige chat real; não é possível entregar um clip sem chat."
            )
        if chat_overlay is not None and "recording" not in chat_overlay:
            raise ValueError("Só é aceite a gravação original do painel de chat; a reconstrução está desativada.")
        source_metadata = probe_video(source_path)
        if (
            not all(math.isfinite(t) for t in (clip_start_seconds, clip_end_seconds))
            or not 0
            <= clip_start_seconds
            < clip_end_seconds
            <= source_metadata["duration"] + 0.1
        ):
            raise ValueError("O corte fica fora do vídeo adquirido.")
        if clip_end_seconds - clip_start_seconds > 180.001:
            raise ValueError("O clip não pode ultrapassar 180 segundos.")
        width, height = {
            "9:16": (1080, 1920),
            "16:9": (1920, 1080),
            "1:1": (1080, 1080),
        }[render_profile.get("aspect", "9:16")]
        canvas_width, canvas_height = width, height
        composition = None
        if chat_overlay is not None:
            from .clip_layout import calculate_composition
            from .chat_models import ChatProfile

            chat_profile = chat_overlay["profile"]
            if not isinstance(chat_profile, ChatProfile):
                chat_profile = ChatProfile.from_dict(chat_profile)
            composition = calculate_composition(
                (width, height),
                (source_metadata["width"], source_metadata["height"]),
                chat_profile,
            )
            width, height = composition.video.width, composition.video.height
        fit = render_profile.get("fit", "pad")
        if fit == "pad" and composition is None:
            scale = min(canvas_width / source_metadata["width"], canvas_height / source_metadata["height"])
            width = max(2, int(source_metadata["width"] * scale / 2) * 2)
            height = max(2, int(source_metadata["height"] * scale / 2) * 2)
        if fit == "pad":
            filters = f"scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2"
        else:
            filters = f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height}"
        filters += ",setsar=1"
        output_path = Path(output_path).resolve()
        chat_metadata = None
        if chat_overlay is not None:
            from .native_chat_service import NativeChatLayerRenderer

            chat_metadata = NativeChatLayerRenderer().write(
                chat_overlay["recording"],
                chat_overlay["start"],
                chat_overlay["end"],
                output_path.parent,
                chat_profile,
                composition.chat,
                chat_overlay["source"],
                chat_overlay.get("recordingStartedAt"),
            )
            if (
                requested_chat.enabled
                and requested_chat.required
                and (
                    chat_metadata["appearance"] != "native"
                    or chat_metadata["timelineStatus"] != "available"
                )
            ):
                raise ValueError(
                    "O perfil exige chat real completo no intervalo do clip."
                )
        caption_metadata = None
        if render_profile.get("captions", True):
            from .caption_service import CaptionService

            if source_metadata["audio"]:
                caption_metadata = (self.caption_service or CaptionService()).generate(
                    source_path,
                    clip_start_seconds,
                    clip_end_seconds,
                    output_path.parent,
                    render_profile.get("captionProfile", {}),
                    canvas_size=(width, height),
                    video_frame=composition is not None or (width, height) != (canvas_width, canvas_height),
                )
            else:
                caption_metadata = {
                    "status": "no_audio",
                    "language": render_profile.get("captionProfile", {}).get(
                        "targetLanguage", "en"
                    ),
                    "cueCount": 0,
                }
            if caption_metadata["status"] == "ready":
                filters += (
                    ",ass=captions.ass"
                    if caption_metadata["style"] == "word_highlight"
                    else ",subtitles=captions.srt"
                )
        if composition is not None:
            video, chat = composition.video, composition.chat
            filters += (
                f",pad={canvas_width}:{canvas_height}:{video.x}:{video.y}:black"
                f",drawbox=x={chat.x}:y={chat.y}:w={chat.width}:h={chat.height}:color=0x141820:t=fill"
            )
        elif (width, height) != (canvas_width, canvas_height):
            filters += f",pad={canvas_width}:{canvas_height}:(ow-iw)/2:(oh-ih)/2:black"
        extra_inputs = []
        if chat_metadata is not None:
            extra_inputs = ["-i", chat_metadata["layerPath"]]
            filters = f"[0:v]{filters}[base];[base][1:v]overlay={composition.chat.x}:{composition.chat.y}:shortest=1:format=auto[composed]"
            video_filters = ["-filter_complex_threads", "1", "-filter_complex", filters]
            video_map = "[composed]"
        else:
            video_filters = ["-vf", filters]
            video_map = "0:v:0"
        audio = (
            ["-af", "loudnorm=I=-16:TP=-2:LRA=7"] if source_metadata["audio"] else []
        )
        run_media_command(
            [
                resolve_ffmpeg_executable(),
                "-hide_banner",
                "-loglevel",
                "error",
                "-nostdin",
                "-n",
                "-ss",
                str(clip_start_seconds),
                "-i",
                str(Path(source_path).resolve()),
                *extra_inputs,
                "-t",
                str(clip_end_seconds - clip_start_seconds),
                *video_filters,
                "-map",
                video_map,
                "-map",
                "0:a:0?",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "20",
                "-threads",
                "4",
                "-pix_fmt",
                "yuv420p",
                *audio,
                "-c:a",
                "aac",
                "-b:a",
                "160k",
                "-movflags",
                "+faststart",
                str(output_path),
            ],
            cwd=output_path.parent,
        )
        rendered_metadata = probe_video(output_path)
        if (rendered_metadata["width"], rendered_metadata["height"]) != (
            canvas_width,
            canvas_height,
        ) or abs(
            rendered_metadata["duration"] - (clip_end_seconds - clip_start_seconds)
        ) > 0.35:
            raise ValueError(
                "O MP4 produzido não corresponde ao perfil e à duração pedidos."
            )
        if caption_metadata is not None:
            rendered_metadata["captions"] = caption_metadata
        if chat_metadata is not None:
            rendered_metadata["chat"] = chat_metadata
            rendered_metadata["composition"] = composition.to_dict()
        return rendered_metadata
