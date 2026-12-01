"""Twitch replay through the existing GQL contract; live chat through public WSS."""

import json
import re
import time
from urllib.parse import urlparse

from .chat_models import ChatTimeline, ChatMessage, MAX_MESSAGES
from .chat_providers import ChatProvider, ChatUnavailable

CLIENT_ID = "kd1unb4b3q4t58fwlpcbzcbnm76a8fp"  # public client, not a credential
COMMENTS_HASH = "b70a3591ff0f4e0313d126c6a1502d79a1c02baebb288227c582044aa76adf6a"


class TwitchChatProvider(ChatProvider):
    def collect(self, source, start, end, live, origin_utc, publish, stopped):
        if live:
            return self._live(source, end - start, origin_utc, publish, stopped)
        import requests

        session = requests.Session()
        timeline = ChatTimeline("twitch", source["id"], "source", [], "partial")

        def gql(payload):
            response = session.post(
                "https://gql.twitch.tv/gql",
                json=payload,
                headers={"Client-ID": CLIENT_ID},
                timeout=6,
            )
            response.raise_for_status()
            result = response.json()
            if result.get("errors"):
                raise ChatUnavailable("A Twitch recusou a leitura do replay de chat.")
            return result.get("data") or {}

        try:
            video_id, video_offset = source["id"], 0.0
            url = urlparse(source["url"])
            parts = url.path.strip("/").split("/")
            if url.hostname == "clips.twitch.tv" or "clip" in parts:
                slug = parts[-1]
                clip = (
                    gql(
                        {
                            "query": "query($slug:ID!){clip(slug:$slug){videoOffsetSeconds video{id}}}",
                            "variables": {"slug": slug},
                        }
                    ).get("clip")
                    or {}
                )
                video_id = (clip.get("video") or {}).get("id")
                video_offset = clip.get("videoOffsetSeconds")
                if video_id is None or video_offset is None:
                    raise ChatUnavailable(
                        "O VOD de origem do clip Twitch não tem replay disponível."
                    )
            elif "videos" in parts:
                video_id = parts[-1]
            cursor, cursors, seen = None, set(), set()
            deadline = time.monotonic() + 100
            publish(timeline)
            for _ in range(250):
                if stopped() or time.monotonic() >= deadline:
                    break
                variables = {"videoID": video_id}
                variables.update(
                    {"cursor": cursor}
                    if cursor
                    else {"contentOffsetSeconds": int(max(0, start + video_offset))}
                )
                video = (
                    gql(
                        {
                            "operationName": "VideoCommentsByOffsetOrCursor",
                            "variables": variables,
                            "extensions": {
                                "persistedQuery": {
                                    "version": 1,
                                    "sha256Hash": COMMENTS_HASH,
                                }
                            },
                        }
                    ).get("video")
                    or {}
                )
                comments = video.get("comments")
                if not isinstance(comments, dict) or not isinstance(
                    comments.get("edges"), list
                ):
                    raise ChatUnavailable(
                        "O replay Twitch não está disponível para este VOD."
                    )
                reached_end = False
                for edge in comments["edges"]:
                    node = edge["node"]
                    offset = float(node["contentOffsetSeconds"]) - video_offset
                    reached_end |= offset >= end
                    if not start <= offset < end or node["id"] in seen:
                        continue
                    message = node.get("message") or {}
                    timeline.messages.append(
                        ChatMessage.from_dict(
                            {
                                "id": node["id"],
                                "offset": offset,
                                "user": (node.get("commenter") or {}).get("displayName")
                                or "viewer",
                                "text": "".join(
                                    fragment.get("text", "")
                                    for fragment in message.get("fragments", [])
                                ),
                                "color": message.get("userColor") or "",
                            }
                        )
                    )
                    seen.add(node["id"])
                    if len(timeline.messages) >= MAX_MESSAGES:
                        break
                publish(timeline)
                if len(timeline.messages) >= MAX_MESSAGES:
                    break
                if reached_end or not comments.get("pageInfo", {}).get(
                    "hasNextPage", False
                ):
                    timeline.status = "available"
                    break
                cursor = (
                    comments["edges"][-1].get("cursor") if comments["edges"] else None
                )
                if not cursor or cursor in cursors:
                    raise ChatUnavailable("A paginação do replay Twitch não avançou.")
                cursors.add(cursor)
            if timeline.status == "partial":
                timeline.detail = "Limite de aquisição atingido; chat parcial."
            publish(timeline, final=True)
        finally:
            session.close()

    def _live(self, source, duration, origin_utc, publish, stopped):
        import websocket

        channel = urlparse(source["url"]).path.strip("/").split("/")[0]
        if not re.fullmatch(r"[a-zA-Z0-9_]{1,25}", channel):
            raise ChatUnavailable("Canal Twitch inválido.")
        timeline = ChatTimeline(
            "twitch",
            source["id"],
            "recording",
            [],
            "partial",
            timing_method="capture_wall_clock",
            origin_utc=origin_utc,
        )
        socket = websocket.create_connection(
            "wss://irc-ws.chat.twitch.tv:443",
            timeout=6,
            origin="https://www.twitch.tv",
        )
        try:
            socket.settimeout(1)
            socket.send(
                "CAP REQ :twitch.tv/tags twitch.tv/commands\r\n"
                "NICK justinfan86753\r\nJOIN #" + channel.lower() + "\r\n"
            )
            publish(timeline)
            deadline = time.monotonic() + duration + 45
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
                    raise ChatUnavailable("A ligação IRC Twitch foi interrompida.")
                for line in packet.splitlines():
                    if line.startswith("PING "):
                        socket.send("PONG " + line[5:] + "\r\n")
                    match = re.match(r"^@([^ ]+) :[^ ]+ PRIVMSG #[^ ]+ :(.*)$", line)
                    if not match:
                        continue
                    tags = dict(
                        item.split("=", 1)
                        for item in match[1].split(";")
                        if "=" in item
                    )
                    stamp = float(tags.get("tmi-sent-ts") or time.time() * 1000) / 1000
                    timeline.messages.append(
                        ChatMessage.from_dict(
                            {
                                "id": tags.get("id"),
                                "offset": stamp - origin_utc,
                                "user": tags.get("display-name", "viewer").replace(
                                    r"\s", " "
                                ),
                                "text": match[2],
                                "color": tags.get("color", ""),
                            }
                        )
                    )
                    publish(timeline)
            if stopped():
                timeline.status = "available"
            else:
                timeline.detail = "Limite de aquisição atingido; chat parcial."
            publish(timeline, final=True)
        finally:
            socket.close()
