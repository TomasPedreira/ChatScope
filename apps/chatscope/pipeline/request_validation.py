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

    fusion = profile.get("fusion", {})
    boundaries = profile.get("boundaries", {})
    if not isinstance(fusion, dict) or not isinstance(boundaries, dict):
        raise ValueError("Perfil de análise inválido.")
    for key in ("enabled", "transcript", "chat", "audio", "useReviewWeights", "requireInterestEvidence", "audioClassification", "semanticContext"):
        if key in fusion and type(fusion[key]) is not bool:
            raise ValueError("Opção de signal fusion inválida.")
    weights = fusion.get("weights", {"heatmap": .10, "chat": .40, "transcript": .05, "audio": .45})
    if not isinstance(weights, dict) or not weights or set(weights)-{"heatmap", "audio", "chat", "transcript"} or any(type(v) not in (int,float) or not math.isfinite(v) or not 0 <= v <= 1 for v in weights.values()) or sum(weights.values()) <= 0:
        raise ValueError("Pesos de signal fusion inválidos.")
    if fusion.get("transcriptModel", "small") not in ("tiny", "base", "small", "medium", "large-v3"):
        raise ValueError("Modelo de análise inválido.")
    coincidence=fusion.get('coincidenceWindowSeconds',6)
    if type(coincidence) not in (int,float) or not math.isfinite(coincidence) or not 2<=coincidence<=15:
        raise ValueError('Janela de coincidência inválida.')
    if 'textFeatureWeights' in fusion:
        from .text_signals import TextInterestScorer
        TextInterestScorer(fusion['textFeatureWeights'])
    minimum_score, lag, maximum_lag = fusion.get("minimumScore", .35), fusion.get("chatLagSeconds"), fusion.get("maximumChatLagSeconds", 15)
    if type(minimum_score) not in (int,float) or not math.isfinite(minimum_score) or not 0 <= minimum_score <= 1 or type(maximum_lag) is not int or not 0 <= maximum_lag <= 30 or (lag is not None and (type(lag) not in (int,float) or not math.isfinite(lag) or not 0 <= lag <= 30)):
        raise ValueError("Score ou atraso do chat inválido.")
    minimum, maximum = boundaries.get("minimumSeconds",5), boundaries.get("maximumSeconds",90)
    if any(type(v) not in (int,float) or not math.isfinite(v) for v in (minimum,maximum)) or not 5 <= minimum <= maximum <= 180 or boundaries.get("mode","adaptive") not in ("adaptive","fixed"):
        raise ValueError("Limites adaptativos inválidos.")
    for key, default, upper in (("contextSeconds",8,60),("preRollSeconds",8,30),("reactionSeconds",2,15),("eventGapSeconds",2.5,15)):
        value=boundaries.get(key,default)
        if type(value) not in (int,float) or not math.isfinite(value) or not (0.1 if key=="eventGapSeconds" else 0) <= value <= upper:
            raise ValueError("Contexto adaptativo inválido.")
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
        or not isinstance(profile.get("captions", True), bool)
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
