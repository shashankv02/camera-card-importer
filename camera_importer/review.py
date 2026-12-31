"""Read-only photo analysis; all results and decisions live outside the archive."""
from __future__ import annotations

import fcntl
from contextlib import contextmanager
import hashlib
import io
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

from .importer import photos, signature
from .progress import Progress, status_path

ALGORITHM = 'laplacian-768-v1'
DEFAULT_THRESHOLD = 100.0
REVIEW_EXTENSIONS = ('.jpg', '.jpeg', '.arw', '.tif', '.tiff', '.heic', '.heif', '.png')


def review_directory(config):
    return status_path(config).parent/'photo-review'


def preview(path):
    """Decode an image or an embedded RAW JPEG without writing to the source."""
    source = path
    raw = path.suffix.lower() == '.arw'
    if raw:
        tool = shutil.which('exiftool')
        if not tool:
            raise RuntimeError('RAW preview unavailable: install libimage-exiftool-perl')
        for tag in ('JpgFromRaw', 'PreviewImage'):
            result = subprocess.run([tool, '-b', '-'+tag, str(path.resolve())],
                                    capture_output=True, timeout=30, check=False)
            if result.returncode == 0 and result.stdout:
                source = io.BytesIO(result.stdout)
                break
        else:
            raise ValueError('No supported embedded RAW JPEG preview')
    with Image.open(source) as image:
        # JPEG decoder downsampling keeps a full-library scan inexpensive.
        image.draft('RGB', (1280, 1280))
        if raw and 274 not in image.getexif():
            with path.open('rb') as stream:
                exif = Image.Exif(); exif.load_from_fp(stream)
                orientation = exif.get(274, 1)
            image.getexif()[274] = orientation
        result = ImageOps.exif_transpose(image).convert('RGB')
        if min(result.size) < 64:
            raise ValueError('Preview is too small to score reliably')
        result.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
        return result


def sharpness(image):
    """Variance of a signed 4-neighbour Laplacian, on normalized luminance."""
    gray = image.convert('L')
    gray.thumbnail((768, 768), Image.Resampling.LANCZOS)
    values = np.asarray(gray, dtype=np.float32)
    if min(values.shape) < 3:
        raise ValueError('Image is too small')
    laplace = (values[:-2, 1:-1] + values[2:, 1:-1] + values[1:-1, :-2]
               + values[1:-1, 2:] - 4 * values[1:-1, 1:-1])
    return float(np.var(laplace, dtype=np.float64))


class ReviewStore:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db = self.root/'review.sqlite3'
        with self.connect() as con:
            con.execute('''CREATE TABLE IF NOT EXISTS photos (
                path TEXT PRIMARY KEY, fingerprint TEXT NOT NULL,
                algorithm TEXT NOT NULL, score REAL, thumbnail TEXT,
                error TEXT NOT NULL DEFAULT '', decision TEXT NOT NULL DEFAULT 'unreviewed',
                present INTEGER NOT NULL DEFAULT 1)''')
            con.execute('CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)')
        self.db.chmod(0o600)

    @contextmanager
    def connect(self):
        con = sqlite3.connect(self.db, timeout=30)
        con.row_factory = sqlite3.Row
        try:
            with con:
                yield con
        finally:
            con.close()

    def get(self, path):
        with self.connect() as con:
            row = con.execute('SELECT * FROM photos WHERE path=?', (path,)).fetchone()
            return dict(row) if row else None

    def put(self, path, fingerprint, score, thumbnail, error=''):
        with self.connect() as con:
            # A changed file is a new review item. Unchanged items bypass this write.
            con.execute('''INSERT INTO photos(path,fingerprint,algorithm,score,thumbnail,error)
                VALUES(?,?,?,?,?,?) ON CONFLICT(path) DO UPDATE SET
                fingerprint=excluded.fingerprint,algorithm=excluded.algorithm,score=excluded.score,
                thumbnail=excluded.thumbnail,error=excluded.error,decision='unreviewed',present=1''',
                (path, fingerprint, ALGORITHM, score, thumbnail, error))

    def rows(self):
        with self.connect() as con:
            return [dict(row) for row in con.execute('SELECT * FROM photos WHERE present=1 ORDER BY path')]

    def reconcile(self, seen):
        with self.connect() as con:
            con.execute('UPDATE photos SET present=0')
            con.executemany('UPDATE photos SET present=1 WHERE path=?', [(p,) for p in seen])

    def drop_missing(self, archive):
        """Forget index rows whose file no longer exists under the archive (e.g. deleted)."""
        archive = Path(archive)
        with self.connect() as con:
            rows = [row[0] for row in con.execute('SELECT path FROM photos WHERE present=1')]
        missing = [rel for rel in rows if not (archive/rel).is_file()]
        if missing:
            with self.connect() as con:
                con.executemany('DELETE FROM photos WHERE path=?', [(p,) for p in missing])
        return len(missing)

    def decide(self, paths, decision):
        if decision not in {'unreviewed', 'keep', 'flagged', 'removed'}:
            raise ValueError('Invalid review decision')
        with self.connect() as con:
            con.executemany('UPDATE photos SET decision=? WHERE path=?', [(decision, p) for p in paths])

    def threshold(self, value=None):
        with self.connect() as con:
            if value is not None:
                if not 0 <= value <= 10000:
                    raise ValueError('Threshold must be between 0 and 10000')
                con.execute("INSERT OR REPLACE INTO settings VALUES('threshold',?)", (str(value),))
            row = con.execute("SELECT value FROM settings WHERE key='threshold'").fetchone()
            return float(row[0]) if row else DEFAULT_THRESHOLD


