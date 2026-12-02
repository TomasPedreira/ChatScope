"""Original chat pixels and their source clock; never a transcript or a theme."""
from dataclasses import dataclass
from hashlib import sha256
import json
import math
from pathlib import Path
from .job_storage import write_json_atomically
from .media_tools import probe_video

def file_sha256(path):
    digest = sha256()
    with Path(path).open('rb') as file:
        for block in iter(lambda: file.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()

@dataclass
class NativeChatRecording:
    provider: str
    source_id: str
    time_origin: str
    source_start: float
    source_end: float
    video_path: Path
    video_sha256: str
    capture_origin: str
    source_url: str
    origin_utc: float | None = None
    capture_page: str | None = None

    @classmethod
    def read(cls, path, verify_media=True):
        path = Path(path).resolve(strict=True)
        if path.stat().st_size > 1024 * 1024:
            raise ValueError('Manifest da gravação de chat demasiado grande.')
        value = json.loads(path.read_text(encoding='utf-8-sig'))
        if not isinstance(value, dict) or value.get('kind') != 'native_chat_recording' or value.get('schemaVersion') != 1 or ('messages' in value):
            raise ValueError('É necessária uma gravação original do painel; um arquivo de mensagens não é chat original.')
        provider, origin = (value.get('provider'), value.get('timeOrigin'))
        start, end = (value.get('sourceStart'), value.get('sourceEnd'))
        utc = value.get('originUtc')
        if provider not in ('twitch', 'youtube', 'kick', 'local') or origin not in ('source', 'recording') or (not isinstance(value.get('sourceId'), str)) or (not value['sourceId']) or (len(value['sourceId']) > 256):
            raise ValueError('Origem da gravação de chat inválida.')
        if any((type(v) not in (int, float) or not math.isfinite(v) for v in (start, end))) or end <= start:
            raise ValueError('Relógio da gravação de chat inválido.')
        if utc is not None and (type(utc) not in (int, float) or not math.isfinite(utc)):
            raise ValueError('Origem UTC inválida.')
        if origin == 'recording' and utc is None:
            raise ValueError('Falta a origem UTC da gravação original.')
        if value.get('captureOrigin') not in ('official_live', 'official_replay', 'external_recording'):
            raise ValueError('A apresentação reconstruída não pode substituir o painel original.')
        filename = value.get('videoFile')
        if not isinstance(filename, str) or not filename or Path(filename).is_absolute():
            raise ValueError('A gravação de chat deve acompanhar o seu manifest.')
        video = (path.parent / filename).resolve(strict=True)
        if not video.is_relative_to(path.parent) or video.suffix.lower() not in ('.mp4', '.mkv', '.webm'):
            raise ValueError('A gravação de chat fica fora da pasta do manifest.')
        digest = value.get('videoSha256')
        if not isinstance(digest, str) or len(digest) != 64 or file_sha256(video) != digest:
            raise ValueError('A gravação original foi alterada ou está incompleta.')
        if verify_media:
            media = probe_video(video)
            if abs(media['duration'] - (end - start)) > 0.35:
                raise ValueError('A gravação de chat não cobre o intervalo declarado.')
        return cls(provider, value['sourceId'], origin, start, end, video, digest, value['captureOrigin'], value.get('sourceUrl') or '', utc, value.get('capturePage'))

    def write(self, path):
        path = Path(path).resolve()
        if not self.video_path.resolve().is_relative_to(path.parent):
            raise ValueError('O vídeo original deve ficar junto do manifest de chat.')
        write_json_atomically(path, {'schemaVersion': 1, 'kind': 'native_chat_recording', 'appearance': 'native', 'provider': self.provider, 'sourceId': self.source_id, 'timeOrigin': self.time_origin, 'sourceStart': self.source_start, 'sourceEnd': self.source_end, 'originUtc': self.origin_utc, 'captureOrigin': self.capture_origin, 'sourceUrl': self.source_url, 'capturePage': self.capture_page, 'videoFile': self.video_path.resolve().relative_to(path.parent).as_posix(), 'videoSha256': self.video_sha256})

    def window(self, source, start, end, offset=0, recording_started_at=None):
        provider = source['kind'].replace('_live', '')
        if provider in ('live', 'vod', 'clip'):
            provider = 'twitch'
        origin = 'recording' if source['kind'].endswith('_live') or source['kind'] == 'live' else 'source'
        if self.provider != provider or self.source_id != str(source['id']) or self.time_origin != origin:
            raise ValueError('A gravação original pertence a outra fonte ou timeline.')
        if origin == 'recording' and (recording_started_at is None or self.origin_utc is None or abs(recording_started_at - self.origin_utc) > 0.001):
            raise ValueError('A gravação de chat pertence a outra sessão deste canal.')
        left, right = (start - offset, end - offset)
        if left < self.source_start - 0.001 or right > self.source_end + 0.001:
            raise ValueError('A gravação original de chat não cobre todo o clip pedido.')
        return (max(0, left - self.source_start), right - self.source_start)

    def rebase_recording(self, recording_started_at):
        if self.origin_utc is None or recording_started_at is None:
            raise ValueError('Não foi possível sincronizar a gravação original com o vídeo.')
        shift = self.origin_utc - recording_started_at
        self.source_start += shift
        self.source_end += shift
        self.origin_utc = recording_started_at
