"""Pixel geometry for a centered video and chat group on any output canvas."""

from dataclasses import dataclass, asdict


def even(value):
    return max(2, int(value) // 2 * 2)


@dataclass(frozen=True)
class FrameRect:
    x: int
    y: int
    width: int
    height: int


@dataclass(frozen=True)
class SideBySideLayout:
    video: FrameRect
    chat: FrameRect
    canvas_width: int
    canvas_height: int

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

    def to_dict(self):
        return {
            "mode": "side_by_side",
            "video": asdict(self.video),
            "chat": asdict(self.chat),
            "canvas": [self.canvas_width, self.canvas_height],
            "captions": "inside_video_bottom",
        }
