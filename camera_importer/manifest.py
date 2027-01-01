"""Durable record of which source photos have already been imported.

Lets the importer skip files it has verified before, so a recurring source
folder (e.g. an rsync mirror of someone else's photos) is processed only
by its delta instead of being re-hashed on every run.
"""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path


class ImportManifest:
    """Tracks source-file signatures (size + mtime + sha256) already imported."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._lock = threading.Lock()
        with self._connect() as con:
            con.execute('''CREATE TABLE IF NOT EXISTS imported (
                source TEXT PRIMARY KEY,
                size INTEGER NOT NULL,
                mtime_ns INTEGER NOT NULL,
                sha256 TEXT NOT NULL,
                destination TEXT NOT NULL)''')
        self.path.chmod(0o600)

    def _connect(self):
        con = sqlite3.connect(self.path)
        con.execute('PRAGMA journal_mode=WAL')
        return con

    def seen(self, source: Path, size: int, mtime_ns: int, sha256: str) -> bool:
        """True when this exact source file was already imported and unchanged."""
        with self._lock, self._connect() as con:
            row = con.execute(
                'SELECT size, mtime_ns, sha256 FROM imported WHERE source=?',
                (str(source),)).fetchone()
        return row == (size, mtime_ns, sha256)

    def record(self, source: Path, size: int, mtime_ns: int, sha256: str,
               destination: str) -> None:
        with self._lock, self._connect() as con:
            con.execute(
                'INSERT OR REPLACE INTO imported(source, size, mtime_ns, sha256, destination) '
                'VALUES(?,?,?,?,?)',
                (str(source), size, mtime_ns, sha256, destination))

    def forget_missing(self, source_root: Path) -> int:
        """Drop rows whose source file no longer exists under source_root."""
        removed = 0
        with self._lock, self._connect() as con:
            rows = [row[0] for row in con.execute('SELECT source FROM imported')]
        for source in rows:
            if not Path(source).exists():
                with self._lock, self._connect() as con:
                    con.execute('DELETE FROM imported WHERE source=?', (source,))
                removed += 1
        return removed

    def count(self) -> int:
        with self._connect() as con:
            return con.execute('SELECT COUNT(*) FROM imported').fetchone()[0]