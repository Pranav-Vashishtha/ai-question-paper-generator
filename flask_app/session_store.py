"""
File-based server-side session store.

Each session is a JSON file: data/sessions/<session_id>.json
  { "updated_at": <epoch-float>, "data": { <key>: <value>, ... } }

Atomic writes use the temp-file + os.replace() pattern, which is safe
on both POSIX and Windows and across multiple workers accessing the same
file directory.  No external lock library is required because os.replace()
is itself atomic on all supported platforms.

TTL cleanup scans the directory and removes files whose updated_at is
older than the configured TTL.  It is called every ~100 requests from
the app factory's before_request hook.
"""
from __future__ import annotations

import copy
import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    from flask import g, has_request_context
except ImportError:
    has_request_context = lambda: False
    g = None

_logger = logging.getLogger(__name__)


class SessionStore:
    def __init__(self, store_dir: Path | str, ttl_seconds: int = 7200) -> None:
        self._dir = Path(store_dir)
        self._dir.mkdir(parents=True, exist_ok=True)
        self._ttl = ttl_seconds

    # ── Internal helpers ──────────────────────────────────────────────────────

    def _path(self, session_id: str) -> Path:
        """Return the JSON path for a session_id, strictly rejecting any non-hex SID."""
        if not session_id or not isinstance(session_id, str):
            raise ValueError(f"Invalid session ID: {session_id!r}")
        if not all(c in "0123456789abcdefABCDEF" for c in session_id):
            raise ValueError(f"Invalid session ID: {session_id!r}")
        return self._dir / f"{session_id}.json"

    def _read_raw(self, session_id: str) -> dict:
        """Read session file; return empty dict on miss, error, or expiry."""
        try:
            path = self._path(session_id)
            raw = path.read_text(encoding="utf-8")
            payload: dict = json.loads(raw)
            if time.time() - float(payload.get("updated_at", 0)) > self._ttl:
                path.unlink(missing_ok=True)
                return {}
            return payload.get("data", {})
        except (FileNotFoundError, json.JSONDecodeError, ValueError, OSError):
            return {}

    def _write_raw(self, session_id: str, data: dict) -> None:
        """Atomically write the session file."""
        path = self._path(session_id)
        payload = {"updated_at": time.time(), "data": data}
        # Write to a sibling temp file then atomically replace
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, default=str, ensure_ascii=False), encoding="utf-8")
        max_retries = 3
        for attempt in range(max_retries + 1):
            try:
                os.replace(tmp, path)  # atomic on POSIX and Windows (same filesystem)
                break
            except PermissionError:
                if attempt < max_retries:
                    time.sleep(0.05)
                else:
                    raise

    # ── Public API ────────────────────────────────────────────────────────────

    def get(self, session_id: str, key: str, default=None):
        """Return the value for *key* from this session, or *default*."""
        return self._read_raw(session_id).get(key, default)

    def get_all(self, session_id: str) -> dict:
        """Return all key-value pairs for this session."""
        return self._read_raw(session_id)

    def put(self, session_id: str, key: str, value) -> None:
        """Set a single key."""
        data = self._read_raw(session_id)
        data[key] = value
        self._write_raw(session_id, data)

    def put_many(self, session_id: str, updates: dict) -> None:
        """Set multiple keys at once (single read-modify-write)."""
        data = self._read_raw(session_id)
        data.update(updates)
        self._write_raw(session_id, data)

    def delete(self, session_id: str, *keys: str) -> None:
        """Remove one or more keys from this session."""
        data = self._read_raw(session_id)
        changed = False
        for key in keys:
            if key in data:
                del data[key]
                changed = True
        if changed:
            self._write_raw(session_id, data)

    def clear(self, session_id: str) -> None:
        """Delete the session file entirely."""
        try:
            self._path(session_id).unlink(missing_ok=True)
        except (ValueError, OSError):
            pass

    def cleanup(self) -> int:
        """
        Remove session files older than TTL.
        Returns the number of files removed.
        Safe to call from multiple workers simultaneously — each worker
        only unlinks files it observes as expired.
        """
        removed = 0
        cutoff = time.time() - self._ttl
        for f in self._dir.glob("*.json"):
            try:
                raw = f.read_text(encoding="utf-8")
                payload = json.loads(raw)
                if float(payload.get("updated_at", 0)) < cutoff:
                    f.unlink(missing_ok=True)
                    removed += 1
            except (json.JSONDecodeError, ValueError, OSError):
                # Corrupt or already-removed file — try to clean up
                try:
                    f.unlink(missing_ok=True)
                    removed += 1
                except OSError:
                    pass
        return removed


