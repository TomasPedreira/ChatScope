"""Thin JSON transport entrypoint; analysis, production and storage live in services."""

import json
import re
import sys
from .source_analysis import analyze_media_request
from .clip_production import render_clip_batch
from .review_feedback import feedback_request
from .subtitle_editing import subtitle_request


def main():
    request = json.load(sys.stdin)
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", request.get("id", "")):
        raise ValueError("Identificador de job inválido.")
    action = request["action"]
    handler = {"analyze":analyze_media_request,"render":render_clip_batch,
               "feedback":feedback_request,"subtitles":subtitle_request}.get(action)
    if handler is None:
        raise ValueError("Operação desconhecida.")
    result = handler(request)
    print(json.dumps(result, ensure_ascii=True, allow_nan=False), flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(1)
