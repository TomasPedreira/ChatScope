"""Chat clocks, provider boundaries and real FFmpeg composition."""

import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pipeline.chat_models import ChatProfile, ChatTimeline, ChatMessage
from pipeline.chat_overlay import ChatOverlayRenderer
from pipeline.chat_service import ChatService
from pipeline.youtube_chat_provider import parse_actions
from pipeline.kick_chat_provider import KickChatProvider
from pipeline.twitch_chat_provider import TwitchChatProvider
from pipeline.job_storage import write_json_atomically
from pipeline.video_renderer import FFmpegRenderer
from pipeline.media_tools import run_media_command, resolve_ffmpeg_executable
from pipeline.caption_service import CaptionService
from pipeline.caption_models import TimedTranscript, SubtitleCue
from pipeline.clip_layout import calculate_composition
from pipeline.native_chat_recording import NativeChatRecording, file_sha256


def timeline(provider="youtube", origin="source", messages=None):
    return ChatTimeline(
        provider,
        "video1",
        origin,
        messages
        or [
            ChatMessage("a", 201, "Viewer", "Hello chat", "#FFFF00"),
        ],
    )


class ChatContracts(unittest.TestCase):
    def test_default_layout_stacks_video_above_equal_height_chat(self):
        for canvas in [(1080, 1920), (1920, 1080), (1080, 1080)]:
            for source in [(1920, 1080), (1080, 1920), (900, 3200)]:
                layout = calculate_composition(canvas, source, ChatProfile())
                self.assertEqual(layout.to_dict()["mode"], "stacked")
                self.assertEqual(layout.video.height, layout.chat.height)
                self.assertEqual(layout.video.width, layout.chat.width)
                self.assertEqual(layout.video.x, layout.chat.x)
                self.assertGreater(layout.chat.y, layout.video.y + layout.video.height)
                self.assertLessEqual(
                    abs(layout.video.x * 2 + layout.video.width - canvas[0]), 1
                )
                self.assertLessEqual(
                    abs(
                        layout.video.y + layout.chat.y + layout.chat.height - canvas[1]
                    ),
                    1,
                )
                self.assertLessEqual(layout.chat.y + layout.chat.height, canvas[1])
                self.assertLess(
                    abs(
                        layout.video.width / layout.video.height - source[0] / source[1]
                    ),
                    0.02,
                )

    def test_video_and_chat_share_height_and_are_centered(self):
        for canvas in [(1080, 1920), (1920, 1080), (1080, 1080)]:
            for source in [(1920, 1080), (1080, 1920), (900, 3200)]:
                for side in ["left", "right"]:
                    layout = calculate_composition(
                        canvas,
                        source,
                        ChatProfile.from_dict(
                            {"layout": "side_by_side", "position": side}
                        ),
                    )
                    self.assertEqual(layout.video.height, layout.chat.height)
                    self.assertEqual(layout.video.y, layout.chat.y)
                    self.assertLessEqual(
                        abs(layout.video.y * 2 + layout.video.height - canvas[1]), 1
                    )
                    self.assertLessEqual(layout.video.x + layout.video.width, canvas[0])
                    self.assertLessEqual(layout.chat.x + layout.chat.width, canvas[0])
                    self.assertLessEqual(
                        layout.video.y + layout.video.height, canvas[1]
                    )
                    self.assertLess(
                        abs(
                            layout.video.width / layout.video.height
                            - source[0] / source[1]
                        ),
                        0.02,
                    )

    def test_profile_validation_and_defaults(self):
        self.assertFalse(ChatProfile.from_dict({}).enabled)
        self.assertFalse(ChatProfile.from_dict({"enabled": True}).required)
        for value in (
            {"offsetSeconds": float("nan")},
            {"maxMessages": True},
            {"position": "expression"},
            {"layout": "invalid"},
            {"widthPercent": 100},
            {"messageSeconds": 0},
            {"enabled": "true"},
            {"extra": 1},
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                ChatProfile.from_dict(value)

    def test_normalization_deduplicates_and_rejects_invalid_timestamps(self):
        saved = timeline().to_dict()
        saved["messages"] *= 2
        self.assertEqual(len(ChatTimeline.from_dict(saved).messages), 1)
        saved["messages"][0]["offset"] = float("nan")
        with self.assertRaises(ValueError):
            ChatTimeline.from_dict(saved)

    def test_live_rebase_uses_video_recording_clock(self):
        captured = timeline(
            origin="recording",
            messages=[
                ChatMessage("old", 1, "viewer", "before recording"),
                ChatMessage("kept", 4.5, "viewer", "on video"),
            ],
        )
        captured.origin_utc = 1000
        captured.rebase_recording(1003)
        self.assertEqual([(m.id, m.offset) for m in captured.messages], [("kept", 1.5)])

    def test_archive_source_matching_and_required_policy(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "import.json"
            write_json_atomically(path, timeline().to_dict())
            source = {
                "kind": "youtube",
                "id": "video1",
                "url": "https://youtu.be/video1",
            }
            profile = ChatProfile.from_dict(
                {"enabled": True, "required": True, "archivePath": str(path)}
            )
            result, metadata = ChatService().acquire(source, 200, 205, folder, profile)
            self.assertEqual(len(result.messages), 1)
            self.assertTrue(metadata["archiveSha256"])
            with self.assertRaisesRegex(ValueError, "outra fonte"):
                ChatService().acquire(
                    {**source, "id": "other"}, 200, 205, folder, profile
                )
            optional = ChatProfile(enabled=True, required=False, archive_path=str(path))
            result, metadata = ChatService().acquire(
                {**source, "id": "other"}, 200, 205, folder, optional
            )
            self.assertIsNone(result)
            self.assertEqual(metadata["status"], "unavailable")

    def test_renderer_rejects_missing_empty_or_partial_required_chat(self):
        with TemporaryDirectory() as folder, patch(
            "pipeline.video_renderer.probe_video",
            return_value={"width": 640, "height": 360, "duration": 5, "audio": False},
        ), patch("pipeline.video_renderer.run_media_command") as encode:
            source, output = Path(folder) / "source.mp4", Path(folder) / "clip.mp4"
            profile = {"chatProfile": {"enabled": True, "required": True}}
            with self.assertRaisesRegex(ValueError, "exige chat real"):
                FFmpegRenderer().render(source, output, 0, 5, profile)
            for status, messages in [
                ("available", []),
                ("partial", [ChatMessage("x", 1, "viewer", "real text")]),
            ]:
                chat = ChatTimeline("youtube", "video1", "source", messages, status)
                with self.assertRaisesRegex(ValueError, "gravação original"):
                    FFmpegRenderer().render(
                        source,
                        output,
                        0,
                        5,
                        profile,
                        chat_overlay={
                            "timeline": chat,
                            "start": 0,
                            "end": 5,
                            "profile": {"enabled": True},
                        },
                    )
            encode.assert_not_called()
            self.assertFalse(output.exists())

    def test_overlay_offsets_warmup_and_ass_injection(self):
        with TemporaryDirectory() as folder:
            chat = timeline(
                messages=[
                    ChatMessage("warm", 199, "viewer", r"{\pos(0,0)} test"),
                    ChatMessage("future", 210, "viewer", "must not appear"),
                ]
            )
            ChatOverlayRenderer().write(
                chat, 200, 205, folder, {"offsetSeconds": 0}, (1080, 1920)
            )
            ass = (Path(folder) / "chat.ass").read_text(encoding="utf-8")
            self.assertIn("｛＼pos(0,0)｝", ass)
            self.assertNotIn("must not appear", ass)
            self.assertIn("0:00:00.00", ass)
            meta = ChatOverlayRenderer().write(
                chat, 200, 205, folder, {"offsetSeconds": 10}, (1080, 1920)
            )
            self.assertEqual(meta["messageCount"], 0)

    def test_chat_from_another_recording_of_same_channel_is_rejected(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "chat.json"
            chat = timeline(
                origin="recording", messages=[ChatMessage("id", 1, "viewer", "message")]
            )
            chat.origin_utc = 1000
            write_json_atomically(path, chat.to_dict())
            source = {
                "kind": "youtube_live",
                "id": "video1",
                "url": "https://youtu.be/video1",
            }
            profile = ChatProfile.from_dict(
                {"enabled": True, "required": True, "archivePath": str(path)}
            )
            with self.assertRaisesRegex(ValueError, "outra gravação"):
                ChatService().acquire(
                    source, 0, 5, folder, profile, recording_started_at=2000
                )

    def test_busy_chat_visual_work_is_bounded(self):
        with TemporaryDirectory() as folder:
            chat = timeline(
                messages=[
                    ChatMessage(str(i), 200 + i / 10000, "viewer", "hello")
                    for i in range(50000)
                ]
            )
            ChatOverlayRenderer().write(chat, 200, 205, folder, {}, (1080, 1920))
            ass = (Path(folder) / "chat.ass").read_text(encoding="utf-8")
            self.assertLessEqual(ass.count("Dialogue:"), 50 * 6)
            self.assertLess(len(ass), 150000)

    def test_youtube_adapter_preserves_source_times(self):
        item = {
            "addChatItemAction": {
                "item": {
                    "liveChatTextMessageRenderer": {
                        "id": "id",
                        "authorName": {"simpleText": "Viewer"},
                        "message": {"runs": [{"text": "actual text"}]},
                        "timestampUsec": "1001000000",
                    }
                }
            }
        }
        messages, latest, deleted = parse_actions(
            [
                {
                    "replayChatItemAction": {
                        "videoOffsetTimeMsec": "201250",
                        "actions": [item],
                    }
                }
            ],
            False,
            0,
        )
        self.assertEqual(messages[0].offset, 201.25)
        self.assertEqual(latest, 201.25)
        messages, _, _ = parse_actions([item], True, 1000)
        self.assertEqual(messages[0].offset, 1)
        _, _, deleted = parse_actions(
            [{"removeChatItemAction": {"targetItemId": "id"}}], True, 0
        )
        self.assertEqual(deleted, {"id"})

    def test_kick_replay_uses_broadcast_epoch_not_download_time(self):
        class FakeSession:
            def __init__(self, **kwargs):
                pass

            def get(self, url, **kwargs):
                if "/messages?" in url:
                    value = {
                        "data": {
                            "messages": [
                                {
                                    "id": "one",
                                    "created_at": "2026-01-01T00:03:21Z",
                                    "sender": {"username": "viewer"},
                                    "content": "[emote:123:KEKW]",
                                },
                                {
                                    "id": "before",
                                    "created_at": "2026-01-01T00:03:19Z",
                                    "sender": {},
                                    "content": "outside",
                                },
                            ]
                        }
                    }
                elif "/channels/" in url:
                    value = {"id": 12}
                elif "/video/" in url:
                    value = {"livestream": {"created_at": "2026-01-01T00:00:00Z"}}
                else:
                    value = {
                        "data": {
                            "messages": [
                                {
                                    "id": "one",
                                    "created_at": "2026-01-01T00:03:21Z",
                                    "sender": {"username": "viewer"},
                                    "content": "[emote:123:KEKW]",
                                },
                                {
                                    "id": "end",
                                    "created_at": "2026-01-01T00:03:30Z",
                                    "sender": {},
                                    "content": "outside",
                                },
                            ]
                        }
                    }
                return SimpleNamespace(
                    raise_for_status=lambda: None, json=lambda: value
                )

            def close(self):
                pass

        results = []
        with patch("curl_cffi.requests.Session", FakeSession):
            KickChatProvider().collect(
                {"url": "https://kick.com/channel/videos/uuid", "id": "video1"},
                200,
                205,
                False,
                0,
                lambda value, **kwargs: results.append(value),
                lambda: False,
            )
        self.assertEqual(results[-1].messages[0].offset, 201)
        self.assertEqual(results[-1].messages[0].text, "KEKW")
        self.assertEqual(results[-1].status, "available")

    def test_twitch_replay_does_not_depend_on_video_metadata_queries(self):
        class FakeSession:
            def post(self, url, json, **kwargs):
                self.operation = json["operationName"]
                value = {
                    "data": {
                        "video": {
                            "comments": {
                                "edges": [
                                    {
                                        "node": {
                                            "id": "one",
                                            "contentOffsetSeconds": 201,
                                            "commenter": {"displayName": "viewer"},
                                            "message": {
                                                "fragments": [{"text": "real replay"}]
                                            },
                                        }
                                    },
                                ],
                                "pageInfo": {"hasNextPage": False},
                            }
                        }
                    }
                }
                return SimpleNamespace(
                    raise_for_status=lambda: None, json=lambda: value
                )

            def close(self):
                pass

        session, results = FakeSession(), []
        with patch("requests.Session", return_value=session):
            TwitchChatProvider().collect(
                {"url": "https://www.twitch.tv/videos/video1", "id": "video1"},
                200,
                205,
                False,
                0,
                lambda value, **kwargs: results.append(value),
                lambda: False,
            )
        self.assertEqual(session.operation, "VideoCommentsByOffsetOrCursor")
        self.assertEqual(results[-1].messages[0].offset, 201)
        self.assertEqual(results[-1].status, "available")

    def test_twitch_live_uses_secure_socket_and_recording_clock(self):
        results = []
        socket = SimpleNamespace(
            settimeout=lambda value: None,
            send=lambda value: None,
            recv=lambda: "@id=one;display-name=viewer;tmi-sent-ts=1001000;color=#ABCDEF :u!u@u PRIVMSG #example :live text",
            close=lambda: None,
        )
        with patch("websocket.create_connection", return_value=socket) as connection:
            TwitchChatProvider().collect(
                {"url": "https://www.twitch.tv/example", "id": "example"},
                0,
                5,
                True,
                1000,
                lambda value, **kwargs: results.append(value),
                lambda: bool(results and results[-1].messages),
            )
        self.assertTrue(connection.call_args.args[0].startswith("wss://"))
        self.assertEqual(results[-1].messages[0].offset, 1)
        self.assertEqual(results[-1].status, "available")

    def test_kick_live_discovers_socket_and_keeps_guest_token_out_of_archive(self):
        frames = iter(
            [
                json.dumps({"id": 1, "connect": {"client": "example"}}),
                json.dumps({"id": 2, "subscribe": {}}),
                json.dumps(
                    {
                        "push": {
                            "pub": {
                                "data": {
                                    "event": r"App\Events\ChatMessageEvent",
                                    "data": json.dumps(
                                        {
                                            "id": "one",
                                            "created_at": "1970-01-01T00:16:41Z",
                                            "sender": {"username": "viewer"},
                                            "content": "message",
                                        }
                                    ),
                                }
                            }
                        }
                    }
                ),
            ]
        )
        socket = SimpleNamespace(
            settimeout=lambda value: None,
            send=lambda value: None,
            recv=lambda: next(frames),
            close=lambda: None,
        )

        class FakeSession:
            def post(self, url, **kwargs):
                value = (
                    {"data": {"token": "test-guest-value"}}
                    if "auth/connection" in url
                    else {
                        "data": {
                            "connections": [
                                {
                                    "provider": "centrifugo",
                                    "credentials": {
                                        "url": "wss://realtime.us-east-1.platform.kick.com/connection/websocket"
                                    },
                                }
                            ]
                        }
                    }
                )
                return SimpleNamespace(
                    raise_for_status=lambda: None, json=lambda: value
                )

        results = []
        with patch("websocket.create_connection", return_value=socket):
            KickChatProvider()._live(
                FakeSession(),
                {"id": 12, "chatroom": {"id": 34}},
                {"id": "example"},
                5,
                1000,
                lambda value, **kwargs: results.append(value),
                lambda: bool(results and results[-1].messages),
            )
        self.assertEqual(results[-1].messages[0].offset, 1)
        self.assertEqual(results[-1].status, "available")
        self.assertNotIn("test-guest-value", json.dumps(results[-1].to_dict()))


class ChatRendering(unittest.TestCase):
    def test_real_video_chat_appears_and_expires_at_correct_clip_time(self):
        with TemporaryDirectory() as folder:
            folder = Path(folder)
            source = folder / "source.mp4"
            output = folder / "clip.mp4"
            ffmpeg = resolve_ffmpeg_executable()
            run_media_command(
                [
                    ffmpeg,
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=c=black:s=640x360:r=10",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=440:sample_rate=16000",
                    "-t",
                    "5",
                    "-c:v",
                    "libx264",
                    "-c:a",
                    "aac",
                    "-threads",
                    "2",
                    str(source),
                ]
            )
            chat = timeline()
            original_chat = Path(folder) / "original-chat.mp4"
            run_media_command([ffmpeg,"-v","error","-f","lavfi","-i","color=c=black:s=640x360:r=10","-t","5","-vf","drawbox=x=20:y=30:w=240:h=40:color=white:t=fill:enable='between(t,1,2.5)'","-c:v","libx264","-threads","2",str(original_chat)])
            recording = NativeChatRecording("youtube", "video1", "source", 200, 205, original_chat, file_sha256(original_chat), "external_recording", "https://www.youtube.com/watch?v=video1")

            class FixtureTranscriber:
                def transcribe(self, audio, profile):
                    return TimedTranscript(
                        source_language="en",
                        language="en",
                        segments=(SubtitleCue(0.1, 4.9, "Caption and chat together"),),
                        provider="test-fixture",
                        model="fixture",
                        task="transcribe",
                    )

            metadata = FFmpegRenderer(
                CaptionService(transcriber=FixtureTranscriber())
            ).render(
                source,
                output,
                0,
                5,
                {
                    "aspect": "9:16",
                    "captions": True,
                    "captionProfile": {"style": "plain", "sourceLanguage": "en"},
                    "chatProfile": {"enabled": True},
                },
                chat_overlay={
                    "recording": recording,
                    "source": {"kind": "youtube", "id": "video1"},
                    "start": 200,
                    "end": 205,
                    "profile": {"messageSeconds": 1.5},
                },
            )
            panel = metadata["chat"]["panel"]

            def white_pixels(seconds, x, y, width, height):
                pixels = run_media_command(
                    [
                        ffmpeg,
                        "-v",
                        "error",
                        "-ss",
                        str(seconds),
                        "-i",
                        str(output),
                        "-vf",
                        f"crop={width}:{height}:{x}:{y}",
                        "-frames:v",
                        "1",
                        "-f",
                        "rawvideo",
                        "-pix_fmt",
                        "gray",
                        "pipe:1",
                    ]
                )
                return sum(pixel > 190 for pixel in pixels)

            samples = [
                white_pixels(t, panel["x"], panel["y"], panel["width"], panel["height"])
                for t in (0.5, 1.5, 4)
            ]
            self.assertEqual(samples[0], 0)
            self.assertGreater(samples[1], 0)
            self.assertEqual(samples[2], 0)
            video = metadata["composition"]["video"]
            self.assertEqual(metadata["composition"]["mode"], "stacked")
            self.assertEqual(video["height"], panel["height"])
            self.assertGreater(panel["y"], video["y"] + video["height"])
            caption_pixels = white_pixels(
                1.5,
                video["x"],
                video["y"] + video["height"] // 2,
                video["width"],
                video["height"] // 2,
            )
            self.assertGreater(caption_pixels, 0)
            self.assertEqual(white_pixels(1.5, 0, 0, 1080, 200), 0)
            self.assertEqual(metadata["chat"]["appearance"], "native")
            self.assertTrue(metadata["chat"]["layerSha256"])
            self.assertEqual(metadata["captions"]["status"], "ready")
            self.assertEqual((metadata["width"], metadata["height"]), (1080, 1920))


if __name__ == "__main__":
    unittest.main()