class DbSessionStore:
    """
    SQLAlchemy/PostgreSQL-backed server-side session store.

    Stores session state in the `workflow_sessions` table:
        sid (string PK), data (Text, JSON), expires_at (indexed, UTC)

    Uses short-lived SessionLocal instances (commit then close), skips writes
    when data is unchanged, uses a per-request cache in `flask.g` (at most one read
    per request context), and distinguishes missing/expired sessions from read failures
    to protect against data loss.
    """

    def __init__(self, session_factory=None, ttl_seconds: int = 7200) -> None:
        self._session_factory = session_factory
        self._ttl = ttl_seconds

    def _get_session(self):
        if self._session_factory is not None:
            return self._session_factory()
        from backend.app.db.session import SessionLocal
        return SessionLocal()

    @staticmethod
    def _is_valid_sid(session_id: str) -> bool:
        if not session_id or not isinstance(session_id, str):
            return False
        return all(c in "0123456789abcdefABCDEF" for c in session_id)

    def _read_raw(self, session_id: str) -> dict | None:
        """
        Read session payload from per-request cache or DB.
        Returns:
            dict: on success, miss ({}), or expiry ({})
            None: on DB error or corrupt JSON (distinguished from missing)
        """
        if not self._is_valid_sid(session_id):
            return {}

        # 1. Per-request cache lookup
        if has_request_context():
            cache = getattr(g, "_session_cache", None)
            if cache is not None and session_id in cache:
                return copy.deepcopy(cache[session_id])

        from backend.app.db.models import WorkflowSession

        now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
        try:
            with self._get_session() as db:
                row = db.query(WorkflowSession).filter(WorkflowSession.sid == session_id).first()
                if not row:
                    res = {}
                    if has_request_context():
                        if not hasattr(g, "_session_cache"):
                            g._session_cache = {}
                        g._session_cache[session_id] = copy.deepcopy(res)
                    return res
                exp = row.expires_at
                if exp.tzinfo is not None:
                    exp = exp.replace(tzinfo=None)
                if exp < now_utc:
                    try:
                        db.delete(row)
                        db.commit()
                    except Exception:
                        db.rollback()
                    res = {}
                    if has_request_context():
                        if not hasattr(g, "_session_cache"):
                            g._session_cache = {}
                        g._session_cache[session_id] = copy.deepcopy(res)
                    return res
                try:
                    res = json.loads(row.data) if row.data else {}
                except (json.JSONDecodeError, TypeError) as parse_err:
                    _logger.error("DbSessionStore corrupt JSON (sid=%s): %s", session_id, parse_err)
                    return None  # Corrupt JSON is a failure, not an empty session

                if has_request_context():
                    if not hasattr(g, "_session_cache"):
                        g._session_cache = {}
                    g._session_cache[session_id] = copy.deepcopy(res)
                return res
        except Exception as exc:
            _logger.error("DbSessionStore read failed (sid=%s): %s", session_id, exc)
            return None

    def _write_raw(self, session_id: str, data: dict) -> bool:
        """Write session payload to DB and refresh expires_at."""
        if not self._is_valid_sid(session_id):
            return False
        from backend.app.db.models import WorkflowSession

        raw_json = json.dumps(data, default=str, ensure_ascii=False)
        expires_at = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(seconds=self._ttl)
        try:
            with self._get_session() as db:
                row = db.query(WorkflowSession).filter(WorkflowSession.sid == session_id).first()
                if row:
                    row.data = raw_json
                    row.expires_at = expires_at
                else:
                    row = WorkflowSession(sid=session_id, data=raw_json, expires_at=expires_at)
                    db.add(row)
                db.commit()
            if has_request_context():
                if not hasattr(g, "_session_cache"):
                    g._session_cache = {}
                g._session_cache[session_id] = copy.deepcopy(data)
            return True
        except Exception as exc:
            _logger.error("DbSessionStore write failed (sid=%s): %s", session_id, exc)
            return False

    # ── Public API ────────────────────────────────────────────────────────────

    def get(self, session_id: str, key: str, default=None):
        """Return the value for *key* from this session, or *default* on miss/failure."""
        data = self._read_raw(session_id)
        if data is None:
            return default
        return data.get(key, default)

    def get_all(self, session_id: str) -> dict:
        """Return all key-value pairs for this session, or {} on miss/failure."""
        data = self._read_raw(session_id)
        if data is None:
            return {}
        return dict(data)

    def put(self, session_id: str, key: str, value) -> None:
        """Set a single key. Aborts without writing if read failed."""
        data = self._read_raw(session_id)
        if data is None:
            _logger.warning("DbSessionStore.put aborted: read failed for sid=%s", session_id)
            return
        if data.get(key) == value:
            return
        new_data = dict(data)
        new_data[key] = value
        self._write_raw(session_id, new_data)

    def put_many(self, session_id: str, updates: dict) -> None:
        """Set multiple keys at once. Aborts without writing if read failed."""
        data = self._read_raw(session_id)
        if data is None:
            _logger.warning("DbSessionStore.put_many aborted: read failed for sid=%s", session_id)
            return
        changed = False
        new_data = dict(data)
        for k, v in updates.items():
            if new_data.get(k) != v:
                new_data[k] = v
                changed = True
        if not changed:
            return
        self._write_raw(session_id, new_data)

    def delete(self, session_id: str, *keys: str) -> None:
        """Remove one or more keys. Aborts without writing if read failed."""
        data = self._read_raw(session_id)
        if data is None:
            _logger.warning("DbSessionStore.delete aborted: read failed for sid=%s", session_id)
            return
        changed = False
        new_data = dict(data)
        for key in keys:
            if key in new_data:
                del new_data[key]
                changed = True
        if changed:
            self._write_raw(session_id, new_data)

    def clear(self, session_id: str) -> None:
        """Delete the session row entirely."""
        if not self._is_valid_sid(session_id):
            return
        from backend.app.db.models import WorkflowSession

        try:
            with self._get_session() as db:
                db.query(WorkflowSession).filter(WorkflowSession.sid == session_id).delete()
                db.commit()
            if has_request_context() and hasattr(g, "_session_cache"):
                g._session_cache.pop(session_id, None)
        except Exception as exc:
            _logger.error("DbSessionStore clear failed (sid=%s): %s", session_id, exc)

    def cleanup(self) -> int:
        """
        Delete expired session rows older than UTC now.
        Returns the count of deleted rows.
        """
        from backend.app.db.models import WorkflowSession

        now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
        try:
            with self._get_session() as db:
                deleted = db.query(WorkflowSession).filter(WorkflowSession.expires_at < now_utc).delete()
                db.commit()
                return int(deleted or 0)
        except Exception as exc:
            _logger.error("DbSessionStore cleanup failed: %s", exc)
            return 0


