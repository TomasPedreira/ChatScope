"""Acquire/import original chat recordings. There is deliberately no reconstruction fallback."""
from pathlib import Path
import shutil
from .native_chat_capture import NativeChatAcquisition
from .native_chat_recording import NativeChatRecording, file_sha256
from .native_chat_targets import NativeChatUnavailable
from .job_storage import write_json_atomically
from .media_tools import run_media_command, resolve_ffmpeg_executable, probe_video

class NativeChatService:

    def acquire(self, source, start, end, folder, profile, cached_path=None, inline=None, recording_started_at=None):
        archive = profile.archive_path or cached_path
        acquisition = None
        try:
            if archive:
                recording = NativeChatRecording.read(archive)
            else:
                if source['kind'].endswith('_live') or source['kind'] == 'live':
                    raise NativeChatUnavailable('O painel original não foi gravado com este direto. Importa a gravação dessa sessão.')
                provider = source['kind']
                if provider in ('vod', 'clip'):
                    provider = 'twitch'
                left, right = (start - profile.offset_seconds, end - profile.offset_seconds)
                if left < 0:
                    raise NativeChatUnavailable('O atraso pede chat anterior ao início da fonte.')
                acquisition = NativeChatAcquisition(source, provider, left, right, Path(folder) / 'original', live=False).start()
                recording = acquisition.finish()
            recording.window(source, start, end, profile.offset_seconds, recording_started_at)
            destination = Path(folder) / 'original-chat'
            destination.mkdir(parents=True, exist_ok=True)
            video = destination / ('native-chat' + recording.video_path.suffix.lower())
            if video.exists():
                raise ValueError('A gravação de chat de destino já existe.')
            shutil.copyfile(recording.video_path, video)
            recording.video_path = video.resolve()
            recording.video_sha256 = file_sha256(video)
            manifest = destination / 'native-chat.json'
            recording.write(manifest)
            metadata = {'status': 'available', 'appearance': 'native', 'captureOrigin': recording.capture_origin, 'provider': recording.provider, 'sourceId': recording.source_id, 'archivePath': str(manifest.resolve()), 'archiveSha256': file_sha256(manifest), 'videoSha256': recording.video_sha256, 'sourceUrl': recording.source_url, 'capturePage': recording.capture_page}
            return (recording, metadata)
        except (NativeChatUnavailable, ValueError, OSError) as error:
            if profile.required:
                raise
            return (None, {'status': 'unavailable', 'appearance': 'native',
                           'fallback': 'without_chat', 'detail': str(error)[:600]})
        finally:
            if acquisition is not None:
                acquisition.close()

class NativeChatLayerRenderer:

    def write(self, recording, start, end, folder, profile, panel_rect, source, recording_started_at=None):
        if not isinstance(recording, NativeChatRecording) or recording.capture_origin not in ('official_live', 'official_replay', 'external_recording'):
            raise NativeChatUnavailable('Só é aceite a gravação original do painel de chat.')
        if file_sha256(recording.video_path) != recording.video_sha256:
            raise NativeChatUnavailable('A gravação original foi alterada antes do rendering.')
        left, right = recording.window(source, start, end, profile.offset_seconds, recording_started_at)
        output = Path(folder) / 'chat-layer.mp4'
        filters = f"scale={panel_rect.width}:-2,pad=iw:'max(ih,{panel_rect.height})':0:oh-ih,crop={panel_rect.width}:{panel_rect.height}:0:ih-oh,setsar=1,format=yuv420p"
        run_media_command([resolve_ffmpeg_executable(), '-v', 'error', '-nostdin', '-n', '-ss', str(left), '-i', str(recording.video_path), '-t', str(end - start), '-vf', filters, '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '18', '-threads', '2', '-an', '-movflags', '+faststart', str(output)])
        info = probe_video(output)
        if abs(info['duration'] - (end - start)) > 0.35:
            raise ValueError('A faixa original de chat não cobre o clip completo.')
        metadata = {'status': 'ready', 'appearance': 'native', 'renderKind': 'video', 'layerPath': str(output.resolve()), 'layerSha256': file_sha256(output), 'captureOrigin': recording.capture_origin, 'provider': recording.provider, 'sourceId': recording.source_id, 'timeOrigin': recording.time_origin, 'sourceStart': start, 'sourceEnd': end, 'timelineStatus': 'available', 'panel': {'x': panel_rect.x, 'y': panel_rect.y, 'width': panel_rect.width, 'height': panel_rect.height}}
        write_json_atomically(Path(folder) / 'chat-overlay.json', metadata)
        return metadata
