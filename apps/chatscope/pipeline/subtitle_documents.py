"""Versioned subtitle drafts. Text changes never modify production transcripts or MP4s."""
from contextlib import contextmanager, closing
from datetime import datetime, timezone
from pathlib import Path
import json
import os
import re
import sqlite3


def now():
    return datetime.now(timezone.utc).isoformat()


class SubtitleDocumentStore:
    def __init__(self, output_root):
        self.folder = Path(output_root).resolve() / 'subtitle-edits'
        self.folder.mkdir(parents=True, exist_ok=True)
        self.database = self.folder / 'subtitles.sqlite3'
        with self.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS documents (
                    id TEXT PRIMARY KEY, original_sha TEXT UNIQUE NOT NULL,
                    binding TEXT NOT NULL, original_segments TEXT NOT NULL,
                    segments TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS renders (
                    id TEXT PRIMARY KEY, document_id TEXT NOT NULL, revision INTEGER NOT NULL,
                    status TEXT NOT NULL, path TEXT, sha256 TEXT, metadata TEXT,
                    error TEXT, created_at TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS render_sha ON renders(sha256);
            ''')

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.database, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            with db:
                yield db

    def get(self, document_id):
        if not re.fullmatch('[a-f0-9]{64}', str(document_id)):
            raise ValueError('Documento de legendas inválido.')
        with self.connect() as db:
            row = db.execute('SELECT * FROM documents WHERE id=?', (document_id,)).fetchone()
            if row is None:
                raise ValueError('Abre primeiro o clip para editar as legendas.')
            result = dict(row)
            for key in ('binding', 'original_segments', 'segments'):
                result[key] = json.loads(result[key])
            result['versions'] = [dict(item) for item in db.execute(
                'SELECT id,revision,status,path,sha256,error,created_at FROM renders WHERE document_id=? ORDER BY created_at DESC', (document_id,))]
            return result

    def find_hash(self, digest):
        with self.connect() as db:
            row = db.execute('SELECT id FROM documents WHERE original_sha=?', (digest,)).fetchone()
            if row is None:
                row = db.execute('SELECT document_id AS id FROM renders WHERE sha256=? AND status=\'ready\'', (digest,)).fetchone()
        return self.get(row['id']) if row else None

    def create(self, document_id, digest, binding, segments):
        with self.connect() as db:
            db.execute('INSERT OR IGNORE INTO documents(id,original_sha,binding,original_segments,segments,updated_at) VALUES(?,?,?,?,?,?)',
                (document_id, digest, json.dumps(binding), json.dumps(segments), json.dumps(segments), now()))
        return self.get(document_id)

    def save(self, document_id, revision, edits):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT segments,revision FROM documents WHERE id=?', (document_id,)).fetchone()
            if row is None or type(revision) is not int or row['revision'] != revision:
                raise ValueError('As legendas mudaram noutra janela. Recarrega o rascunho antes de guardar.')
            current = json.loads(row['segments'])
            if not isinstance(edits, list) or len(edits) != len(current):
                raise ValueError('Mantém os segmentos e tempos do clip original.')
            total = 0
            updated = []
            for cue, edit in zip(current, edits):
                if not isinstance(edit, dict) or set(edit) != {'id', 'text'} or edit['id'] != cue['id'] or not isinstance(edit['text'], str):
                    raise ValueError('Segmento de legendas inválido.')
                text = ' '.join(edit['text'].split())
                total += len(text)
                if '\x00' in text or len(text) > 10000 or total > 200000:
                    raise ValueError('Texto das legendas demasiado extenso ou inválido.')
                updated.append({**cue, 'text': text})
            if updated != current:
                db.execute('UPDATE documents SET segments=?,revision=revision+1,updated_at=? WHERE id=? AND revision=?',
                    (json.dumps(updated), now(), document_id, revision))
        return self.get(document_id)

    @contextmanager
    def render_lease(self, document_id):
        self.get(document_id)
        folder = self.folder / document_id
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / 'render.lock').open('a+b') as stream:
            stream.seek(0, 2)
            if not stream.tell():
                stream.write(b'0'); stream.flush()
            stream.seek(0)
            try:
                if os.name == 'nt':
                    import msvcrt
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as error:
                raise ValueError('Este clip já está a gerar uma versão corrigida noutra janela.') from error
            try:
                yield
            finally:
                stream.seek(0)
                if os.name == 'nt':
                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(stream.fileno(), fcntl.LOCK_UN)

    def recover(self, document_id):
        try:
            with self.render_lease(document_id):
                self.interrupt_pending(document_id)
        except ValueError:
            pass  # Another worker still owns the render lease.

    def interrupt_pending(self, document_id):
        # Caller holds the document's OS lease, so no renderer can still own these attempts.
        with self.connect() as db:
            db.execute("UPDATE renders SET status='interrupted',error='Geração interrompida; rascunho preservado.' WHERE document_id=? AND status='rendering'", (document_id,))

    def begin_render(self, render_id, document):
        with self.connect() as db:
            db.execute('INSERT INTO renders(id,document_id,revision,status,created_at) VALUES(?,?,?,?,?)',
                (render_id, document['id'], document['revision'], 'rendering', now()))

    def finish_render(self, render_id, status, result=None, error=None):
        result = result or {}
        with self.connect() as db:
            db.execute('UPDATE renders SET status=?,path=?,sha256=?,metadata=?,error=? WHERE id=?',
                (status, result.get('path'), result.get('sha256'), json.dumps(result), error, render_id))
