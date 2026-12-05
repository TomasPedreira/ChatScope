"""Source-time titles and chronological delivery, independent of detection scores."""
from hashlib import sha256
from pathlib import Path
import math
import re


def timestamp_title(seconds):
    if type(seconds) not in (int,float) or not math.isfinite(seconds) or seconds < 0:
        raise ValueError('Timestamp de clip inválido.')
    milliseconds = int(seconds*1000+.5)
    hours, remainder = divmod(milliseconds,3600000)
    minutes, remainder = divmod(remainder,60000)
    whole_seconds, milliseconds = divmod(remainder,1000)
    return f'{hours:02}:{minutes:02}:{whole_seconds:02}.{milliseconds:03}'


def source_folder(source, recording_started_at=None):
    identity = f"{source['kind']}-{source['id']}"
    if source['kind'] == 'live' or source['kind'].endswith('_live'):
        if type(recording_started_at) not in (int,float) or not math.isfinite(recording_started_at):
            raise ValueError('A pasta de live exige a identidade UTC da gravação.')
        identity += f'-{round(recording_started_at*1000)}'
    slug = re.sub(r'[^a-zA-Z0-9_-]','_',identity)[:64]
    return slug+'-'+sha256(identity.encode()).hexdigest()[:8]


def available_clip_path(folder, start):
    """Timestamp first; preserve earlier exports when the same cut is produced again."""
    stem = timestamp_title(start).replace(':','-')
    for version in range(1,10001):
        path = Path(folder)/(stem+('' if version == 1 else f'--{version:04}')+'.mp4')
        if not path.exists():
            return path
    raise ValueError('Há demasiadas versões deste timestamp nesta pasta.')
