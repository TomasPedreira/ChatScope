"""Bounded YouTube chat continuations using the pinned yt-dlp page parsers."""

import copy
import time
from urllib.parse import urlencode

from .chat_models import ChatMessage, ChatTimeline, MAX_MESSAGES
from .chat_providers import ChatProvider, ChatUnavailable


def rendered_text(value):
    if not isinstance(value, dict):
        return ""
    if "simpleText" in value:
        return value["simpleText"]
    parts = []
    for run in value.get("runs", []):
        emoji = run.get("emoji") or {}
        parts.append(run.get("text") or (emoji.get("shortcuts") or [""])[0])
    return "".join(parts)


def parse_actions(actions, live, origin_utc):
    """Return real text messages, the latest replay offset and deleted IDs."""
    messages, latest, deleted = [], None, set()
    for action in actions:
        replay = action.get("replayChatItemAction")
        offset = None
        if replay is not None:
            offset = float(replay.get("videoOffsetTimeMsec", 0)) / 1000
            latest = max(latest or 0, offset)
            items = replay.get("actions", [])
        else:
            items = [action]
        for item in items:
            removed = item.get("markChatItemAsDeletedAction") or item.get(
                "removeChatItemAction"
            )
            if removed:
                deleted.add(removed.get("targetItemId"))
            renderer_item = (item.get("addChatItemAction") or {}).get("item") or {}
            renderer = renderer_item.get(
                "liveChatTextMessageRenderer"
            ) or renderer_item.get("liveChatPaidMessageRenderer")
            if not renderer:
                continue
            if live:
                if not renderer.get("timestampUsec"):
                    continue
                message_offset = float(renderer["timestampUsec"]) / 1e6 - origin_utc
            else:
                if offset is None:
                    continue
                message_offset = offset
            text = rendered_text(renderer.get("message") or {})
            if text:
                messages.append(
                    ChatMessage.from_dict(
                        {
                            "id": renderer.get("id"),
                            "offset": message_offset,
                            "user": rendered_text(renderer.get("authorName") or {})
                            or "viewer",
                            "text": text,
                        }
                    )
                )
    return messages, latest, deleted


class YouTubeChatProvider(ChatProvider):
    def collect(self, source, start, end, live, origin_utc, publish, stopped):
        import requests
        from yt_dlp import YoutubeDL
        from yt_dlp.extractor.youtube import YoutubeBaseInfoExtractor

        timeline = ChatTimeline(
            "youtube",
            source["id"],
            "recording" if live else "source",
            [],
            "partial",
            timing_method="capture_wall_clock" if live else "source_offsets",
            origin_utc=origin_utc if live else None,
        )
        session = requests.Session()
        deadline = time.monotonic() + (end - start + 45 if live else 100)
        try:
            with YoutubeDL({"quiet": True, "no_warnings": True}) as client:
                parser = YoutubeBaseInfoExtractor(client)
                response = session.get(source["url"], timeout=6)
                response.raise_for_status()
                initial = parser.extract_yt_initial_data(source["id"], response.text)
                config = parser.extract_ytcfg(source["id"], response.text)
                try:
                    renderer = initial["contents"]["twoColumnWatchNextResults"][
                        "conversationBar"
                    ]["liveChatRenderer"]
                    continuation = renderer["continuations"][0][
                        "reloadContinuationData"
                    ]["continuation"]
                    context = config["INNERTUBE_CONTEXT"]
                except (KeyError, IndexError, TypeError) as error:
                    raise ChatUnavailable(
                        "O YouTube não disponibilizou live chat/replay para este vídeo."
                    ) from error
                visitor = (context.get("client") or {}).get("visitorData")
                headers = parser.generate_api_headers(
                    ytcfg=config, visitor_data=visitor
                )
                headers["Content-Type"] = "application/json"
                api_name = "get_live_chat" if live else "get_live_chat_replay"
                api_url = "https://www.youtube.com/youtubei/v1/live_chat/" + api_name
                if config.get("INNERTUBE_API_KEY"):
                    api_url += "?" + urlencode({"key": config["INNERTUBE_API_KEY"]})
                seen, replay_offset = set(), start
                selected_all = False
                publish(timeline)
                for _ in range(2500 if live else 250):
                    if stopped() or time.monotonic() >= deadline:
                        break
                    body = {
                        "context": copy.deepcopy(context),
                        "continuation": continuation,
                    }
                    if not live:
                        body["currentPlayerState"] = {
                            "playerOffsetMs": str(round(replay_offset * 1000))
                        }
                    response = session.post(
                        api_url, json=body, headers=headers, timeout=6
                    )
                    response.raise_for_status()
                    payload = response.json()
                    chat = (payload.get("continuationContents") or {}).get(
                        "liveChatContinuation"
                    )
                    if not isinstance(chat, dict):
                        raise ChatUnavailable(
                            "O YouTube devolveu um formato de chat não suportado."
                        )
                    selector = (
                        (
                            (chat.get("header") or {}).get("liveChatHeaderRenderer")
                            or {}
                        ).get("viewSelector")
                        or {}
                    ).get("sortFilterSubMenuRenderer") or {}
                    options = selector.get("subMenuItems") or []
                    if not selected_all and len(options) > 1:
                        reload = (options[1].get("continuation") or {}).get(
                            "reloadContinuationData"
                        ) or {}
                        if reload.get("continuation"):
                            continuation = reload["continuation"]
                            selected_all = True
                            continue
                    messages, latest, deleted = parse_actions(
                        chat.get("actions", []), live, origin_utc
                    )
                    if deleted:
                        timeline.messages = [
                            message
                            for message in timeline.messages
                            if message.id not in deleted
                        ]
                    for message in messages:
                        if message.id not in seen and (
                            live or start <= message.offset < end
                        ):
                            timeline.messages.append(message)
                            seen.add(message.id)
                        if len(timeline.messages) >= MAX_MESSAGES:
                            break
                    publish(timeline)
                    if len(timeline.messages) >= MAX_MESSAGES:
                        break
                    if latest is not None:
                        replay_offset = max(replay_offset, latest)
                        if latest >= end and not live:
                            timeline.status = "available"
                            break
                    next_data = None
                    for item in chat.get("continuations", []):
                        for key in (
                            "liveChatReplayContinuationData",
                            "invalidationContinuationData",
                            "timedContinuationData",
                            "reloadContinuationData",
                        ):
                            if key in item:
                                next_data = item[key]
                                break
                        if next_data:
                            break
                    if not next_data or not next_data.get("continuation"):
                        timeline.status = "partial" if live else "available"
                        break
                    continuation = next_data["continuation"]
                    delay = min(
                        5, max(0.1, float(next_data.get("timeoutMs", 100)) / 1000)
                    )
                    if live:
                        until = time.monotonic() + delay
                        while not stopped() and time.monotonic() < until:
                            time.sleep(0.1)
                if live and stopped():
                    timeline.status = "available"
                if timeline.status == "partial":
                    timeline.detail = (
                        "Limite de aquisição YouTube atingido; chat parcial."
                    )
                publish(timeline, final=True)
        finally:
            session.close()
