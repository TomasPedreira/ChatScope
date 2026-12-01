"""Kick's public visitor chat: current socket discovery and bounded replay paging."""

from datetime import datetime, timezone
import json
import re
import time
from urllib.parse import urlparse, urlencode
from uuid import uuid4

from .chat_models import ChatMessage, ChatTimeline, MAX_MESSAGES
from .chat_providers import ChatProvider, ChatUnavailable, epoch


class KickChatProvider(ChatProvider):
    def _message(self, item, source_epoch):
        sender = item.get("sender") or {}
        identity = sender.get("identity") or {}
        return ChatMessage.from_dict(
            {
                "id": item.get("id"),
                "offset": epoch(item["created_at"]) - source_epoch,
                "user": sender.get("username") or "viewer",
                "text": item.get("content") or "",
                "color": identity.get("color") or identity.get("username_color") or "",
            }
        )

    def collect(self, source, start, end, live, origin_utc, publish, stopped):
        try:
            from curl_cffi.requests import Session
        except ImportError as error:
            raise ChatUnavailable("O chat Kick exige Setup-Kick.ps1.") from error
        parts = urlparse(source["url"]).path.strip("/").split("/")
        if not parts or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", parts[0]):
            raise ChatUnavailable("Canal Kick inválido.")
        session = Session(impersonate="chrome")
        try:

            def get(path):
                response = session.get("https://kick.com" + path, timeout=6)
                response.raise_for_status()
                return response.json()

            channel = get("/api/v2/channels/" + parts[0])
            if type(channel.get("id")) is not int:
                raise ChatUnavailable("Kick não devolveu o ID do canal.")
            if live:
                return self._live(
                    session, channel, source, end - start, origin_utc, publish, stopped
                )
            if len(parts) != 3 or parts[1] != "videos":
                raise ChatUnavailable(
                    "Para este clip Kick, importa um arquivo com tempos relativos ao clip."
                )
            video = get("/api/v1/video/" + parts[2])
            broadcast = video.get("livestream") or {}
            source_epoch = epoch(
                broadcast.get("start_time") or broadcast.get("created_at")
            )
            timeline = ChatTimeline(
                "kick",
                source["id"],
                "source",
                [],
                "partial",
                timing_method="broadcast_wall_clock",
            )
            cursor = datetime.fromtimestamp(
                source_epoch + end, timezone.utc
            ).isoformat()
            seen, cursors = set(), set()
            deadline = time.monotonic() + 100
            publish(timeline)
            for _ in range(250):
                if stopped() or time.monotonic() >= deadline:
                    break
                payload = get(
                    "/api/v2/channels/"
                    + str(channel["id"])
                    + "/messages?"
                    + urlencode({"cursor": cursor})
                )
                data = payload.get("data")
                if not isinstance(data, dict) or not isinstance(
                    data.get("messages"), list
                ):
                    raise ChatUnavailable(
                        "Kick não disponibilizou histórico de chat para este intervalo."
                    )
                batch = data["messages"]
                if not batch:
                    timeline.status = "available"
                    break
                oldest = min(epoch(item["created_at"]) for item in batch)
                # Reject ignored cursors instead of attaching today's live chat to an old VOD.
                if oldest >= source_epoch + end:
                    raise ChatUnavailable(
                        "A Kick devolveu mensagens de outra janela; importa chat guardado."
                    )
                for item in batch:
                    message = self._message(item, source_epoch)
                    if start <= message.offset < end and message.id not in seen:
                        timeline.messages.append(message)
                        seen.add(message.id)
                    if len(timeline.messages) >= MAX_MESSAGES:
                        break
                publish(timeline)
                if len(timeline.messages) >= MAX_MESSAGES:
                    break
                if oldest <= source_epoch + start:
                    timeline.status = "available"
                    break
                cursor = data.get("cursor")
                if not isinstance(cursor, str) or not cursor or cursor in cursors:
                    raise ChatUnavailable(
                        "O histórico Kick não cobre todo o intervalo; importa chat guardado."
                    )
                cursors.add(cursor)
            if timeline.status == "partial":
                timeline.detail = "Histórico Kick parcial; confirmar cobertura."
            publish(timeline, final=True)
        finally:
            session.close()

    def _live(self, session, channel, source, duration, origin_utc, publish, stopped):
        import websocket

        room_id = (channel.get("chatroom") or {}).get("id")
        if type(room_id) is not int:
            raise ChatUnavailable("Kick não devolveu o ID da sala de chat.")
        client_id = str(uuid4())

        def post(path, body):
            response = session.post(
                "https://web.kick.com/api/v1/realtime/" + path,
                json=body,
                headers={"Origin": "https://kick.com"},
                timeout=6,
            )
            response.raise_for_status()
            return response.json().get("data") or {}

        discovery = post(
            "channels/" + str(channel["id"]) + "/chat/connection",
            {
                "client": {"id": client_id, "type": "web"},
                "capabilities": {"accepted_providers": [{"provider": "centrifugo"}]},
            },
        )
        credentials = next(
            (
                item["credentials"]
                for item in discovery.get("connections", [])
                if item.get("provider") == "centrifugo"
            ),
            {},
        )
        socket_url = credentials.get("url") or ""
        parsed = urlparse(socket_url)
        if parsed.scheme != "wss" or not (parsed.hostname or "").endswith(
            ".platform.kick.com"
        ):
            raise ChatUnavailable("A Kick não devolveu um servidor de chat suportado.")
        # A short-lived anonymous visitor token; never written to a file or manifest.
        token = post("auth/connection", {"client_id": client_id}).get("token")
        if not token:
            raise ChatUnavailable("A Kick recusou a ligação anónima ao chat.")
        socket = websocket.create_connection(
            socket_url, timeout=6, origin="https://kick.com"
        )
        timeline = ChatTimeline(
            "kick",
            source["id"],
            "recording",
            [],
            "partial",
            timing_method="capture_wall_clock",
            origin_utc=origin_utc,
        )
        try:
            socket.settimeout(1)
            socket.send(
                json.dumps({"id": 1, "connect": {"token": token, "name": "js"}})
            )
            publish(timeline)
            deadline, seen, subscribed = time.monotonic() + duration + 45, set(), False
            while (
                not stopped()
                and time.monotonic() < deadline
                and len(timeline.messages) < MAX_MESSAGES
            ):
                try:
                    packet = socket.recv()
                except websocket.WebSocketTimeoutException:
                    continue
                if not packet:
                    raise ChatUnavailable("A ligação ao chat Kick foi interrompida.")
                for line in packet.splitlines():
                    frame = json.loads(line)
                    if not frame:
                        socket.send("{}")
                        continue
                    if frame.get("error") or (frame.get("push") or {}).get(
                        "disconnect"
                    ):
                        raise ChatUnavailable(
                            "A Kick interrompeu ou recusou a captura de chat."
                        )
                    if frame.get("id") == 1 and "connect" in frame:
                        socket.send(
                            json.dumps(
                                {
                                    "id": 2,
                                    "subscribe": {"channel": f"chatrooms.{room_id}.v2"},
                                }
                            )
                        )
                    if frame.get("id") == 2 and "subscribe" in frame:
                        subscribed = True
                    data = ((frame.get("push") or {}).get("pub") or {}).get(
                        "data"
                    ) or {}
                    if isinstance(data, str):
                        data = json.loads(data)
                    if data.get("event") not in (
                        r"App\Events\ChatMessageEvent",
                        r"App\Events\ChatMessageSentEvent",
                    ):
                        continue
                    item = data.get("data") or {}
                    if isinstance(item, str):
                        item = json.loads(item)
                    message = self._message(item, origin_utc)
                    if message.id not in seen:
                        timeline.messages.append(message)
                        seen.add(message.id)
                        publish(timeline)
            if subscribed and stopped():
                timeline.status = "available"
            else:
                timeline.detail = "Ligação Kick incompleta; confirmar cobertura."
            publish(timeline, final=True)
        finally:
            socket.close()
