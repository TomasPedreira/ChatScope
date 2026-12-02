"""Official page adapters. Missing replay capability blocks capture, never uses live chat for a VOD."""
from dataclasses import dataclass, asdict
import re
from urllib.parse import urlparse, parse_qs

class NativeChatUnavailable(ValueError):
    pass

@dataclass(frozen=True)
class NativeChatTarget:
    provider: str
    page_url: str
    panel_selector: str
    frame_selector: str | None = None
    seek_offset: float = 0
    video_duration: float | None = None
    message_selector: str | None = None
    replay_frame_path: str | None = None

    def to_dict(self):
        return asdict(self)

class NativeChatProvider:

    def target(self, source, live):
        raise NotImplementedError

class YouTubeNativeChatProvider(NativeChatProvider):

    def target(self, source, live):
        parsed = urlparse(source['url'])
        ident = (parse_qs(parsed.query).get('v') or [None])[0]
        if not ident and parsed.path.startswith(('/live/', '/shorts/')):
            ident = parsed.path.split('/')[2]
        if parsed.hostname in ('youtu.be', 'www.youtu.be'):
            ident = parsed.path.strip('/')
        if parsed.hostname not in ('youtube.com', 'www.youtube.com', 'm.youtube.com', 'youtu.be', 'www.youtu.be') or not re.fullmatch('[A-Za-z0-9_-]{11}', ident or ''):
            raise NativeChatUnavailable('Fonte YouTube inválida para captura original.')
        return NativeChatTarget('youtube', f'https://www.youtube.com/live_chat?v={ident}&is_popout=1' if live else f'https://www.youtube.com/watch?v={ident}', 'yt-live-chat-item-list-renderer #item-scroller', None if live else 'iframe#chatframe', video_duration=None if live else source.get('duration'), message_selector='yt-live-chat-text-message-renderer,yt-live-chat-paid-message-renderer,yt-live-chat-membership-item-renderer', replay_frame_path=None if live else '/live_chat_replay')

class TwitchNativeChatProvider(NativeChatProvider):

    def __init__(self, clip_resolver=None):
        self.clip_resolver = clip_resolver

    def target(self, source, live):
        parsed = urlparse(source['url'])
        parts = parsed.path.strip('/').split('/')
        if parsed.hostname not in ('twitch.tv', 'www.twitch.tv', 'm.twitch.tv', 'clips.twitch.tv'):
            raise NativeChatUnavailable('Fonte Twitch inválida para captura original.')
        if live:
            if len(parts) != 1 or not re.fullmatch('[A-Za-z0-9_]{1,25}', parts[0]):
                raise NativeChatUnavailable('Canal Twitch inválido.')
            return NativeChatTarget('twitch', f'https://www.twitch.tv/popout/{parts[0]}/chat?popout=', '[data-a-target="chat-scroller"]', message_selector='.chat-line__message')
        if len(parts) == 2 and parts[0] == 'videos' and parts[1].isdigit():
            return NativeChatTarget('twitch', f'https://www.twitch.tv/videos/{parts[1]}', '.video-chat__message-list-wrapper', video_duration=source.get('duration'), message_selector='.video-chat__message')
        if parsed.hostname == 'clips.twitch.tv' or 'clip' in parts:
            slug = parts[-1]
            if not re.fullmatch('[A-Za-z0-9_-]{1,200}', slug):
                raise NativeChatUnavailable('Clip Twitch inválido.')
            resolver = self.clip_resolver or resolve_twitch_clip
            data = resolver(slug)
            video = data.get('video') or {}
            if not str(video.get('id', '')).isdigit() or data.get('videoOffsetSeconds') is None:
                raise NativeChatUnavailable('O clip não tem VOD original acessível para capturar o replay oficial.')
            return NativeChatTarget('twitch', f"https://www.twitch.tv/videos/{video['id']}", '.video-chat__message-list-wrapper', seek_offset=float(data['videoOffsetSeconds']), video_duration=video.get('lengthSeconds'), message_selector='.video-chat__message')
        raise NativeChatUnavailable('A Twitch não disponibilizou um replay oficial para esta fonte.')

def resolve_twitch_clip(slug):
    import requests
    from .twitch_chat_provider import CLIENT_ID
    response = requests.post('https://gql.twitch.tv/gql', headers={'Client-ID': CLIENT_ID}, json={'query': 'query($slug:ID!){clip(slug:$slug){videoOffsetSeconds video{id lengthSeconds}}}', 'variables': {'slug': slug}}, timeout=8)
    response.raise_for_status()
    data = response.json()
    if data.get('errors'):
        raise NativeChatUnavailable('Não foi possível resolver o VOD original do clip Twitch.')
    return (data.get('data') or {}).get('clip') or {}

class KickNativeChatProvider(NativeChatProvider):

    def target(self, source, live):
        parsed = urlparse(source['url'])
        parts = parsed.path.strip('/').split('/')
        if parsed.hostname not in ('kick.com', 'www.kick.com') or not re.fullmatch('[A-Za-z0-9_-]{1,64}', parts[0]):
            raise NativeChatUnavailable('Canal Kick inválido.')
        if not live:
            raise NativeChatUnavailable('Não há replay oficial Kick validado para captura. Importa uma gravação original do chat dessa emissão.')
        return NativeChatTarget('kick', f'https://kick.com/popout/{parts[0]}/chat', '#chatroom-messages', message_selector='[data-chat-entry],.chat-entry')

class NativeChatProviderRegistry:

    def __init__(self, providers=None):
        self.providers = providers if providers is not None else {'youtube': YouTubeNativeChatProvider(), 'twitch': TwitchNativeChatProvider(), 'kick': KickNativeChatProvider()}

    def resolve(self, provider):
        if provider not in self.providers:
            raise NativeChatUnavailable('Esta fonte precisa de uma gravação original do painel de chat.')
        return self.providers[provider]
