"""Isolated network acquisition, killed with its parent Windows Job Object."""

import json
from pathlib import Path
import sys
import time

from .chat_models import ChatTimeline
from .chat_providers import ChatProviderRegistry, ChatUnavailable
from .job_storage import write_json_atomically


def collect_request(request):
    destination = Path(request["destination"])
    stop_file = destination.with_suffix(".stop")
    latest = None
    last_write = 0.0

    def publish(timeline, final=False):
        nonlocal latest, last_write
        latest = timeline
        if final or time.monotonic() - last_write >= 0.5:
            write_json_atomically(destination, timeline.to_dict())
            last_write = time.monotonic()

    try:
        ChatProviderRegistry().resolve(request["provider"]).collect(
            request["source"],
            request["start"],
            request["end"],
            request["live"],
            request["originUtc"],
            publish,
            stop_file.exists,
        )
    except Exception as error:
        if latest is None:
            latest = ChatTimeline(
                request["provider"],
                request["source"]["id"],
                "recording" if request["live"] else "source",
                [],
                "unavailable",
                origin_utc=request["originUtc"] if request["live"] else None,
            )
        else:
            latest.status = "partial" if latest.messages else "unavailable"
        # Do not expose HTTP response bodies or authentication material.
        latest.detail = (
            str(error)
            if isinstance(error, ChatUnavailable)
            else (
                f"Falha na aquisição de chat ({type(error).__name__}); importa um arquivo ou verifica a disponibilidade."
            )
        )
        publish(latest, final=True)


if __name__ == "__main__":
    collect_request(json.load(sys.stdin))