def grouped(rows, threshold, mode='candidates'):
    groups = {}
    for row in rows:
        path = Path(row['path'])
        key = str(path.with_suffix(''))
        groups.setdefault(key, []).append(row)
    result = []
    for key, members in groups.items():
        scores = [m['score'] for m in members if m['score'] is not None]
        score = min(scores) if scores else None
        decisions = {m['decision'] for m in members}
        if decisions == {'removed'}:
            continue
        decision = 'keep' if decisions == {'keep'} else ('flagged' if 'flagged' in decisions else 'unreviewed')
        candidate = score is not None and score < threshold and decision != 'keep'
        if mode == 'candidates' and not candidate:
            continue
        if mode == 'flagged' and decision != 'flagged':
            continue
        if mode == 'errors' and not any(m['error'] for m in members):
            continue
        members.sort(key=lambda m: (m['thumbnail'] is None, Path(m['path']).suffix.lower() == '.arw', m['path']))
        result.append({'key': key, 'members': members, 'score': score, 'decision': decision})
    return sorted(result, key=lambda g: (g['score'] is None, g['score'] or 0, g['key']))


def scan_active(store):
    with (store.root/'scan.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return False
        except BlockingIOError:
            return True


def scan(config, store=None, cancel=None, update=None):
    archive = config.destination.resolve(strict=True)
    if not archive.is_dir():
        raise ValueError('Photo archive is not a directory')
    store = store or ReviewStore(review_directory(config))
    if store.root.resolve().is_relative_to(archive):
        raise ValueError('Review cache must be outside the photo archive')
    notify = update or (lambda data: None)
    status = Progress(store.root/'scan-status.json')
    with (store.root/'scan.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('A photo review scan is already running')
        paths = list(photos(archive, REVIEW_EXTENSIONS))
        data = {'state': 'running', 'total': len(paths), 'processed': 0, 'analyzed': 0,
                'cached': 0, 'errors': 0, 'current_file': ''}
        seen = []
        # Decode, EXIF extraction and NumPy scoring release the GIL in their C
        # layers, so worker threads give real parallelism despite the GIL.
        workers = min(16, max(1, (os.cpu_count() or 2)))
        lock = threading.Lock()

        def analyze(path):
            if cancel is not None and cancel.is_set():
                return None
            rel = str(path.relative_to(archive))
            try:
                before = signature(path)
                fingerprint = json.dumps(before)
                old = store.get(rel)
                if (old and old['fingerprint'] == fingerprint and old['algorithm'] == ALGORITHM
                        and not old['error'] and old['thumbnail'] and (store.root/old['thumbnail']).is_file()):
                    result = 'cached'
                else:
                    image = preview(path)
                    score = sharpness(image)
                    if signature(path) != before:
                        raise RuntimeError('Photo changed during scan; retry later')
                    name = hashlib.sha256((rel+fingerprint+ALGORITHM).encode()).hexdigest()+'.jpg'
                    thumbs = store.root/'thumbnails';thumbs.mkdir(exist_ok=True,mode=0o700)
                    fd, temporary = tempfile.mkstemp(prefix='.thumb-', dir=thumbs)
                    try:
                        with os.fdopen(fd, 'wb') as output:
                            image.save(output, format='JPEG', quality=85)
                        os.replace(temporary, thumbs/name)
                    finally:
                        Path(temporary).unlink(missing_ok=True)
                    store.put(rel, fingerprint, score, 'thumbnails/'+name)
                    result = 'analyzed'
                return rel, result, None
            except Exception as error:
                store.put(rel, '', None, None, str(error))
                return rel, 'error', error

        def record_progress():
            data['current_file'] = ''
            status.update(**data); notify(dict(data))

        try:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                for outcome in pool.map(analyze, paths):
                    if outcome is None:
                        continue
                    rel, result, error = outcome
                    seen.append(rel)
                    data['cached' if result == 'cached' else 'analyzed' if result == 'analyzed' else 'errors'] += 1
                    data['processed'] += 1
                    if data['processed'] % 25 == 0 or data['processed'] == len(paths):
                        record_progress()
            if not (cancel and cancel.is_set()):
                store.reconcile(seen)
                data['state'] = 'complete'
            else:
                data['state'] = 'cancelled'
        except BaseException:
            data['state'] = 'interrupted'
            status.update(**data)
            raise
        record_progress()
        return data
