"""Pixel geometry for a centered video and chat group on any output canvas."""

from dataclasses import dataclass, asdict
from typing import ClassVar


def even(value):
    return max(2, int(value) // 2 * 2)


@dataclass(frozen=True)
class FrameRect:
    x: int
    y: int
    width: int
    height: int


@dataclass(frozen=True)
class ClipComposition:
    video: FrameRect
    chat: FrameRect
    canvas_width: int
    canvas_height: int
    mode: ClassVar[str]

    def to_dict(self):
        return {
            "mode": self.mode,
            "video": asdict(self.video),
            "chat": asdict(self.chat),
            "canvas": [self.canvas_width, self.canvas_height],
            "captions": "inside_video_bottom",
        }


class StackedLayout(ClipComposition):
    """Video above chat; equal panel heights and one centered vertical group."""

    mode = "stacked"

    @classmethod
    def calculate(cls, canvas_size, source_size, chat_profile):
        width, height = canvas_size
        source_width, source_height = source_size
        gap = even(min(width, height) * 0.012)
        panel_width = width
        panel_height = even(panel_width * source_height / source_width)
        if panel_height * 2 + gap > height:
            panel_height = even((height - gap) / 2)
            panel_width = min(width, even(panel_height * source_width / source_height))
        left = (width - panel_width) // 2
        top = (height - panel_height * 2 - gap) // 2
        return cls(
            FrameRect(left, top, panel_width, panel_height),
            FrameRect(left, top + panel_height + gap, panel_width, panel_height),
            width,
            height,
        )


class SideBySideLayout(ClipComposition):
    """Explicit legacy layout, retained for saved requests selecting it."""

    mode = "side_by_side"

    @classmethod
    def calculate(cls, canvas_size, source_size, chat_profile):
        width, height = canvas_size
        source_width, source_height = source_size
        gap = even(width * 0.012)
        chat_width = even((width - gap) * chat_profile.width_percent / 100)
        video_width = width - gap - chat_width
        video_height = even(video_width * source_height / source_width)
        if video_height > height:
            scale = height / video_height
            video_width, chat_width, gap = (
                even(value * scale) for value in (video_width, chat_width, gap)
            )
            video_height = min(height, even(video_width * source_height / source_width))
        group_width = video_width + gap + chat_width
        left, top = (width - group_width) // 2, (height - video_height) // 2
        if chat_profile.position == "left":
            chat_x, video_x = left, left + chat_width + gap
        else:
            video_x, chat_x = left, left + video_width + gap
        return cls(
            FrameRect(video_x, top, video_width, video_height),
            FrameRect(chat_x, top, chat_width, video_height),
            width,
            height,
        )


def calculate_composition(canvas_size, source_size, chat_profile):
    layout_type = (
        StackedLayout if chat_profile.layout == "stacked" else SideBySideLayout
    )
    return layout_type.calculate(canvas_size, source_size, chat_profile)
