"""Render normalized chat as timed ASS events, independent of its platform."""

from pathlib import Path
from collections import deque
import hashlib
import textwrap

from .chat_models import ChatProfile
from .job_storage import write_text_atomically, write_json_atomically


def ass_escape(value):
    # Untrusted chat cannot inject ASS commands, line breaks or drawing overrides.
    return value.replace("\\", "＼").replace("{", "｛").replace("}", "｝")


def ass_time(seconds):
    ticks = max(0, round(seconds * 100))
    return f"{ticks//360000}:{ticks//6000%60:02}:{ticks//100%60:02}.{ticks%100:02}"


class ChatOverlayRenderer:
    def write(
        self, timeline, start, end, folder, profile, canvas_size, panel_rect=None
    ):
        if not isinstance(profile, ChatProfile):
            profile = ChatProfile.from_dict(profile)
        width, height = canvas_size
        if panel_rect is None:
            from .clip_layout import calculate_composition

            panel_rect = calculate_composition(canvas_size, (16, 9), profile).chat
        panel_width = panel_rect.width
        font_size = max(14, round(min(width * 0.032, panel_width * 0.07)))
        margin = max(6, round(panel_width * 0.04))
        panel_height = panel_rect.height - margin * 2
        characters = max(12, int((panel_width - margin * 2) / (font_size * 0.60)))
        # Both panels have the same height. Fit message rows inside the chat.
        row_height = font_size * 3.6
        row_count = min(profile.max_messages, max(1, int(panel_height / row_height)))
        x = panel_rect.x + margin
        events = []
        duration = end - start
        arrivals = []
        for message in timeline.messages:
            arrival = message.offset + profile.offset_seconds - start
            if arrival < duration and arrival + profile.message_seconds > 0:
                arrivals.append((arrival, message))
        arrivals.sort(key=lambda item: (item[0], item[1].id))
        # Bound visual updates to 10 Hz; archives preserve all messages.
        boundaries = [index / 10 for index in range(int(duration * 10) + 1)]
        if boundaries[-1] < duration:
            boundaries.append(duration)
        rendered_ids = set()
        active = deque(maxlen=row_count)
        cursor = 0
        for left, right in zip(boundaries, boundaries[1:]):
            if right - left < 0.01:
                continue
            while cursor < len(arrivals) and arrivals[cursor][0] <= left + 1e-8:
                active.append(arrivals[cursor])
                cursor += 1
            while active and active[0][0] + profile.message_seconds <= left:
                active.popleft()
            for row, (_, message) in enumerate(active):
                rendered_ids.add(message.id)
                lines = textwrap.wrap(
                    f"{message.user}: {message.text}",
                    characters,
                    break_long_words=True,
                    break_on_hyphens=False,
                )
                if len(lines) > 3:
                    lines = lines[:3]
                    lines[-1] = lines[-1][:-1] + "…"
                text = r"\N".join(ass_escape(line) for line in lines)
                color = message.color.lstrip("#")
                bgr = color[4:6] + color[2:4] + color[:2]
                override = (
                    r"{\an7\pos("
                    + f"{x},{panel_rect.y + margin + round(row * row_height)}"
                    + r")\clip("
                    + f"{panel_rect.x},{panel_rect.y},{panel_rect.x + panel_width},{panel_rect.y + panel_rect.height}"
                    + r")\1c&H"
                    + bgr
                    + r"&}"
                )
                events.append(
                    f"Dialogue: 0,{ass_time(left)},{ass_time(right)},Chat,,0,0,0,,{override}{text}"
                )
        header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Chat,Arial,{font_size},&H00FFFFFF,&H00FFFFFF,&HCC151515,&HCC151515,-1,0,0,0,100,100,0,0,3,3,0,7,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
        folder = Path(folder)
        ass_path = folder / "chat.ass"
        write_text_atomically(ass_path, header + "\n".join(events) + "\n")
        provenance = {
            "schemaVersion": 1,
            "provider": timeline.provider,
            "sourceId": timeline.source_id,
            "timeOrigin": timeline.time_origin,
            "timingMethod": timeline.timing_method,
            "sourceStart": start,
            "sourceEnd": end,
            "offsetSeconds": profile.offset_seconds,
            "status": "ready" if rendered_ids else "empty",
            "messageCount": len(rendered_ids),
            "assPath": str(ass_path.resolve()),
            "timelineStatus": timeline.status,
            "detail": timeline.detail,
            "panel": {
                "x": panel_rect.x,
                "y": panel_rect.y,
                "width": panel_width,
                "height": panel_rect.height,
            },
            "assSha256": hashlib.sha256(ass_path.read_bytes()).hexdigest(),
        }
        write_json_atomically(folder / "chat-overlay.json", provenance)
        return provenance
