"""Build the generated local review index without overwriting human review notes."""

from pathlib import Path
import json
from .job_storage import write_text_atomically
from .clip_presentation import timestamp_title


def build_review_index(day_folder):
    # Own index: preserve any human-maintained review.md.
    lines = [
        "# Clips locais",
        "",
        "Gerado automaticamente; confirma vídeo e áudio antes de publicar.",
        "",
    ]
    entries = []
    for file in sorted(day_folder.glob("jobs/*/job.json")):
        job = json.loads(file.read_text(encoding="utf-8"))
        title = (
            job["source"]["title"]
            .replace("\n", " ")
            .replace("[", "(")
            .replace("]", ")")
        )
        for clip in job["clips"]:
            if clip["status"] == "ready":
                relative = Path(clip["path"]).relative_to(day_folder).as_posix()
                moment = clip["moment"]
                reason = moment.get('reason') or 'Motivo não registado'
                entries.append((str(job['source']['kind']),str(job['source']['id']),job.get('recordingStartedAt') or 0,
                    moment['start'],moment['end'],f"- [{timestamp_title(moment['start'])}](<{relative}>) — {title} · {clip['duration']:.1f} s · {reason}"))
    lines.extend(item[-1] for item in sorted(entries))
    write_text_atomically(day_folder / "clips-index.md", "\n".join(lines) + "\n")
