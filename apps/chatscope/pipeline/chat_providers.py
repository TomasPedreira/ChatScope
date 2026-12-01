"""Shared acquisition contract and registry; each transport has its own module."""

from abc import ABC, abstractmethod
from datetime import datetime, timezone


class ChatUnavailable(ValueError):
    pass


class ChatProvider(ABC):
    @abstractmethod
    def collect(self, source, start, end, live, origin_utc, publish, stopped):
        """Publish bounded normalized snapshots. Times refer to source or recording."""


def epoch(value):
    if not isinstance(value, str):
        raise ChatUnavailable("A fonte não disponibilizou a origem temporal do chat.")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


class ChatProviderRegistry:
    def __init__(self, providers=None):
        from .kick_chat_provider import KickChatProvider
        from .youtube_chat_provider import YouTubeChatProvider
        from .twitch_chat_provider import TwitchChatProvider

        self.providers = (
            providers
            if providers is not None
            else {
                "youtube": YouTubeChatProvider(),
                "twitch": TwitchChatProvider(),
                "kick": KickChatProvider(),
            }
        )

    def resolve(self, provider):
        try:
            return self.providers[provider]
        except KeyError as error:
            raise ChatUnavailable(
                "Esta origem precisa de um arquivo de chat importado."
            ) from error
