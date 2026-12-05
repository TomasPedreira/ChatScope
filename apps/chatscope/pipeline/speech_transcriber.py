"""Speech recognition/translation adapter; no extraction, subtitle files or rendering."""

from abc import ABC, abstractmethod
from functools import lru_cache
import math
from types import SimpleNamespace
from .transcript_quality import ReliableWhisperDecoder

from .caption_models import CaptionProfile, SubtitleCue, TimedTranscript


class Transcriber(ABC):
    @abstractmethod
    def transcribe(self, audio_path, profile: CaptionProfile) -> TimedTranscript:
        """Return target-language timed text, retaining the detected source language."""


def split_caption_segment(segment, maximum_seconds=25):
    """VAD may join speech across long silence. Split using actual word timestamps."""
    if segment.end - segment.start <= maximum_seconds:
        return [SubtitleCue(segment.start, segment.end, segment.text)]
    words = getattr(segment, 'words', None)
    if not words or ''.join(''.join(word.word.split()) for word in words) != ''.join(segment.text.split()):
        raise ValueError('Sem tempos de palavras válidos para dividir a frase longa sem alterar o texto.')
    groups, group = [], []
    for word in words:
        if not math.isfinite(word.start) or not math.isfinite(word.end) or word.end < word.start or word.end-word.start > maximum_seconds:
            raise ValueError('Tempos de palavras inválidos numa frase longa.')
        if group and (word.end-group[0].start > maximum_seconds or len(group) >= 80):
            groups.append(group)
            group = []
        group.append(word)
    if group:
        groups.append(group)
    return [SubtitleCue(group[0].start, group[-1].end, ''.join(word.word for word in group).strip()) for group in groups]


@lru_cache(maxsize=2)
def load_whisper_model(model_name):
    try:
        from faster_whisper import WhisperModel
    except ImportError as error:
        raise ValueError("As legendas exigem Setup-Media.ps1 -Captions.") from error
    return WhisperModel(model_name, device="cpu", compute_type="int8", cpu_threads=4)


class WhisperTranscriber(Transcriber):
    def transcribe(self, audio_path, profile):
        # language describes speech input; task=translate requests English output.
        task = (
            "translate"
            if profile.target_language == "en" and profile.source_language != "en"
            else "transcribe"
        )
        from .transcript_providers import cached_analysis_model
        decoded=ReliableWhisperDecoder().decode(load_whisper_model(profile.model),audio_path,
            language=None if profile.source_language=='auto' else profile.source_language,task=task,
            retry_model_factory=(lambda:cached_analysis_model('medium')) if profile.model in ('tiny','base','small') else None)
        segments=[SimpleNamespace(**{**r,'words':[SimpleNamespace(**w) for w in r['words']]}) for r in decoded.records]
        return TimedTranscript(
            source_language=decoded.language,
            language="en" if task == "translate" else decoded.language,
            segments=tuple(
                cue
                for segment in segments
                for cue in split_caption_segment(segment)
            ),
            provider="faster-whisper",
            model=profile.model,
            task=task,
            diagnostics=decoded.report,
        )
