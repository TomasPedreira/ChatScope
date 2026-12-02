"""Validate shared request profiles and public replay data at the worker boundary."""

import math
from .caption_models import CaptionProfile
from .chat_models import ChatProfile


def validate_clip_profile(profile):
    duration, before = (profile[key] for key in ("duration", "beforePeak"))
    count = profile.get("maxMoments")
    if (
        not all(
            isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
            for v in (duration, before)
        )
        or not 5 <= duration <= 180
        or not 0 <= before <= duration
        or (count is not None and (type(count) is not int or not 1 <= count <= 1000))
    ):
        raise ValueError("Perfil de clip inválido.")
    detection = profile.get("detection", {})
    if not isinstance(detection, dict) or set(detection) - {"method", "version", "standardDeviationMultiplier", "minimumContrast"}:
        raise ValueError("Perfil de threshold inválido.")
    multiplier = detection.get("standardDeviationMultiplier", 1.0)
    contrast = detection.get("minimumContrast", 0.02)
    if (detection.get("method", "mean_stddev") != "mean_stddev"
        or type(detection.get("version", 1)) is not int or detection.get("version", 1) != 1
        or any(type(value) not in (int, float) or not math.isfinite(value) for value in (multiplier, contrast))
        or not 0 <= multiplier <= 4 or not 0 <= contrast <= 1):
        raise ValueError("Perfil de threshold inválido.")


def validate_render_profile(profile):
    if (
        set(profile) - {"aspect", "fit", "captions", "captionProfile", "chatProfile"}
        or profile.get("aspect", "9:16") not in ("9:16", "16:9", "1:1")
        or profile.get("fit", "pad") not in ("pad", "crop")
        or not isinstance(profile.get("captions", False), bool)
    ):
        raise ValueError("Perfil de rendering inválido.")
    CaptionProfile.from_dict(profile.get("captionProfile", {}))
    ChatProfile.from_dict(profile.get("chatProfile", {}))


def validate_heatmap_points(points, duration):
    if len(points) > 10000:
        raise ValueError("Demasiados pontos no heatmap.")
    previous = 0.0
    for item in sorted(points, key=lambda p: p["start_time"]):
        start, end, value = (item[key] for key in ("start_time", "end_time", "value"))
        if (
            not all(math.isfinite(v) for v in (start, end, value))
            or start < previous - 0.001
            or not 0 <= start < end <= duration + 1
            or not 0 <= value <= 1
        ):
            raise ValueError("Heatmap inválido.")
        previous = end
