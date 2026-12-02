"""Platform-neutral chat timelines and overlay preferences."""

from dataclasses import dataclass, asdict
import hashlib
import math
import re

MAX_MESSAGES = 50000


@dataclass(frozen=True)
class ChatProfile:
    enabled: bool = False
    layout: str = "stacked"
    appearance: str = "native"
    position: str = "right"
    width_percent: int = 30
    max_messages: int = 6
    message_seconds: float = 8.0
    offset_seconds: float = 0.0
    required: bool = False
    archive_path: str | None = None

    @classmethod
    def from_dict(cls, value):
        names = {
            "enabled": "enabled",
            "layout": "layout",
            "appearance": "appearance",
            "position": "position",
            "widthPercent": "width_percent",
            "maxMessages": "max_messages",
            "messageSeconds": "message_seconds",
            "offsetSeconds": "offset_seconds",
            "required": "required",
            "archivePath": "archive_path",
        }
        if not isinstance(value, dict) or set(value) - names.keys():
            raise ValueError("Perfil de chat inválido.")
        profile = cls(**{names[key]: item for key, item in value.items()})
        if (
            type(profile.enabled) is not bool
            or profile.appearance != "native"
            or profile.layout not in ("stacked", "side_by_side")
            or type(profile.required) is not bool
            or profile.position not in ("left", "right")
            or type(profile.width_percent) is not int
            or not 20 <= profile.width_percent <= 60
            or type(profile.max_messages) is not int
            or not 1 <= profile.max_messages <= 10
            or any(
                type(v) not in (int, float) or not math.isfinite(v)
                for v in (profile.message_seconds, profile.offset_seconds)
            )
            or not 1 <= profile.message_seconds <= 30
            or not -120 <= profile.offset_seconds <= 120
            or (
                profile.archive_path is not None
                and (
                    not isinstance(profile.archive_path, str)
                    or not profile.archive_path.strip()
                )
            )
        ):
            raise ValueError("Perfil de chat inválido.")
        return profile


def clean_text(value, limit=500):
    if not isinstance(value, str):
        raise ValueError("Texto de chat inválido.")
    # Keep emote names as readable text. External emote images are not fetched.
    value = re.sub(r"\[emote:\d+:([^\]]+)\]", r"\1", value)
    return " ".join("".join(c for c in value if c >= " ").split())[:limit]


@dataclass(frozen=True)
class ChatMessage:
    id: str
    offset: float
    user: str
    text: str
    color: str = "#8ED8FF"

    @classmethod
    def from_dict(cls, item):
        offset = item.get("offset")
        if type(offset) not in (int, float) or not math.isfinite(offset):
            raise ValueError("Mensagem de chat sem timestamp válido.")
        user = clean_text(item.get("user", ""), 60) or "viewer"
        text = clean_text(item.get("text", ""))
        color = item.get("color", "")
        if not isinstance(color, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
            color = "#8ED8FF"
        identity = (
            item.get("id")
            or hashlib.sha256(f"{offset}\0{user}\0{text}".encode()).hexdigest()[:24]
        )
        if not isinstance(identity, str) or len(identity) > 200:
            raise ValueError("Identificador de chat inválido.")
        return cls(identity, float(offset), user, text, color)


@dataclass
class ChatTimeline:
    provider: str
    source_id: str
    time_origin: str
    messages: list[ChatMessage]
    status: str = "available"
    detail: str = ""
    timing_method: str = "source_offsets"
    origin_utc: float | None = None

    @classmethod
    def from_dict(cls, value):
        if (
            not isinstance(value, dict)
            or value.get("schemaVersion") != 1
            or value.get("provider") not in ("twitch", "youtube", "kick", "local")
            or not isinstance(value.get("sourceId"), str)
            or value.get("timeOrigin") not in ("source", "recording")
            or not isinstance(value.get("messages"), list)
            or len(value["messages"]) > MAX_MESSAGES
        ):
            raise ValueError("Arquivo de chat inválido.")
        messages, seen = [], set()
        for item in value["messages"]:
            message = ChatMessage.from_dict(item)
            if message.text and message.id not in seen:
                messages.append(message)
                seen.add(message.id)
        messages.sort(key=lambda message: (message.offset, message.id))
        origin = value.get("originUtc")
        if origin is not None and (
            type(origin) not in (int, float) or not math.isfinite(origin)
        ):
            raise ValueError("Origem temporal do chat inválida.")
        return cls(
            value["provider"],
            value["sourceId"],
            value["timeOrigin"],
            messages,
            value.get("status", "available"),
            clean_text(value.get("detail", ""), 600),
            value.get("timingMethod", "source_offsets"),
            origin,
        )

    def to_dict(self):
        return {
            "schemaVersion": 1,
            "provider": self.provider,
            "sourceId": self.source_id,
            "timeOrigin": self.time_origin,
            "status": self.status,
            "detail": self.detail,
            "timingMethod": self.timing_method,
            "originUtc": self.origin_utc,
            "messages": [asdict(message) for message in self.messages],
        }

    def rebase_recording(self, recording_started_at):
        if self.time_origin != "recording" or self.origin_utc is None:
            raise ValueError("Falta a origem UTC da captura de chat.")
        shift = self.origin_utc - recording_started_at
        self.messages = [
            ChatMessage(m.id, m.offset + shift, m.user, m.text, m.color)
            for m in self.messages
            if m.offset + shift >= 0
        ]
        self.origin_utc = recording_started_at
