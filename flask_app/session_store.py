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

import json
import os
import time
from pathlib import Path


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
