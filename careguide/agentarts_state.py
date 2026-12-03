"""Bounded, expiring capability sessions for AgentArts tool workflows.

This is short-term task state, not a user profile or a medical history store.
Only a hash of each random bearer token is stored on disk.
"""
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time


def state_directory():
    return Path(os.environ.get('CAREGUIDE_AGENTARTS_STATE_DIR') or
                Path(__file__).resolve().parents[1] / 'data' / 'agentarts_state')


class StateConflict(ValueError):
    pass


class SessionStore:
    def __init__(self, path, *, now=time.time, max_sessions=1024):
        self.path, self.now, self.max_sessions = Path(path), now, max_sessions
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = self._connect()
        try:
            db.execute('CREATE TABLE IF NOT EXISTS tool_sessions ('
                       'id TEXT PRIMARY KEY, kind TEXT NOT NULL, version INTEGER NOT NULL, '
                       'expires REAL NOT NULL, payload TEXT NOT NULL)')
            db.commit()
        finally:
            db.close()

    def _connect(self):
        # Closing is explicit at callers; sqlite's context manager only commits.
        return sqlite3.connect(self.path, timeout=5)

    @staticmethod
    def identity(token):
        if not re.fullmatch(r'[A-Za-z0-9_-]{43}', token):
            raise LookupError('会话不存在或已过期，请重新查询')
        return hashlib.sha256(token.encode()).hexdigest()

    @staticmethod
    def _encode(payload):
        raw = json.dumps(payload, ensure_ascii=False, allow_nan=False)
        if len(raw.encode()) > 512_000:
            raise ValueError('会话数据过大，请缩小查询范围')
        return raw

    def create(self, kind, payload, *, ttl_seconds):
        self.prune()
        token = secrets.token_urlsafe(32)
        db = self._connect()
        try:
            with db:
                db.execute('BEGIN IMMEDIATE')
                if db.execute('SELECT count(*) FROM tool_sessions WHERE expires>?',
                              (self.now(),)).fetchone()[0] >= self.max_sessions:
                    raise StateConflict('会话容量已满，请稍后再试')
                expires = self.now() + ttl_seconds
                db.execute('INSERT INTO tool_sessions VALUES (?,?,?,?,?)',
                           (self.identity(token), kind, 1, expires, self._encode(payload)))
            return {'token': token, 'version': 1, 'expires_at': expires, 'payload': payload}
        finally:
            db.close()

    def prune(self, *, limit=64):
        """Reclaim expired workspaces on activity, after a five-minute I/O grace."""
        db = self._connect()
        try:
            with db:
                db.execute('BEGIN IMMEDIATE')
                expired = db.execute('SELECT id,kind FROM tool_sessions WHERE expires<? '
                                     'ORDER BY expires LIMIT ?', (self.now() - 300, limit)).fetchall()
                for identity, kind in expired:
                    try:
                        if kind == 'judge':
                            folder = self.path.parent / 'judge'
                            if folder.is_symlink() or not re.fullmatch(r'[a-f0-9]{64}', identity):
                                continue
                            for suffix in ('.db', '.db-wal', '.db-shm', '.db-journal'):
                                file = folder / (identity + suffix)
                                if file.is_symlink():
                                    raise OSError('Unexpected linked workspace')
                                file.unlink(missing_ok=True)
                        db.execute('DELETE FROM tool_sessions WHERE id=?', (identity,))
                    except OSError:
                        # Keep the registry entry for a bounded cleanup retry; never reseed it.
                        logging.getLogger(__name__).warning('Expired demo workspace cleanup deferred')
        finally:
            db.close()

    def read(self, token, kind):
        db = self._connect()
        try:
            row = db.execute('SELECT version,expires,payload FROM tool_sessions '
                             'WHERE id=? AND kind=? AND expires>?',
                             (self.identity(token), kind, self.now())).fetchone()
            if row is None:
                raise LookupError('会话不存在或已过期，请重新查询')
            return {'token': token, 'version': row[0], 'expires_at': row[1], 'payload': json.loads(row[2])}
        finally:
            db.close()

    def update(self, token, kind, expected_version, payload, *, ttl_seconds=None):
        db = self._connect()
        try:
            with db:
                db.execute('BEGIN IMMEDIATE')
                row = db.execute('SELECT version,expires FROM tool_sessions '
                                 'WHERE id=? AND kind=? AND expires>?',
                                 (self.identity(token), kind, self.now())).fetchone()
                if row is None:
                    raise LookupError('会话不存在或已过期，请重新查询')
                if row[0] != expected_version:
                    raise StateConflict('查询或选择已更新，请恢复当前会话后重新选择')
                expires = self.now() + ttl_seconds if ttl_seconds is not None else row[1]
                db.execute('UPDATE tool_sessions SET version=version+1,expires=?,payload=? WHERE id=?',
                           (expires, self._encode(payload), self.identity(token)))
            return {'token': token, 'version': expected_version + 1, 'expires_at': expires, 'payload': payload}
        finally:
            db.close()


def session_store():
    return SessionStore(state_directory() / 'sessions.sqlite3')
