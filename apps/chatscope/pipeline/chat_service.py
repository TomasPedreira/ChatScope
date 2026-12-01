"""Chat acquisition lifecycle, reusable archives and source/timeline validation."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

from .chat_models import ChatProfile, ChatTimeline
from .job_storage import write_json_atomically


def read_chat_archive(path):
    path = Path(path).resolve(strict=True)
    if not path.is_file() or path.stat().st_size > 32 * 1024 * 1024:
        raise ValueError("O arquivo de chat deve ser JSON local até 32 MB.")
    return ChatTimeline.from_dict(json.loads(path.read_text(encoding="utf-8-sig")))


class ChatAcquisition:
    def __init__(self, source, provider, start, end, folder, live=False):
        self.destination = Path(folder) / "chat-source.json"
        self.destination.parent.mkdir(parents=True, exist_ok=True)
        self.stop_file = self.destination.with_suffix(".stop")
        self.stop_file.unlink(missing_ok=True)
        self.live = live
        self.request = {
            "source": source,
            "provider": provider,
            "start": start,
            "end": end,
            "live": live,
            "originUtc": time.time(),
            "destination": str(self.destination.resolve()),
        }
        self.process = None

    def start(self):
        runtime = str(Path(__file__).resolve().parents[1])
        self.process = subprocess.Popen(
            [
                sys.executable,
                "-I",
                "-X",
                "utf8",
                "-u",
                "-c",
                "import runpy,sys;sys.path.insert(0,sys.argv[1]);runpy.run_module('pipeline.chat_fetch',run_name='__main__')",
                runtime,
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=0x08000000 if sys.platform == "win32" else 0,
        )
        self.process.stdin.write(json.dumps(self.request).encode())
        self.process.stdin.close()
        return self

    def finish(self, recording_started_at=None):
        try:
            if self.live:
                self.stop_file.touch()
            try:
                self.process.wait(timeout=8 if self.live else 110)
            except subprocess.TimeoutExpired:
                self.process.terminate()
                self.process.wait(timeout=5)
            if not self.destination.exists():
                raise ValueError("O chat não respondeu dentro do limite.")
            timeline = read_chat_archive(self.destination)
            if self.live:
                timeline.rebase_recording(recording_started_at)
                write_json_atomically(self.destination, timeline.to_dict())
            return timeline
        finally:
            self.close()

    def close(self):
        if self.process is not None and self.process.poll() is None:
            self.process.kill()
            self.process.wait(timeout=5)


class ChatService:
    def acquire(
        self,
        source,
        start,
        end,
        folder,
        profile,
        cached_path=None,
        inline=None,
        recording_started_at=None,
    ):
        if not isinstance(profile, ChatProfile):
            profile = ChatProfile.from_dict(profile)
        provider = source["kind"].removesuffix("_live")
        if provider in ("vod", "clip", "live"):
            provider = "twitch"
        expected_origin = "recording" if source["kind"].endswith("_live") else "source"
        try:
            archive_path = profile.archive_path or cached_path
            if archive_path:
                timeline = read_chat_archive(archive_path)
            elif inline is not None:
                timeline = ChatTimeline.from_dict(inline)
            elif expected_origin == "recording" or source["kind"] == "live":
                raise ValueError(
                    "Este live não tem chat capturado. Ativa Chat antes de analisar ou importa um arquivo."
                )
            else:
                acquisition = ChatAcquisition(
                    source,
                    provider,
                    max(0, start - profile.message_seconds - profile.offset_seconds),
                    end - profile.offset_seconds,
                    folder,
                ).start()
                timeline = acquisition.finish()
            if (
                timeline.provider != provider
                or timeline.source_id != str(source["id"])
                or timeline.time_origin != expected_origin
            ):
                raise ValueError(
                    "O arquivo de chat pertence a outra fonte ou timeline."
                )
            if expected_origin == "recording" and (
                recording_started_at is None
                or timeline.origin_utc is None
                or abs(timeline.origin_utc - recording_started_at) > 0.001
            ):
                raise ValueError(
                    "O arquivo de chat pertence a outra gravação deste canal."
                )
            if timeline.status not in ("available", "partial"):
                raise ValueError(timeline.detail or "Chat indisponível.")
            # Store only this clip's evidence, including warm-up messages.
            timeline.messages = [
                message
                for message in timeline.messages
                if start - profile.message_seconds
                <= message.offset + profile.offset_seconds
                < end
            ]
            archive = Path(folder) / "chat.json"
            write_json_atomically(archive, timeline.to_dict())
            metadata = {
                "status": timeline.status if timeline.messages else "empty",
                "provider": provider,
                "messageCount": len(timeline.messages),
                "detail": timeline.detail,
                "archivePath": str(archive.resolve()),
                "archiveSha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
            }
            if profile.required and (
                not timeline.messages or timeline.status == "partial"
            ):
                raise ValueError(
                    "O chat obrigatório está vazio ou parcial; confirma a captura ou importa outro arquivo."
                )
            return timeline, metadata
        except Exception as error:
            if profile.required:
                raise
            metadata = {
                "status": "unavailable",
                "messageCount": 0,
                "detail": str(error)[:600],
            }
            write_json_atomically(Path(folder) / "chat-error.json", metadata)
            return None, metadata
